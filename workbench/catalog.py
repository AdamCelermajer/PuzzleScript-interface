"""Read existing run artifacts without moving them or treating old status as liveness."""
from __future__ import annotations

import json
import math
import os
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote

from harnesses.registry import HARNESSES, SPEC_SCHEMA, current_names

ROOT = Path(__file__).resolve().parents[1]
RUN_ROOTS = ("output", "avo/output", "studies/codex_agent/output")
SKIP = {"controller", "workspace", "codex_workspace", "research", "evaluation", "solver",
        "seed", "analysis", "optimizer_analysis", "frames", "model_requests", "node_modules"}


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def legacy_enqueue_backend(config: dict) -> bool:
    settings = config.get("profile_settings") or {}
    return (settings.get("game_id") == "ps_enqueue-v1"
            and str(settings.get("backend_url", "")).rstrip("/") in {
                "http://host.docker.internal:8000", "http://localhost:8000", "http://127.0.0.1:8000"
            })


def last_record(path: Path) -> dict:
    """Bounded tail, including tolerance for a writer's incomplete last line."""
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 512_000))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    return value
            except ValueError:
                pass
    except OSError:
        pass
    return {}


def run_path(run_id: str, root: Path = ROOT) -> Path:
    if not run_id or "\\" in run_id or any(p in {"", ".", ".."} for p in run_id.split("/")):
        raise ValueError("Invalid run ID")
    path = (root / run_id).resolve()
    if not any(path.is_relative_to((root / base).resolve()) for base in RUN_ROOTS):
        raise ValueError("Run is outside the artifact roots")
    # A link inside an archive must not expose another run or private directory.
    cursor = root
    for part in Path(run_id).parts:
        cursor = cursor / part
        if cursor.is_symlink() or (hasattr(cursor, "is_junction") and cursor.is_junction()):
            raise ValueError("Linked artifact directories are not supported")
    return path


def _linked(entry: os.DirEntry) -> bool:
    return entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction())


def discover(root: Path = ROOT) -> tuple[list[Path], list[Path]]:
    runs, jobs = [], []

    # One directory listing per folder; DirEntry type checks avoid a stat per probe.
    def visit(path: Path, depth: int) -> None:
        try:
            with os.scandir(path) as listing:
                entries = {entry.name: entry for entry in listing}
        except OSError:
            return

        def is_file(name: str) -> bool:
            entry = entries.get(name)
            try:
                return entry is not None and entry.is_file()
            except OSError:
                return False

        if is_file("job.json"):
            jobs.append(path)
        if is_file("evolution_config.json"):
            runs.append(path)
            return
        spec = read_json(path / "run_spec.json") if is_file("run_spec.json") else {}
        if spec_artifact(spec) == "":
            runs.append(path)
            return
        config = read_json(path / "run_config.json") if is_file("run_config.json") else {}
        if config and ("condition" in config or config.get("agent_mode") == "codex" or
                       "codex_session.jsonl" in entries):
            runs.append(path)
            return
        if depth == 0:
            return
        for name, entry in entries.items():
            try:
                is_directory = entry.is_dir() and not _linked(entry)
            except OSError:
                continue
            if is_directory and name not in SKIP and not name.startswith((".", "x_")):
                visit(path / name, depth - 1)

    for base in RUN_ROOTS:
        path = root / base
        if not (path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())):
            visit(path, 5)
    return sorted(set(runs)), sorted(set(jobs))


def live_containers() -> tuple[dict[str, str], str | None]:
    try:
        listing = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                                 capture_output=True, text=True, timeout=5, check=True)
        # agents.launch names run containers ps-agent-*; avo-isolated-* predates the harness revamp.
        names = [name for name in listing.stdout.split() if name.startswith(("ps-agent-", "avo-isolated-"))]
        if not names:
            return {}, None
        result = subprocess.run(["docker", "inspect", "--format", "{{.Name}} {{json .Mounts}}", *names],
                                capture_output=True, text=True, timeout=5, check=True)
        mounts = {}
        for line in result.stdout.splitlines():
            name, value = line.split(" ", 1)
            for mount in json.loads(value):
                if mount.get("Destination") == "/results":
                    mounts[str(Path(mount["Source"]).resolve()).casefold()] = name.lstrip("/")
        return mounts, None
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}, "Docker process status unavailable; saved status is not proof a campaign is running."


def modified(paths: list[Path]) -> float:
    values = []
    for path in paths:
        try:
            values.append(path.stat().st_mtime)
        except OSError:
            pass
    return max(values, default=0)


def agent_identity(config: dict) -> dict:
    """Preserve recorded identities, including experiments from retired runners."""
    backend = config.get("agent_backend", "codex")
    backend = ("opencode" if backend in {"opencode", "OpenCodeAgent"}
               else config.get("harness") if config.get("harness") in {"tools", "raw"} else "codex")
    player = config.get("player")  # AVO records its player settings here; other runs may not
    model = player.get("model", config.get("model")) if isinstance(player, dict) else config.get("model")
    outer = config.get("optimizer_model")
    def provider(value):
        return value.split("/", 1)[0] if value and "/" in value and (backend == "opencode" or value.startswith(("openrouter/", "nanogpt/"))) else "openai"
    return {"agent_backend": backend, "model": model, "model_provider": provider(model),
            "optimizer_model": outer, "optimizer_provider": provider(outer) if outer else None}


AGENT_IDS = ("codex", "claude-code", "opencode", "opencode-lean", "antigravity", "bare", "lean-loop")
# Recorded identities of runs launched before the agents package existed.
LEGACY_AGENTS = {"codex": "codex", "tools": "bare", "raw": "bare-raw (legacy)", "opencode": "opencode (legacy)"}
# run_spec.json schemas: v1 named a mode (baseline, baseline-plus, campaign); v2 names a harness (then
# called a framework) and an agent (then called a harness); v3 says harness and agent.
SPEC_SCHEMAS = ("run-spec-v1", "run-spec-v2", SPEC_SCHEMA)


def read_run_spec(path: Path) -> dict:
    """`run_spec.json` sits in the run output directory; for harnesses with an artifact
    subfolder (AVO's `campaign/`) that is the parent of the directory the catalog identifies."""
    for candidate in (path / "run_spec.json", path.parent / "run_spec.json"):
        spec = read_json(candidate)
        if spec.get("schema") in SPEC_SCHEMAS and (candidate.parent == path or spec_artifact(spec) == path.name):
            return spec
    return {}


def spec_artifact(spec: dict) -> str | None:
    """The artifact subfolder a run spec's harness writes to; None if this is no run spec."""
    if spec.get("schema") not in SPEC_SCHEMAS:
        return None
    harness = HARNESSES.get(mode_identity(spec.get("mode"))[0] if spec["schema"] == "run-spec-v1"
                            else current_names(spec)["harness"])
    return harness.artifact if harness else ""


def mode_identity(mode: str | None, budget: dict | None = None, world_model_mode: str | None = None) -> tuple[str, dict]:
    """(harness, options) for a run recorded with a v1 mode or a legacy condition."""
    budget = budget or {}
    if mode == "campaign":
        options = {key: budget.get(key) for key in ("max_evaluations", "research_moves", "solver_moves")}
        return "avo", {**options, "world_model_mode": world_model_mode}
    # Historical variants such as baseline-plus-plus keep their notes directory.
    return "agentic", {"max_steps": budget.get("max_steps"), "notes": str(mode or "").startswith("baseline-plus")}


def identity(harness: str, options: dict) -> dict:
    options = {key: value for key, value in options.items() if value is not None}
    known = HARNESSES.get(harness)
    return {"harness": harness, "options": options,
            "variant": known.variant_label(options) if known else harness}


def normalized_spec(path: Path, config: dict, is_avo: bool) -> dict:
    """One identity for every run: `run_spec.json` first, else the legacy config."""
    spec = read_run_spec(path)
    if spec.get("schema") in ("run-spec-v2", SPEC_SCHEMA):
        names = current_names(spec)
        fields = ("agent", "model", "optimizer_model", "optimizer_effort", "effort", "game_id", "backend_url",
                  "max_wall_seconds", "provider", "continued_from", "created_at")
        return {**identity(names["harness"], spec.get("options") or {}),
                **{key: names.get(key) for key in fields}, "spec_source": "run_spec"}
    if spec:
        budget = spec.get("budget") or {}
        fields = ("model", "optimizer_model", "optimizer_effort", "effort", "game_id", "backend_url",
                  "provider", "continued_from", "created_at")
        return {**identity(*mode_identity(spec.get("mode"), budget, spec.get("world_model_mode"))),
                "agent": current_names(spec)["agent"], **{key: spec.get(key) for key in fields},
                "max_wall_seconds": budget.get("max_wall_seconds"), "spec_source": "run_spec"}
    recorded = agent_identity(config)
    agent = LEGACY_AGENTS.get(recorded["agent_backend"], recorded["agent_backend"])
    if is_avo:
        player = config.get("player") or {}
        settings = config.get("profile_settings") or {}
        budget = {"max_evaluations": config.get("max_evaluations"), "research_moves": player.get("max_environment_steps"),
                  "solver_moves": config.get("fresh_solver_max_environment_steps")}
        return {**identity(*mode_identity("campaign", budget, config.get("world_model_mode"))),
                "agent": agent, "model": player.get("model"),
                "optimizer_model": config.get("optimizer_model"), "optimizer_effort": config.get("optimizer_effort"),
                "effort": player.get("effort"), "game_id": settings.get("game_id"),
                "backend_url": settings.get("backend_url"), "max_wall_seconds": config.get("max_wall_seconds"),
                "provider": config.get("provider") or "", "continued_from": None, "created_at": None,
                "spec_source": "legacy"}
    return {**identity(*mode_identity(config.get("condition"), {"max_steps": config.get("max_steps")})),
            "agent": agent, "model": config.get("model"), "optimizer_model": None, "optimizer_effort": None,
            "effort": config.get("reasoning_effort"), "game_id": config.get("game_id"),
            "backend_url": config.get("backend_url"), "max_wall_seconds": config.get("max_wall_seconds"),
            "provider": config.get("provider") or "", "continued_from": config.get("continuation_from"),
            "created_at": None, "spec_source": "legacy"}


def normalized_row(row: dict) -> dict:
    """Harness/agent for a queued manifest row that has no artifacts yet."""
    names = current_names(row)
    backend = row.get("agent_backend", "codex")
    agent = names["agent"] or LEGACY_AGENTS.get(backend, backend)
    if names["harness"]:
        return {**identity(names["harness"], row.get("options") or {}), "agent": agent}
    mode = row.get("mode") or ("campaign" if row.get("kind") == "avo" else row.get("condition"))
    return {**identity(*mode_identity(mode, row.get("budget"), row.get("world_model_mode"))), "agent": agent}


def result_inputs(config: dict, evaluations: list[dict], finalized: bool) -> dict:
    """Only the fields the browser results projection reads, so result pages need
    no per-run archive requests."""
    def get(value, *keys):
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value

    def compact(e: dict) -> dict:
        score = e.get("score") or {}
        return {"candidate_id": e.get("candidate_id"), "fitness": e["fitness"], "success": e.get("success"),
                "environment_steps": e.get("environment_steps"), "finish_reason": e.get("finish_reason"),
                "score": {"win_levels": get(score, "win_levels"),
                          "environment_task": {"score": {"win_levels": get(score, "environment_task", "score", "win_levels")}},
                          "research_score": {"win_levels": get(score, "research_score", "win_levels")},
                          "research_environment_actions": get(score, "research_environment_actions"),
                          "search_session_elapsed_seconds": get(score, "search_session_elapsed_seconds")}}

    player = config.get("player") or {}
    return {"config": {"player": {k: player.get(k) for k in ("effort", "max_environment_steps", "max_wall_seconds")},
                       "optimizer_effort": config.get("optimizer_effort"), "max_evaluations": config.get("max_evaluations"),
                       "fresh_solver_max_environment_steps": config.get("fresh_solver_max_environment_steps"),
                       "initial_observation": {"progress": {"win_levels": get(config, "initial_observation", "progress", "win_levels")}}},
            "evaluations": [compact(e) for e in evaluations
                            if isinstance(e.get("fitness"), (int, float)) and not isinstance(e["fitness"], bool)
                            and math.isfinite(e["fitness"])],
            "finalized": finalized}


def level_fields(config: dict, options: dict, result: dict) -> dict:
    """Where a direct-play run started, the level it was a task on (one level only), and that level's score.

    ``stop_after_levels`` counts from the start level (harnesses/levels.py), so stopping after one level is the
    one-level task, also for runs recorded before start levels existed (level 1).
    """
    start = config.get("start_level") or options.get("start_level") or 1
    one_level = options.get("one_level") is True or (config.get("stop_after_levels") or options.get("stop_after_levels")) == 1
    score = {key: result.get(f"level_{key}") for key in ("solved", "moves", "shortest", "ratio")}
    return {"start_level": start, "level": start if one_level else None,
            "level_score": score if result.get("level_solved") is not None else None}


def harness2_rollouts(path: Path, options: dict) -> dict:
    """Harness² runs one direct player per rollout under rollouts/<label>: 4k selection rollouts + 1 fresh final run.

    A per-level run keeps them under levels/L<k>/rounds/R<n>/rollouts/<label>; its round count is
    open, so it has no planned total."""
    per_level = bool(options.get("levels"))
    pattern = "levels/*/rounds/*/rollouts/*" if per_level else "rollouts/*"
    started = sorted((p for p in path.glob(pattern) if (p / "run_config.json").is_file()),
                     key=lambda p: (p / "run_config.json").stat().st_mtime)
    done = [p for p in started if read_json(p / "result.json").get("status") == "completed"]
    current = next((p for p in reversed(started) if p not in done), None)
    k = options.get("k") if isinstance(options.get("k"), int) else 1
    # levels/L<k>/rounds/R<n>/rollouts/<label> -> "L<k> R<n> <label>"
    name = (f"{current.parents[3].name} {current.parents[1].name} {current.name}" if per_level else current.name) \
        if current else None
    return {"done": len(done), "total": None if per_level else 4 * k + 1, "current": name,
            "current_actions": last_record(current / "transitions.jsonl").get("action_index") if current else None,
            "paths": [p / name for p in started for name in ("transitions.jsonl", "result.json")]}


ARCHIVED = "output/workbench/archived.json"


def archived_runs(root: Path = ROOT) -> set[str]:
    """Run ids the user moved to the archive; the run directories stay where they are."""
    runs = read_json(root / ARCHIVED).get("runs")
    return {r for r in runs if isinstance(r, str)} if isinstance(runs, list) else set()


_archive_lock = threading.Lock()


def set_archived(run_ids: list[str], archived: bool, root: Path = ROOT) -> set[str]:
    from workbench.experiments import write_json  # atomic, one staging file per save
    with _archive_lock:
        current = archived_runs(root)
        for run_id in run_ids:
            # Rejects ids outside the artifact roots; a deleted run may still leave the archive.
            if not run_path(run_id, root).is_dir() and not (run_id in current and not archived):
                raise ValueError(f"No such run: {run_id}")
        current = current | set(run_ids) if archived else current - set(run_ids)
        path = root / ARCHIVED
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, {"runs": sorted(current)})
    return current


STOPPED_RUNS = "stopped_runs.json"


def stopped_runs(job_dir: Path) -> set[str]:
    """Run folders (`run-0001`) of a batch the user stopped one by one; the batch worker and the
    catalog record them as cancelled (shown "stopped"), not failed."""
    runs = read_json(job_dir / STOPPED_RUNS).get("runs")
    return {r["run"] for r in runs if isinstance(r, dict) and isinstance(r.get("run"), str)} if isinstance(runs, list) else set()


def job_run_name(row: dict) -> str:
    """A batch row's run folder name (`run-0001`), the key of the per-run stop."""
    return Path(str(row.get("output") or "")).name


_recent: dict[str, tuple[float, dict]] = {}
_recent_lock = threading.Lock()
RECENT_LIMIT_SECONDS = 120  # an older copy (e.g. after a night) is rebuilt before it is served


def remember_snapshot(root: Path, data: dict) -> None:
    """Offer a fresh snapshot (e.g. the /catalog rebuild) to `recent_snapshot` readers."""
    _recent[str(root)] = (time.monotonic(), data)


def recent_snapshot(root: Path = ROOT, max_age: float = 15) -> dict:
    """One shared run-tree scan for the pages that only need it every few seconds (results,
    benchmarks, diary, comparisons). A copy older than `max_age` is still returned at once while one
    background scan (without the Docker probe) replaces it; a missing copy, or one older than
    RECENT_LIMIT_SECONDS, is rebuilt while the caller waits."""
    def rebuild() -> dict:
        data = snapshot(root, containers={})
        remember_snapshot(root, data)
        return data

    def refresh() -> None:
        try:
            rebuild()
        except Exception:  # keep the previous copy; the next caller retries
            pass
        finally:
            _recent_lock.release()

    limit = max(max_age, RECENT_LIMIT_SECONDS)
    hit = _recent.get(str(root))
    if hit is None or time.monotonic() - hit[0] > limit:
        with _recent_lock:
            hit = _recent.get(str(root))
            return hit[1] if hit and time.monotonic() - hit[0] <= limit else rebuild()
    if time.monotonic() - hit[0] > max_age and _recent_lock.acquire(blocking=False):
        threading.Thread(target=refresh, daemon=True).start()
    return hit[1]


def snapshot(root: Path = ROOT, containers: dict | None = None) -> dict:
    paths, job_paths = discover(root)
    warnings = []
    if containers is None:
        containers, warning = live_containers()
        if warning:
            warnings.append(warning)
    jobs, owners, stopped_ids = [], {}, set()
    for path in job_paths:
        job = read_json(path / "job.json")
        stopped = stopped_runs(path)
        heartbeat = job.get("heartbeat", 0)
        fresh = isinstance(heartbeat, (int, float)) and time.time() - heartbeat < 20
        status = job.get("status", "unknown")
        if status in {"starting", "running", "stopping"} and not fresh:
            status = "unconfirmed"
        # A worker from before per-run stops records a stopped run as failed: the batch did not fail.
        if status == "failed" and stopped and not job.get("error") and all(
                job_run_name(row) in stopped for row in job.get("runs", []) if row.get("status") == "failed"):
            status = "cancelled"
        job_id = path.relative_to(root).as_posix()
        kind = job.get("config", {}).get("kind")
        resumable = kind in {"avo", "matrix"} and status in {"paused", "cancelled", "failed"} and not job.get("resumed_as")
        dismissed = job.get("dismissed_from_runs_at")
        jobs.append({"id": job_id, "kind": kind, "status": status,
                     "comparison": job.get("config", {}).get("comparison", False),
                     "created_at": job.get("created_at"), "parallel": job.get("config", {}).get("parallel"),
                     "error": job.get("error"), "runs": [current_names(row) for row in job.get("runs", [])],
                     "can_pause": kind in {"avo", "matrix"} and fresh and status in {"starting", "running"},
                     "can_stop": fresh and status in {"starting", "running"}, "can_resume": resumable,
                     "can_dismiss": resumable and not dismissed,
                     "dismissed_from_runs_at": dismissed,
                     "recovery_of": job.get("recovery_of"), "resumed_as": job.get("resumed_as")})
        for row in job.get("runs", []):
            owners[row.get("id")] = (job_id, row, fresh)
            if job_run_name(row) in stopped:
                stopped_ids.add(row.get("id"))
    rows = []
    terminal_children = {}
    for path in paths:
        run_id = path.relative_to(root).as_posix()
        is_avo = (path / "evolution_config.json").is_file()
        config = read_json(path / ("evolution_config.json" if is_avo else "run_config.json"))
        owner = owners.get(run_id)
        # A resumed AVO campaign marks its run folder; a continued run marks itself (workbench/runs.py).
        recovery = read_json(path.parent / "recovery.json") if is_avo and owner else (
            read_json(path / "recovery.json") if not is_avo else {})
        # The container mounts the run folder at /results (AVO records into its campaign/ subfolder).
        container = containers.get(str((path.parent if is_avo else path).resolve()).casefold())
        status, status_source = "unconfirmed", "No current process confirmation"
        if owner:
            status = owner[1].get("status", "queued")
            status_source = "Batch worker heartbeat" if owner[2] else "Saved batch record"
            if not owner[2] and status in {"running", "starting", "queued"}:
                status = "unconfirmed"
        if container:
            status, status_source = "running", "Docker reports the campaign container running"
        result = read_json(path / ("evolution_summary.json" if is_avo else "result.json"))
        error = read_json(path / "error.json")
        legacy_enqueue = is_avo and legacy_enqueue_backend(config)
        needs_assistance = error.get("status") == "needs_assistance" or (
            legacy_enqueue and owner is not None and owner[1].get("status") == "failed"
        )
        assistance_reason = error.get("error") or (
            "This Enqueue campaign used the legacy engine backend. Start a new campaign on port 8001."
            if legacy_enqueue else None
        )
        lineage = read_json(path / "lineage.json") if is_avo else {}
        evaluations = [e for e in lineage.get("evaluations", []) if isinstance(e, dict)]
        candidates = [e for e in lineage.get("candidates", []) if isinstance(e, dict)]
        candidate = candidates[-1].get("candidate_id", "") if candidates else ""
        if not candidate.startswith("x_") or not candidate[2:].isdigit():
            candidate = ""
        current = path / candidate if candidate else path
        if result and not container and not (owner and owner[2] and status == "running"):
            status, status_source = result.get("status", "completed"), "Final result artifact"
            if is_avo and config.get("world_model_mode", "off") != "off" and not (path / "world_model.md").is_file():
                status, status_source = "failed", "Required final world_model.md missing"
        elif error and not container:
            status, status_source = "failed", "Needs assistance: infrastructure failure" if needs_assistance else "Error artifact"
        if needs_assistance and status == "failed" and not container:
            status_source = "Needs assistance: inspect the failure before a new campaign"
        if status == "failed" and run_id in stopped_ids and not container:
            status, status_source = "cancelled", "Stopped by you (per-run stop)"
        if result:
            terminal_children[run_id] = status if status in {"completed", "failed"} else "completed"
        elif error:
            terminal_children[run_id] = "failed"
        if run_id in terminal_children and run_id in stopped_ids and status == "cancelled":
            terminal_children[run_id] = "cancelled"
        transition = last_record(path / "transitions.jsonl") if not is_avo else {}
        spec = normalized_spec(path, config, is_avo)
        rollouts = harness2_rollouts(path, spec["options"]) if spec["harness"] == "harness2" else None
        fitness = [e["fitness"] for e in evaluations if isinstance(e.get("fitness"), (int, float))
                   and not isinstance(e["fitness"], bool) and math.isfinite(e["fitness"])]
        solved = result.get("success" if is_avo else "solved") is True or any(e.get("success") is True for e in evaluations)
        activity = modified([path / "run_config.json", path / "evolution_config.json", path / "lineage.json",
                             path / "result.json", path / "evolution_summary.json", path / "transitions.jsonl",
                             current / "research/evidence.jsonl", current / "evaluation/evidence.jsonl",
                             path / "optimizer_analysis/conversation.jsonl", *(rollouts["paths"] if rollouts else [])])
        batch = owner[0] if owner else ("/".join(run_id.split("/")[:2]) if run_id.startswith("output/avo-") else str(path.parent.relative_to(root)).replace("\\", "/"))
        can_resume = bool(is_avo and owner and owner[1].get("status") == "failed"
                          and not recovery.get("resumed_as") and not container and not needs_assistance)
        can_continue = (not is_avo and result.get("reason") == "step_budget_exhausted" and not solved
                        and not recovery.get("resumed_as"))
        rows.append({"id": run_id, "kind": "avo" if is_avo else "codex", "batch": batch,
                     **agent_identity(config),
                     **({"agent_backend": spec["agent"]} if spec["spec_source"] == "run_spec" else {}),
                     # Normalized identity shared by old and new runs (run_spec.json first).
                     "harness": spec["harness"], "variant": spec["variant"], "options": spec["options"],
                     "max_wall_seconds": spec["max_wall_seconds"], "agent": spec["agent"], "effort": spec["effort"],
                     "optimizer_effort": spec["optimizer_effort"],
                     # Harnesses without a run_config.json (Harness²) record the optimizer only in run_spec.json.
                     "optimizer_model": config.get("optimizer_model") or spec.get("optimizer_model"),
                     "provider": spec["provider"], "spec_source": spec["spec_source"],
                     "continued_from": spec["continued_from"],
                     "resumable": (can_resume or can_continue) and spec["agent"] in AGENT_IDS,
                     "log_href": f"/api/workbench/experiments/log?job={quote(owner[0], safe='')}&run={quote(Path(owner[1]['output']).name)}" if owner else None,
                     # Per-run stop (`POST /experiments/stop-run?job=<batch>&run=<job_run>`).
                     "job_run": (job_run_name(owner[1]) or None) if owner else None,
                     # A stale worker cannot act, but its run's own container can still be removed.
                     "can_stop": bool(owner and owner[1].get("status") in {"queued", "starting", "running"}
                                      and (owner[2] or str(container or "").startswith("ps-agent-"))
                                      and run_id not in stopped_ids),
                     "game_id": ((config.get("profile_settings") or {}).get("game_id") if is_avo else config.get("game_id")) or spec["game_id"],
                     "model": ((config.get("player") or {}).get("model") if is_avo else config.get("model")) or spec["model"],
                     "condition": config.get("condition") if not is_avo else None,
                     "world_model_mode": (config.get("world_model_mode") or spec["options"].get("world_model_mode") or "not-recorded") if is_avo else None,
                     "status": status, "status_source": status_source, "container": container,
                     "needs_assistance": needs_assistance,
                     "failure_reason": assistance_reason if needs_assistance else None,
                     "can_resume": can_resume,
                     "resumed_as": recovery.get("resumed_as"),
                     "solved": solved, "has_result": bool(result), "best_fitness": max(fitness) if fitness else None,
                     "levels": result.get("levels_completed", transition.get("after", {}).get("levels_completed")) if not is_avo else None,
                     "actions": result.get("action_count", transition.get("action_index")) if not is_avo else None,
                     "evaluated": len(evaluations), "budget": next((v for v in (config.get("max_evaluations" if is_avo else "max_steps"),
                                                spec["options"].get("max_evaluations" if is_avo else "max_steps")) if v is not None), None),
                     "candidate": candidate or None, "modified": activity * 1000,
                     "rollouts": {k: v for k, v in rollouts.items() if k != "paths"} if rollouts else None,
                     "can_continue": can_continue,
                     "href": f"/experiments/avo-lab.html?run={quote(run_id, safe='')}" if is_avo else f"/runs/detail.html?run={quote(run_id, safe='')}",
                     "config": config if not is_avo else {"player": config.get("player"), "optimizer_model": config.get("optimizer_model")},
                     **({"result_inputs": result_inputs(config, evaluations, bool(result))} if is_avo else
                        {"recorded_win_levels": next((v for v in (result.get("win_levels"), (transition.get("after") or {}).get("win_levels")) if v is not None), None),
                         **level_fields(config, spec["options"], result)})})
    # Queued children have no artifacts yet, but still belong in their batch.
    present = {r["id"] for r in rows}
    for run_id, (job_id, row, fresh) in owners.items():
        if run_id not in present:
            public_row = {k: v for k, v in current_names(row).items() if k not in {"command", "output", "mode"}}
            status, status_source = (row.get("status", "queued") if fresh or row.get("status") in {"paused", "cancelled", "failed", "completed"} else "unconfirmed"), "Batch worker"
            if status == "failed" and run_id in stopped_ids:
                status, status_source = "cancelled", "Stopped by you (per-run stop)"
            rows.append({**public_row, **normalized_row(row), "batch": job_id, "modified": 0, "status": status, "status_source": status_source, "solved": False,
                         "log_href": f"/api/workbench/experiments/log?job={quote(job_id, safe='')}&run={quote(Path(row.get('output', '')).name)}",
                         "job_run": job_run_name(row) or None,
                         "can_stop": bool(fresh and row.get("status") in {"queued", "starting", "running"} and run_id not in stopped_ids)})
    # A worker can disappear after its children have already written their final
    # artifacts, leaving the append-only job manifest with a stale "running"
    # status. Reconcile only the API snapshot: historical manifests stay intact,
    # and a job remains unconfirmed until every declared child is terminal.
    for job in jobs:
        child_ids = [row.get("id") for row in job.get("runs", [])]
        job["needs_assistance"] = any(row.get("needs_assistance") for row in rows if row["id"] in child_ids)
        if job["needs_assistance"]:
            job["can_resume"] = False
        if job["status"] == "unconfirmed" and any(str(row.get("container") or "").startswith("ps-agent-")
                                                  for row in rows if row["id"] in child_ids):
            job["can_stop"] = True  # the worker is gone; Stop removes these containers directly
        if job["status"] == "unconfirmed" and child_ids and all(child_id in terminal_children for child_id in child_ids):
            job["status"] = ("failed" if any(terminal_children[child_id] == "failed" for child_id in child_ids)
                             else "cancelled" if any(terminal_children[child_id] == "cancelled" for child_id in child_ids)
                             else "completed")
            job["status_source"] = "Terminal child artifacts"
    archived = archived_runs(root)
    for row in rows:
        row["archived"] = row["id"] in archived
    rows.sort(key=lambda r: (r["status"] == "running", r.get("modified", 0)), reverse=True)
    return {"runs": rows, "jobs": jobs, "warnings": warnings, "checked_at": time.time()}

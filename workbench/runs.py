"""Unified run matrix, launch and resume for `python -m agents.launch` (revamp contract §2-4)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from itertools import product
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from harnesses.base import Harness
from harnesses.registry import HARNESSES, get_harness

from workbench.catalog import (AGENT_IDS, ROOT, legacy_enqueue_backend, live_containers, normalized_spec,
                               read_json, run_path)
from workbench.agent_catalog import model_error, model_provider

Agent = Literal["codex", "claude-code", "opencode", "opencode-lean", "antigravity", "bare", "lean-loop"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]

LAUNCH = ["uv", "run", "python", "-m", "agents.launch"]
DEFAULT_BACKEND_URL = "http://host.docker.internal:8000"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "host.docker.internal"}
ENQUEUE_GAME = "ps_enqueue-v1"
ENQUEUE_PORT = 8001
MAX_RUNS = 120
ACTIVE = {"queued", "starting", "running", "stopping"}
NAME = r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,159}"


class Conflict(ValueError):
    """The request is valid but the run's current state forbids it (HTTP 409)."""


class HarnessChoice(BaseModel):
    """One harness with its options; the same harness may appear twice with different options."""
    model_config = ConfigDict(extra="forbid")
    id: str
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def known(cls, value: str) -> str:
        get_harness(value)
        return value

    def checked(self) -> dict[str, Any]:
        return get_harness(self.id).check_options(self.options)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    harnesses: list[HarnessChoice] = Field(min_length=1, max_length=6)
    agents: list[Agent] = Field(min_length=1, max_length=7)
    models: list[str] = Field(min_length=1, max_length=12)
    optimizer_model: str | None = None
    optimizer_effort: Effort | None = None
    efforts: list[Effort] = Field(default_factory=lambda: ["medium"], min_length=1, max_length=5)
    games: list[str] = Field(min_length=1, max_length=30)
    repeats: int = Field(default=1, ge=1, le=20)
    parallel: int = Field(default=1, ge=1, le=6)
    max_wall_seconds: int = Field(default=0, ge=0, le=30 * 86400, description="0 = unlimited")
    provider: str = Field(default="", pattern=r"^[a-z0-9][a-z0-9._/-]{0,63}$|^$")
    label: str = Field(default="", max_length=80)
    backend_url: str | None = None

    @field_validator("games", "models")
    @classmethod
    def safe_names(cls, values: list[str]) -> list[str]:
        if any(not re.fullmatch(NAME, v) for v in values):
            raise ValueError("Invalid game or model name")
        return list(dict.fromkeys(values))

    @field_validator("agents", "efforts")
    @classmethod
    def unique(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(values))

    @field_validator("optimizer_model")
    @classmethod
    def safe_model(cls, value: str | None) -> str | None:
        return cls.safe_names([value])[0] if value else None

    @field_validator("backend_url")
    @classmethod
    def valid_url(cls, value: str | None) -> str | None:
        return clean_url(value) if value else None


def clean_url(value: str) -> str:
    url = urlparse(value)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Use an HTTP backend URL without credentials, query or fragment")
    return value.rstrip("/")


def default_backend_url() -> str:
    """One setting for every agent: all of them run inside Docker."""
    return clean_url(os.environ.get("WORKBENCH_BACKEND_URL") or DEFAULT_BACKEND_URL)


def game_backend(game: str, backend_url: str) -> str:
    """Enqueue needs the `PUZZLESCRIPT_METHOD=ondemand` engine, which only the
    dedicated runtime (scripts/start-enqueue-backend.ps1, ARC port 8001) runs."""
    url = urlparse(backend_url)
    if game == ENQUEUE_GAME and url.hostname in LOCAL_HOSTS and (url.port or 80) != ENQUEUE_PORT:
        return urlunparse(url._replace(netloc=f"{url.hostname}:{ENQUEUE_PORT}"))
    return backend_url


def launch_command(*, harness: Harness, options: dict, agent: str, model: str, effort: str, game_id: str,
                   backend_url: str, output: Path, max_wall_seconds: int, optimizer_model: str | None = None,
                   optimizer_effort: str | None = None, provider: str = "", resume: bool = False,
                   continue_from: Path | None = None) -> list[str]:
    command = [*LAUNCH, "--harness", harness.id, "--agent", agent, "--model", model, "--effort", effort,
               "--game-id", game_id, "--backend-url", backend_url, "--output-dir", str(output),
               "--max-wall-seconds", str(int(max_wall_seconds or 0))]
    for option in harness.options:
        value = options.get(option.name, option.default)
        if option.kind == "bool":
            command += [option.flag] if value else []
        else:
            command += [option.flag, str(value)]
    if harness.optimizer:
        command += ["--optimizer-model", optimizer_model or model, "--optimizer-effort", optimizer_effort or effort]
    if provider:
        command += ["--provider", provider]
    if resume:
        command.append("--resume")
    if continue_from is not None:
        command += ["--continue-from", str(continue_from)]
    return command


def validate_request(config: RunRequest) -> tuple[list[tuple[str, str]], list[str]]:
    """Return the valid (agent, model) pairs plus warnings, or raise ValueError."""
    for choice in config.harnesses:
        choice.checked()
    optimizer = any(get_harness(choice.id).optimizer for choice in config.harnesses)
    if not optimizer:
        for field in ("optimizer_model", "optimizer_effort"):
            if field in config.model_fields_set:
                raise ValueError(f"{field} applies only to harnesses with an optimizer "
                                 f"({', '.join(f.id for f in HARNESSES.values() if f.optimizer)})")
    if config.provider:
        if any(h not in {"opencode", "opencode-lean", "bare", "lean-loop"} for h in config.agents):
            raise ValueError("Provider pinning applies only to the opencode, opencode-lean, bare and lean-loop agents")
        pinned = config.models + ([config.optimizer_model] if config.optimizer_model else [])
        if any(model_provider(m) not in {"openrouter", "nanogpt"} for m in pinned):
            raise ValueError("Provider pinning is only supported for OpenRouter and NanoGPT models")
        if "bare" in config.agents and any(model_provider(m) == "nanogpt" for m in pinned):
            raise ValueError("NanoGPT host pinning applies to the opencode agent only")
    pairs, warnings, fitting = [], [], set()
    for agent, model in product(config.agents, config.models):
        reason = model_error(agent, model)
        if reason is None:
            pairs.append((agent, model))
            fitting.add(model)
        elif len(config.agents) > 1:
            warnings.append(f"Skipped {agent} × {model}: {reason}")
        else:
            raise ValueError(reason)
    unmatched = [m for m in config.models if m not in fitting]
    if unmatched:
        raise ValueError(f"No selected agent runs {', '.join(unmatched)}")
    if optimizer and config.optimizer_model:
        for agent in {h for h, _ in pairs}:
            reason = model_error(agent, config.optimizer_model)
            if reason:
                raise ValueError(f"Optimizer model: {reason}")
    return pairs, warnings


def plan_matrix(config: RunRequest, directory: Path, root: Path = ROOT) -> tuple[list[dict], list[str]]:
    pairs, warnings = validate_request(config)
    backend = config.backend_url or default_backend_url()
    combos = list(product(config.games, config.harnesses, pairs, config.efforts, range(config.repeats)))
    if not combos:
        raise ValueError("The selection produces no runs")
    if len(combos) > MAX_RUNS:
        raise ValueError(f"A batch can contain at most {MAX_RUNS} runs (this selection has {len(combos)})")
    rows, matches = [], {}
    enqueue_warned = False
    for index, (game, choice, (agent, model), effort, repeat) in enumerate(combos, 1):
        url = game_backend(game, backend)
        if url != backend and not enqueue_warned:
            enqueue_warned = True
            warnings.append(f"{ENQUEUE_GAME} uses its dedicated ondemand engine at {url}; "
                            "start scripts/start-enqueue-backend.ps1 and keep it running")
        harness, options = get_harness(choice.id), choice.checked()
        output = directory / f"run-{index:04d}"
        optimizer_model = (config.optimizer_model or model) if harness.optimizer else None
        optimizer_effort = (config.optimizer_effort or effort) if harness.optimizer else None
        command = launch_command(harness=harness, options=options, agent=agent, model=model, effort=effort,
                                 game_id=game, backend_url=url, output=output, max_wall_seconds=config.max_wall_seconds,
                                 optimizer_model=optimizer_model, optimizer_effort=optimizer_effort,
                                 provider=config.provider)
        artifact = output / harness.artifact if harness.artifact else output
        match_id = matches.setdefault((game, agent, model, effort, repeat), f"match-{len(matches) + 1:04d}")
        rows.append({"id": artifact.relative_to(root).as_posix(), "launcher": "harnesses",
                     "kind": "avo" if harness.id == "avo" else "codex", "harness": harness.id,
                     "options": options, "variant": harness.variant_label(options), "agent": agent,
                     "agent_backend": agent, "model": model, "model_provider": model_provider(model),
                     "optimizer_model": optimizer_model, "effort": effort, "optimizer_effort": optimizer_effort,
                     "game_id": game, "backend_url": url, "provider": config.provider or None,
                     "repeat": repeat + 1, "match_id": match_id, "pair_id": None,
                     "max_wall_seconds": config.max_wall_seconds, "output": str(output),
                     "command": command, "status": "queued"})
    return rows, warnings


def write_json(path: Path, value: dict) -> None:
    from workbench.experiments import write_json as atomic_write
    atomic_write(path, value)


def new_job_directory(root: Path, label: str = "") -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40]
    name = datetime.now().strftime("%Y%m%dT%H%M%S") + (f"-{slug}" if slug else "") + "-" + uuid4().hex[:8]
    return root / "output/workbench" / name


def start_job(directory: Path, manifest: dict, root: Path) -> None:
    """Persist the manifest and detach the bounded batch worker."""
    write_json(directory / "job.json", manifest)
    try:
        with (directory / "worker.log").open("wb") as log:
            subprocess.Popen([sys.executable, "-m", "workbench.experiment_job", str(directory)], cwd=root,
                             stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        manifest.update(status="failed", error=str(exc))
        write_json(directory / "job.json", manifest)
        raise


def launch_matrix(config: RunRequest, root: Path = ROOT) -> dict:
    directory = new_job_directory(root, config.label)
    rows, warnings = plan_matrix(config, directory, root)
    directory.mkdir(parents=True, exist_ok=False)
    manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "heartbeat": time.time(), "status": "starting",
                "config": {"kind": "matrix", "launcher": "harnesses", **config.model_dump(), "comparison": False},
                "warnings": warnings, "runs": rows}
    start_job(directory, manifest, root)
    return {"job_id": directory.relative_to(root).as_posix(), "id": directory.relative_to(root).as_posix(),
            "count": len(rows), "warnings": warnings}


# ---------------------------------------------------------------- resume

def find_owner(run_id: str, root: Path) -> tuple[Path, dict, dict, bool] | None:
    for manifest_path in (root / "output/workbench").glob("*/job.json"):
        manifest = read_json(manifest_path)
        row = next((r for r in manifest.get("runs", []) if r.get("id") == run_id), None)
        if row is not None:
            heartbeat = manifest.get("heartbeat", 0)
            fresh = isinstance(heartbeat, (int, float)) and time.time() - heartbeat < 20
            return manifest_path.parent, manifest, row, fresh
    return None


def plan_resume(run_id: str, output: Path, root: Path = ROOT, carry_moves: bool = False,
                mounts: dict[str, str] | None = None) -> tuple[dict, Path]:
    """Prepare one restarted run in `output`; returns its manifest row and the source
    marker path. Harnesses that resume (AVO) copy the saved run and pass `--resume`;
    harnesses that continue (agentic) replay the parent with `--continue-from`."""
    path = run_path(run_id, root)
    is_avo = (path / "evolution_config.json").is_file()
    config = read_json(path / ("evolution_config.json" if is_avo else "run_config.json"))
    spec = normalized_spec(path, config, is_avo)
    if not config and spec["spec_source"] != "run_spec":
        raise ValueError("Run not found")
    if spec["agent"] not in AGENT_IDS:
        raise Conflict(f"Runs recorded with the {spec['agent']} agent cannot be resumed")
    if not spec["model"] or not spec["game_id"]:
        raise ValueError("The saved run does not record its model and game")
    owner = find_owner(run_id, root)
    if owner and owner[3] and owner[2].get("status") in ACTIVE:
        raise Conflict("This run is still active in its batch")
    harness = HARNESSES.get(spec["harness"])
    if harness is None:
        raise Conflict(f"The {spec['harness']} harness no longer exists")
    options = harness.check_options({k: v for k, v in spec["options"].items()
                                       if k in {o.name for o in harness.options}}
                                      | ({"carry_moves": True} if carry_moves else {}))
    common = dict(harness=harness, options=options, agent=spec["agent"], model=spec["model"],
                  effort=spec["effort"] or "medium", game_id=spec["game_id"],
                  backend_url=spec["backend_url"] or default_backend_url(), output=output,
                  max_wall_seconds=spec["max_wall_seconds"] or 0, provider=spec["provider"] or "")
    # The container mounts the run output folder (the parent of an artifact subfolder such as campaign/).
    folder = path.parent if harness.artifact and path.name == harness.artifact else path
    if (mounts if mounts is not None else live_containers()[0]).get(str(folder.resolve()).casefold()):
        raise Conflict("Docker reports this run still running")
    if harness.restart == "resume":
        if not harness.artifact or path.name != harness.artifact:
            raise ValueError(f"Only runs saved as <run>/{harness.artifact} can be resumed")
        marker = path.parent / "recovery.json"
        if read_json(marker).get("resumed_as"):
            raise Conflict("This run already has a recovery")
        if read_json(path / "error.json").get("status") == "needs_assistance":
            raise Conflict("Backend needs assistance; inspect the error and start a new campaign after repair")
        if legacy_enqueue_backend(config):
            raise Conflict("Legacy Enqueue engine cannot be resumed; start a new campaign on port 8001")
        from workbench.experiments import prepare_avo_recovery
        _, complete = prepare_avo_recovery(path.parent, output)
        if complete:
            shutil.rmtree(output, ignore_errors=True)
            raise ValueError("This campaign already has a final result")
        artifact = output / harness.artifact
        command = launch_command(**common, optimizer_model=spec["optimizer_model"],
                                 optimizer_effort=spec["optimizer_effort"], resume=True)
    else:
        marker = path / "recovery.json"
        if read_json(marker).get("resumed_as"):
            raise Conflict("This run already has a continuation")
        if read_json(path / "result.json").get("solved") is True:
            raise ValueError("This run already solved its game")
        artifact = output
        command = launch_command(**common, optimizer_model=spec["optimizer_model"],
                                 optimizer_effort=spec["optimizer_effort"], continue_from=path)
    row = {"id": artifact.relative_to(root).as_posix(), "launcher": "harnesses",
           "kind": "avo" if harness.id == "avo" else "codex", "harness": harness.id, "options": options,
           "variant": harness.variant_label(options), "agent": spec["agent"], "agent_backend": spec["agent"],
           "model": spec["model"], "model_provider": model_provider(spec["model"]),
           "optimizer_model": spec["optimizer_model"] if harness.optimizer else None, "effort": spec["effort"],
           "optimizer_effort": spec["optimizer_effort"] if harness.optimizer else None, "game_id": spec["game_id"],
           "provider": spec["provider"] or None, "repeat": 1,
           "pair_id": None, "resumed_from": run_id, "max_wall_seconds": int(spec["max_wall_seconds"] or 0),
           "output": str(output), "command": command, "status": "queued"}
    return row, marker


def resume_runs(run_ids: list[str], root: Path = ROOT, recovery_of: str | None = None,
                skip_unavailable: bool = False, carry_moves: bool = False) -> dict:
    """One recovery batch for the given runs. With `skip_unavailable`, runs that
    are complete, solved or already resumed are left out instead of failing."""
    directory = new_job_directory(root, "resume")
    if not directory.resolve().is_relative_to((root / "output/workbench").resolve()):
        raise ValueError("Recovery output is outside Workbench")
    rows, markers, skipped = [], [], []
    mounts = live_containers()[0]  # one Docker probe for the whole selection
    try:
        for run_id in run_ids:
            output = directory / f"run-{len(rows) + 1:04d}"
            try:
                row, marker = plan_resume(run_id, output, root, carry_moves, mounts)
            except ValueError as exc:
                if not skip_unavailable:
                    raise
                skipped.append(f"{run_id}: {exc}")
                continue
            rows.append(row)
            markers.append(marker)
        if not rows:
            raise ValueError("No run in this selection can be resumed" + (f" ({'; '.join(skipped)})" if skipped else ""))
        directory.mkdir(parents=True, exist_ok=True)
        wall = max(int(r["max_wall_seconds"]) for r in rows)
        manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "heartbeat": time.time(),
                    "status": "starting", "recovery_of": recovery_of or run_ids[0], "skipped": skipped,
                    "config": {"kind": "matrix", "launcher": "harnesses", "parallel": min(len(rows), 6),
                               "repeats": 1, "comparison": False, "budget": {"max_wall_seconds": wall}},
                    "runs": rows}
        stamp = datetime.now(timezone.utc).isoformat()
        for row, marker in zip(rows, markers):
            write_json(marker, {"resumed_as": row["id"], "created_at": stamp})
        try:
            start_job(directory, manifest, root)
        except OSError:
            for marker in markers:
                marker.unlink(missing_ok=True)
            raise
    except BaseException:
        if directory.is_dir() and not (directory / "job.json").is_file():
            shutil.rmtree(directory, ignore_errors=True)
        raise
    job_id = directory.relative_to(root).as_posix()
    return {"job_id": job_id, "id": job_id, "runs": [r["id"] for r in rows], "run_id": rows[0]["id"],
            "run": rows[0]["id"], "count": len(rows), "skipped": skipped}

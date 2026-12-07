"""Run control: stop, steer and resume a run; everything else (time limits, spot GPUs, budgets) is a rule for
when to call them.

- ``stop``: the agent's turn ends after its current step and the run ends with reason ``stopped`` (result.json is
  written as for any other end). Written to the run folder's ``control.json``, which the run reads (the folder is
  mounted into the run's container).
- ``steer TEXT``: TEXT is shown to the player at its next step, as "[note from the operator] TEXT": under the next
  tool result (agents with the ``after_tool`` capability) or with the next turn's instruction, whichever comes
  first. Waiting messages are files in ``steer/``; each shown one is logged in ``steer.jsonl``.
- ``resume RUN``: a stopped, failed or killed run goes on in a new folder next to it (``<name>-resumeN``): the same
  harness, agent, model and options; the game replayed to the same board and move count; the player's files; and
  the conversation as the run left it, up to its last complete answer and that answer's tool results (OpenCode:
  imported as its own session). ``--message`` is shown with the first instruction, ``--max-steps`` sets a new
  action budget, ``--endpoint`` another self-hosted model server.

Also (self-hosted ``vast/`` models only): ``pause``/``unpause`` hold the next model call; ``endpoint`` moves the
calls to another server; a call waits up to ``max_outage_minutes`` (default 60) for an unreachable server.

Usage:
    uv run python -m agents.control status          [RUN_DIR ...]
    uv run python -m agents.control stop            [RUN_DIR ...]
    uv run python -m agents.control steer TEXT      [RUN_DIR ...]
    uv run python -m agents.control resume RUN_DIR  [--message TEXT] [--max-steps N] [--endpoint URL] [--dry-run]
    uv run python -m agents.control pause|unpause   [RUN_DIR ...]
    uv run python -m agents.control endpoint URL    [RUN_DIR ...]
    uv run python -m agents.control max-outage MINUTES [RUN_DIR ...]
Without RUN_DIR: every run whose container is running now (found through each run folder's launcher.json).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

CONTROL = "control.json"
OUTAGES = "outages.jsonl"
STATES = ("run", "pause", "stop")
MAX_OUTAGE_MINUTES = 60
ROOT = Path(__file__).resolve().parents[1]


def read(folder: Path) -> dict:
    """The run's control settings; the defaults when there is no (readable) control.json."""
    settings = {"state": "run", "endpoint": "", "max_outage_minutes": MAX_OUTAGE_MINUTES}
    try:
        stored = json.loads((Path(folder) / CONTROL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    if isinstance(stored, dict):
        if stored.get("state") in STATES:
            settings["state"] = stored["state"]
        if isinstance(stored.get("endpoint"), str):
            settings["endpoint"] = stored["endpoint"].rstrip("/")
        if isinstance(stored.get("max_outage_minutes"), (int, float)) and stored["max_outage_minutes"] > 0:
            settings["max_outage_minutes"] = stored["max_outage_minutes"]
    return settings


def write(folder: Path, **changes) -> dict:
    settings = {**read(folder), **changes, "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    path = Path(folder) / CONTROL
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=1), encoding="utf-8")
    os.replace(temporary, path)
    return settings


def stopped(folder: Path | None) -> bool:
    return folder is not None and read(folder)["state"] == "stop"


# ---------------------------------------------------------------- steer

STEER_DIR = "steer"  # one file per waiting message
STEER_LOG = "steer.jsonl"  # every message, when and where it was shown
STEER_HEAD = "[note from the operator] "


def steer(folder: Path, text: str) -> Path:
    """A message for the player, shown at its next step (under the next tool result, or with the next turn's
    instruction, whichever comes first)."""
    pending = Path(folder) / STEER_DIR
    pending.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    temporary = pending / f"{stamp}.tmp"
    temporary.write_text(text.strip(), encoding="utf-8")
    path = pending / f"{stamp}.txt"
    os.replace(temporary, path)
    return path


def take_steers(folder: Path | None, where: str) -> str:
    """The waiting messages as one text (empty when none), each taken once and logged with ``where``."""
    pending = Path(folder) / STEER_DIR if folder is not None else None
    if pending is None or not pending.is_dir():
        return ""
    texts = []
    for path in sorted(pending.glob("*.txt")):
        taken = path.with_suffix(".taken")
        try:
            os.replace(path, taken)  # once only, even with two readers
        except OSError:
            continue
        text = taken.read_text(encoding="utf-8").strip()
        taken.unlink(missing_ok=True)
        if text:
            texts.append(text)
            with (Path(folder) / STEER_LOG).open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"text": text, "where": where, "written": path.stem,
                                         "shown": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n")
    return "\n\n".join(STEER_HEAD + text for text in texts)


def log_hold(folder: Path, entry: dict) -> None:
    """One held call (a pause or an outage) in outages.jsonl."""
    with (Path(folder) / OUTAGES).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry) + "\n")


# ---------------------------------------------------------------- the command

def running_runs() -> list[Path]:
    """Run folders whose container is running (launcher.json names the container)."""
    try:
        names = set(subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True,
                                   timeout=30).stdout.split())
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for launcher in (ROOT / "output").rglob("launcher.json"):
        try:
            if json.loads(launcher.read_text(encoding="utf-8")).get("container") in names:
                found.append(launcher.parent)
        except (OSError, ValueError):
            continue
    return sorted(found)


def summary(folder: Path) -> dict:
    moves = folder / "transitions.jsonl"
    rows = [json.loads(line) for line in moves.read_text(encoding="utf-8").splitlines() if line.strip()] \
        if moves.is_file() else []
    calls = sorted((p for p in (folder / "calls").glob("*.json") if p.stem.isdigit()), key=lambda p: int(p.stem))
    thinking = 0
    for path in calls:
        try:
            usage = (json.loads(path.read_text(encoding="utf-8")).get("response") or {}).get("usage") or {}
            thinking += ((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0) \
                if isinstance(usage, dict) else 0
        except (OSError, ValueError):
            continue
    last = max((p.stat().st_mtime for p in calls), default=0)
    holds = [json.loads(line) for line in (folder / OUTAGES).read_text(encoding="utf-8").splitlines() if line.strip()] \
        if (folder / OUTAGES).is_file() else []
    result = folder / "result.json"
    return {"run": folder.name, "control": read(folder)["state"],
            "finished": json.loads(result.read_text(encoding="utf-8")).get("reason") if result.is_file() else None,
            "levels": rows[-1]["after"]["levels_completed"] if rows else 0, "moves": len(rows), "calls": len(calls),
            "thinking": thinking, "last_call_seconds_ago": round(time.time() - last) if last else None,
            "held": len(holds), "held_minutes": round(sum(h.get("seconds", 0) for h in holds) / 60, 1)}


def resume_command(folder: Path, max_steps: int | None = None) -> tuple[list[str], Path]:
    """The ``agents.launch`` arguments that continue ``folder`` in a new folder next to it (``<name>-resumeN``):
    the same harness, agent, model and options, the board, files and move count, and the conversation as the run
    left it (harnesses/agentic/continuation.py ``resume_context``)."""
    import re

    from harnesses.registry import get_harness

    spec = json.loads((folder / "run_spec.json").read_text(encoding="utf-8"))
    harness = get_harness(spec["harness"])
    if harness.restart != "continue":
        raise ValueError(f"{harness.id} runs restart with agents.launch --resume, not here")
    if folder in running_runs():
        raise ValueError(f"{folder.name} is still running: stop it first")
    base = re.sub(r"-resume\d+$", "", folder.name)
    number = 1
    while (folder.parent / f"{base}-resume{number}").exists():
        number += 1
    output = folder.parent / f"{base}-resume{number}"
    options = dict(spec["options"])
    if max_steps:
        options["max_steps"] = max_steps
    for name in ("carry_moves", "restore_context"):  # agentic: continue the same game and conversation
        if name in options:
            options[name] = True
    argv = ["--harness", harness.id, "--agent", spec["agent"], "--model", spec["model"], "--effort", spec["effort"],
            "--game-id", spec["game_id"], "--backend-url", spec["backend_url"],
            "--max-wall-seconds", str(spec.get("max_wall_seconds") or 0),
            "--output-dir", str(output), "--continue-from", str(folder)]
    if spec.get("provider"):
        argv += ["--provider", spec["provider"]]
    for option in harness.options:
        value = options.get(option.name)
        if option.kind == "bool":
            argv += [option.flag] if value else []
        elif value is not None and value != option.default:
            argv += [option.flag, str(value)]
    return argv, output


def print_status(folder: Path) -> None:
    s = summary(folder)
    print(f"{s['run']}: {s['finished'] or s['control']}, levels {s['levels']}, moves {s['moves']}, "
          f"calls {s['calls']}, thinking {s['thinking']:,}, last call "
          f"{'-' if s['last_call_seconds_ago'] is None else str(s['last_call_seconds_ago']) + ' s ago'}, "
          f"held {s['held']} times ({s['held_minutes']} min)")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "stop", "pause", "unpause"):
        commands.add_parser(name).add_argument("runs", nargs="*", type=Path)
    steering = commands.add_parser("steer", help="show TEXT to the player at its next step")
    steering.add_argument("text")
    steering.add_argument("runs", nargs="*", type=Path)
    resuming = commands.add_parser("resume", help="continue a stopped (or failed) run in a new folder next to it")
    resuming.add_argument("run", type=Path)
    resuming.add_argument("--message", default="", help="shown to the player with its first instruction")
    resuming.add_argument("--max-steps", type=int, default=None, help="a new action budget (the moves so far count)")
    resuming.add_argument("--endpoint", default="", help="the self-hosted model server to use (VAST_LLM_BASE_URL)")
    resuming.add_argument("--dry-run", action="store_true", help="print the launch command and exit")
    for name, value in (("endpoint", "url"), ("max-outage", "minutes")):
        command = commands.add_parser(name)
        command.add_argument(value)
        command.add_argument("runs", nargs="*", type=Path)
    options = parser.parse_args(argv)
    if options.command == "resume":
        folder = options.run.resolve()
        try:
            launch_argv, output = resume_command(folder, options.max_steps)
        except (OSError, ValueError, KeyError) as exc:
            parser.error(str(exc))
        if options.dry_run:
            print(json.dumps(launch_argv))
            return
        if options.message:
            output.mkdir(parents=True)
            steer(output, options.message)
        env = {**os.environ, **({"VAST_LLM_BASE_URL": options.endpoint} if options.endpoint else {})}
        print(f"resuming {folder.name} -> {output.name}", flush=True)
        raise SystemExit(subprocess.run([sys.executable, "-m", "agents.launch", *launch_argv], cwd=ROOT,
                                        env=env).returncode)
    runs = [Path(a).resolve() for a in options.runs] or running_runs()
    if not runs:
        print("no runs (none given, and no run container is running)")
        return
    for folder in runs:
        if not folder.is_dir():
            print(f"{folder}: not a folder")
            continue
        if options.command in ("stop", "pause"):
            write(folder, state=options.command)
        elif options.command == "unpause":
            write(folder, state="run")
        elif options.command == "steer":
            steer(folder, options.text)
        elif options.command == "endpoint":
            write(folder, endpoint=options.url.rstrip("/"))
        elif options.command == "max-outage":
            write(folder, max_outage_minutes=float(options.minutes))
        print_status(folder)


if __name__ == "__main__":
    main()

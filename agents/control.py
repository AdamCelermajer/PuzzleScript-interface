"""Run control: pause, resume or stop a running run, move it to another model server, and see where it is.

Each run folder can hold ``control.json``, written by the command below and read by the run itself (the folder
is mounted into the run's container):

    {"state": "run" | "pause" | "stop", "endpoint": "https://.../v1" or "", "max_outage_minutes": 60}

- ``pause``: the call recorder (agents/recorder.py) holds the next model call until ``resume``; tools and moves are
  instant, so the run stops at a clean point. With no calls, a Modal server scales itself to zero after its
  scaledown window, so nothing is billed while paused; the held call wakes it on resume.
- ``stop``: the agent's turn ends after its current step and the run ends with reason ``stopped`` (result.json
  is written as for any other end).
- ``endpoint``: the self-hosted server the run's model calls go to from the next call on (e.g. a new spot GPU).
- ``max_outage_minutes``: how long a call waits for an unreachable self-hosted server before the run gives up.
Holding applies to self-hosted (``vast/``) models only.

Usage:
    uv run python -m agents.control status   [RUN_DIR ...]
    uv run python -m agents.control pause    [RUN_DIR ...]
    uv run python -m agents.control resume   [RUN_DIR ...]
    uv run python -m agents.control stop     [RUN_DIR ...]
    uv run python -m agents.control endpoint URL [RUN_DIR ...]
    uv run python -m agents.control max-outage MINUTES [RUN_DIR ...]
Without RUN_DIR: every run whose container is running now (found through each run folder's launcher.json).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("status", "pause", "resume", "stop", "endpoint", "max-outage"))
    parser.add_argument("args", nargs="*", help="URL or MINUTES first for endpoint and max-outage, then run folders")
    options = parser.parse_args(argv)
    args = list(options.args)
    value = None
    if options.command in ("endpoint", "max-outage"):
        if not args:
            parser.error(f"{options.command} needs a value")
        value = args.pop(0)
    runs = [Path(a).resolve() for a in args] or running_runs()
    if not runs:
        print("no runs (none given, and no run container is running)")
        return
    for folder in runs:
        if not folder.is_dir():
            print(f"{folder}: not a folder")
            continue
        if options.command == "pause":
            write(folder, state="pause")
        elif options.command == "resume":
            write(folder, state="run")
        elif options.command == "stop":
            write(folder, state="stop")
        elif options.command == "endpoint":
            write(folder, endpoint=value.rstrip("/"))
        elif options.command == "max-outage":
            write(folder, max_outage_minutes=float(value))
        s = summary(folder)
        print(f"{s['run']}: {s['finished'] or s['control']}, levels {s['levels']}, moves {s['moves']}, "
              f"calls {s['calls']}, thinking {s['thinking']:,}, last call "
              f"{'-' if s['last_call_seconds_ago'] is None else str(s['last_call_seconds_ago']) + ' s ago'}, "
              f"held {s['held']} times ({s['held_minutes']} min)")


if __name__ == "__main__":
    main()

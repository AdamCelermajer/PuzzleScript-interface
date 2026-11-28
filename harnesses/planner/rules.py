"""Runs the player's rules.py for the planner harness: the rule checker, the planner and predictions.

Each call starts ``rules_worker.py`` in a fresh ``python -I`` process with a time limit, so a broken,
slow or hanging rule file only produces an error line for the next prompt.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

WORKER = Path(__file__).resolve().with_name("rules_worker.py")
# The only variables the worker gets: what the interpreter itself needs on each system. No key, no URL.
KEEP_ENV = ("SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL")


def worker_env() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name in KEEP_ENV}


def run(code: str, task: str, seconds: float = 10, **job) -> dict:
    """Run one task of the worker on ``code``; always returns a dict with ``ok``."""
    payload = json.dumps({"code": code, "task": task, "seconds": seconds, **job})
    try:
        with tempfile.TemporaryDirectory(prefix="rules-") as folder:
            done = subprocess.run([sys.executable, "-I", str(WORKER)], input=payload.encode("utf-8"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=seconds + 10,
                                  env=worker_env(), cwd=folder)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"rules.py did not finish within {int(seconds + 10)} s"}
    try:
        return json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        tail = done.stderr.decode("utf-8", errors="replace").strip().splitlines()[-1:] or ["no output"]
        return {"ok": False, "error": f"rules.py crashed the checker: {tail[0][:300]}"}


def digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:12]


def check(code: str, moves: list[dict], seconds: float = 20) -> dict:
    return run(code, "check", seconds, moves=moves)


def plan(code: str, board: list[list[int]], actions: list[str], max_states: int, seconds: float) -> dict:
    return run(code, "plan", seconds, board=board, actions=actions, max_states=max_states)


def predict(code: str, board: list[list[int]], actions: list[str], seconds: float = 10) -> dict:
    return run(code, "predict", seconds, board=board, actions=actions)


def same(code: str, pairs: list[tuple[list, list]], seconds: float = 10) -> dict:
    return run(code, "same", seconds, pairs=[list(pair) for pair in pairs])

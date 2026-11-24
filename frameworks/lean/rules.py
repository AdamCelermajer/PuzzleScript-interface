"""The model's rule file, run by the harness: the rule checker, the planner and predictions.

Each call starts ``rules_worker.py`` in a fresh ``python -I`` process with a time limit, so a broken,
slow or hanging rule file only produces an error line for the next prompt.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

WORKER = Path(__file__).resolve().with_name("rules_worker.py")


def run(code: str, task: str, seconds: float = 10, **job) -> dict:
    """Run one task of the worker on ``code``; always returns a dict with ``ok``."""
    payload = json.dumps({"code": code, "task": task, "seconds": seconds, **job})
    try:
        done = subprocess.run([sys.executable, "-I", str(WORKER)], input=payload.encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=seconds + 10)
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

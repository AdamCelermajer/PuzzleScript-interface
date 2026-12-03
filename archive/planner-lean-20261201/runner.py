"""Runs the player's own files, in its folder, in a process of their own: ``python runner.py TASK`` with the job as
JSON on stdin; prints one JSON answer. The files are ordinary Python modules (rules.py, plan.py, search.py import
each other as usual); the server (server.py) gives every run a time limit.

- ``predict``: rules.step(board, action) -> {"board": the board after it, or None}
- ``check``: every recorded move through rules.step -> how many it predicts right, wrong, or has no rule for
- ``plan``: plan.plan(board), then its actions followed through rules.step -> the plan, where it ends or stops,
  and what was printed (search.py prints why it found nothing)
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import traceback
from pathlib import Path


def short(exc: BaseException) -> str:
    """The error and the last line of the player's own files it came from."""
    where = [frame for frame in traceback.extract_tb(exc.__traceback__) if Path(frame.filename).parent == Path.cwd()]
    place = f" ({Path(where[-1].filename).name} line {where[-1].lineno}: {where[-1].line})" if where else ""
    return f"{type(exc).__name__}: {exc}{place}"


def as_board(value):
    if value is None:
        return None
    return [[int(cell) for cell in row] for row in value]


def step(rules, board, action):
    return as_board(rules.step([list(row) for row in board], action))


def predict(job: dict) -> dict:
    import rules
    return {"board": step(rules, job["board"], job["action"])}


def check(job: dict) -> dict:
    import rules
    right, wrong, none, errors = [], [], [], []
    for move in job["moves"]:
        if move["level_up"] or move["action"] == "RESET":  # after a level end the board is the next level's
            continue
        try:
            after = step(rules, move["before"], move["action"])
        except Exception as exc:  # noqa: BLE001 - the player's code may raise anything
            errors.append({"i": move["i"], "action": move["action"], "error": short(exc)})
            continue
        if after is None:
            none.append(move["i"])
        elif after == move["after"]:
            right.append(move["i"])
        else:
            wrong.append({"i": move["i"], "predicted": after})
    return {"right": len(right), "wrong": wrong, "none": none, "errors": errors}


def plan(job: dict) -> dict:
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        import plan as own
        import rules
        actions = own.plan([list(row) for row in job["board"]])
    answer = {"printed": printed.getvalue()[-1500:], "plan": None}
    if actions is None:
        return answer
    if not isinstance(actions, (list, tuple)) or not all(isinstance(action, str) for action in actions):
        raise ValueError(f"plan(board) returned {type(actions).__name__}, not a list of action names")
    board, stop = [list(row) for row in job["board"]], None
    for number, action in enumerate(actions, 1):
        if action.upper() == "RESET":
            board = job["level_start"]
            continue
        after = step(rules, board, action.upper())
        if after is None:
            stop = f"step() has no rule for move {number} ({action})"
            break
        board = after
    return {**answer, "plan": [action.upper() for action in actions], "final": board, "stop": stop}


def main() -> None:
    sys.path[0] = str(Path.cwd())  # the player's folder, not this one: its files import each other
    task, job = sys.argv[1], json.loads(sys.stdin.read())
    try:
        answer = {"ok": True, **{"predict": predict, "check": check, "plan": plan}[task](job)}
    except Exception as exc:  # noqa: BLE001
        answer = {"ok": False, "error": short(exc)}
    sys.stdout.write("\n" + json.dumps(answer))


if __name__ == "__main__":
    main()

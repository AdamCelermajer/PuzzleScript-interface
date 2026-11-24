"""Runs the model's rule file, in a process of its own: ``python -I rules_worker.py < job.json``.

Standard library only, so it runs under ``python -I`` (no project imports, no current folder on the
path). The job is JSON on stdin: {"code": <rules.py>, "task": "check" | "plan" | "predict", ...}; the
answer is JSON on stdout. The caller (frameworks/lean/rules.py) kills the process after a time limit;
the tasks also watch their own time and return what they have.

The rule file defines ``step(board, action)`` (the next board, or None for "no rule for this") and
``won(board)``; optionally ``ACTIONS`` (the actions the planner may use) and ``view(board)`` (the board
as compared: predicted and observed boards are equal when their views are equal). Helpers are put in
its namespace: copy, find, count, inside.

The rule file may not reach files, processes or the network (``scan``): importing os, sys, subprocess,
socket, urllib, http, pathlib, shutil, importlib or ctypes, or calling open, __import__, eval, exec or
compile, gives an error line for the model. Other imports (math, itertools, re, random, ...) are fine.
The caller also starts this process with an empty environment in a temporary folder.
"""
from __future__ import annotations

import ast
import io
import json
import sys
import time
import traceback
from collections import deque


def copy(board):
    return [list(row) for row in board]


def find(board, *ids):
    wanted = set(ids)
    return [(r, c) for r, row in enumerate(board) for c, value in enumerate(row) if value in wanted]


def count(board, *ids):
    wanted = set(ids)
    return sum(1 for row in board for value in row if value in wanted)


def inside(board, r, c):
    return 0 <= r < len(board) and 0 <= c < len(board[0])


HELPERS = {"copy": copy, "find": find, "count": count, "inside": inside}
FORBIDDEN_MODULES = ("os", "sys", "subprocess", "socket", "urllib", "http", "pathlib", "shutil", "importlib", "ctypes")
FORBIDDEN_CALLS = ("open", "__import__", "eval", "exec", "compile")


def scan(code: str) -> tuple[list[str], list[str]]:
    """(every module the rule file imports, the reasons it may not run). A file that does not parse
    gives no reasons here: compiling it reports the syntax error."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return [], []
    imports: list[str] = []
    problems: list[str] = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            imports.append(name)
            if name.split(".")[0] in FORBIDDEN_MODULES:
                problems.append(f"import {name} (line {node.lineno})")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
            problems.append(f"{node.func.id}() (line {node.lineno})")
    return sorted(set(imports)), problems


SOURCE: list[str] = []  # the rule file's lines (it is compiled from a string, so tracebacks have no text)


def short_error(exc: BaseException) -> str:
    """The exception and the line of the rule file it came from."""
    frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == "rules.py"]
    if not frames:
        return f"{type(exc).__name__}: {exc}"
    number = frames[-1].lineno or 0
    text = SOURCE[number - 1].strip() if 0 < number <= len(SOURCE) else (frames[-1].line or "")
    return f"{type(exc).__name__}: {exc} (rules.py line {number}: {text})"


def key(board) -> tuple:
    return tuple(tuple(row) for row in board)


def as_board(value):
    """The rule file's return value as a board of ints, or None; ValueError if it is not a board."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not all(isinstance(row, (list, tuple)) for row in value):
        raise ValueError(f"step returned {type(value).__name__}, not a list of rows")
    return [[int(cell) for cell in row] for row in value]


class Rules:
    def __init__(self, code: str) -> None:
        problems = scan(code)[1]
        if problems:
            raise PermissionError("rules.py may not use files, processes or the network: " + "; ".join(problems))
        self.namespace: dict = dict(HELPERS)
        self.namespace["__name__"] = "rules"
        exec(compile(code, "rules.py", "exec"), self.namespace)
        self.step_fn = self.namespace.get("step")
        self.won_fn = self.namespace.get("won")
        self.view_fn = self.namespace.get("view")
        actions = self.namespace.get("ACTIONS")
        self.actions = [str(action) for action in actions] if isinstance(actions, (list, tuple)) else None
        if not callable(self.step_fn):
            raise ValueError("rules.py defines no step(board, action)")

    def step(self, board, action):
        return as_board(self.step_fn(copy(board), action))

    def won(self, board) -> bool:
        return bool(self.won_fn(copy(board)))

    def view(self, board):
        return key(as_board(self.view_fn(copy(board)))) if callable(self.view_fn) else key(board)

    def same(self, predicted, observed) -> bool:
        return len(predicted) == len(observed) and self.view(predicted) == self.view(observed)


def check(rules: Rules, job: dict) -> dict:
    """Replay every recorded move. A move is {i, action, before, after, level_up}.

    ``won()`` is tested on the board after every move that did not end a level, whatever ``step``
    returned, and on the predicted board of every move that did. Moves where ``step`` returned None
    are listed (RESET and actions outside ``ACTIONS`` are counted apart), so a None cannot hide a wrong rule.
    """
    fit, outside, mismatches, errors, none_moves = 0, 0, [], [], []
    won_false_at_win, won_true_no_win, won_errors = [], [], []
    checked = 0
    deadline = time.monotonic() + float(job.get("seconds", 10))
    moves = job["moves"]

    def summary() -> dict:
        return {"ok": True, "moves": len(moves), "checked": checked, "fit": fit,
                "unmodelled": outside + len(none_moves), "outside": outside,
                "none_moves": none_moves[:15], "none_count": len(none_moves),
                "mismatches": mismatches[:5], "mismatch_count": len(mismatches),
                "mismatch_moves": [item["i"] for item in mismatches][:30],
                "errors": errors[:3], "error_count": len(errors), "won_defined": callable(rules.won_fn),
                "won_false_at_win": won_false_at_win[:10], "won_true_no_win": won_true_no_win[:10],
                "won_true_no_win_count": len(won_true_no_win), "won_errors": won_errors[:2]}

    def test_won(move: dict, board) -> None:
        if not callable(rules.won_fn) or board is None:
            return
        try:
            if move["level_up"] and not rules.won(board):
                won_false_at_win.append(move["i"])
            elif not move["level_up"] and rules.won(board):
                won_true_no_win.append(move["i"])
        except Exception as exc:  # noqa: BLE001
            won_errors.append({"i": move["i"], "error": short_error(exc)})

    for done, move in enumerate(moves):
        if time.monotonic() > deadline:
            return {**summary(), "stopped_at": done}
        action = move["action"]
        if not move["level_up"]:  # the level went on: the board after the move must not be won
            test_won(move, move["after"])
        if action == "RESET" or (rules.actions is not None and action not in rules.actions):
            outside += 1
            continue
        try:
            predicted = rules.step(move["before"], action)
        except Exception as exc:  # noqa: BLE001 - the model's code may raise anything
            errors.append({"i": move["i"], "action": action, "error": short_error(exc)})
            continue
        if predicted is None:
            none_moves.append(move["i"])
            continue
        if move["level_up"]:  # the board after it is the next level: only won() is tested
            test_won(move, predicted)
            continue
        checked += 1
        try:
            same = rules.same(predicted, move["after"])
        except Exception as exc:  # noqa: BLE001 - view() is the model's code too
            errors.append({"i": move["i"], "action": action, "error": short_error(exc)})
            continue
        if same:
            fit += 1
        else:
            mismatches.append({"i": move["i"], "action": action, "predicted": predicted})
    return summary()


def plan(rules: Rules, job: dict) -> dict:
    """Breadth-first search from the board to one ``won`` accepts, with the rule file's ``step``.

    Every sequence of actions is tried, shortest first, until ``max_states`` different boards or
    ``seconds``; there is no depth limit. Reports how often ``step`` returned None per action (the
    search cannot pass a None) and, when a limit stops it, the plan length it searched completely.
    """
    if not callable(rules.won_fn):
        return {"ok": True, "found": False, "no_goal": True}
    actions = rules.actions if rules.actions is not None else list(job["actions"])
    start = [list(row) for row in job["board"]]
    max_states, deadline = int(job.get("max_states", 100_000)), time.monotonic() + float(job.get("seconds", 10))
    try:
        if rules.won(start):
            return {"ok": True, "found": True, "plan": [], "boards": [], "explored": 1, "note": "won() is already True"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "won() failed: " + short_error(exc)}
    parents: dict = {key(start): None}
    depth: dict = {key(start): 0}
    queue = deque([start])
    changed = {action: 0 for action in actions}   # how often each action changed a board in the search
    nones = {action: 0 for action in actions}     # how often step returned None, per action
    errors: list[str] = []
    limit, complete = "", 0
    while queue:
        board = queue[0]
        complete = depth[key(board)]  # every plan of this many moves or fewer has been tried
        if len(parents) >= max_states:
            limit = f"stopped at {max_states:,} boards"
            break
        if time.monotonic() > deadline:
            limit = f"stopped after {job.get('seconds', 10)} s"
            break
        queue.popleft()
        here = depth[key(board)]
        for action in actions:
            try:
                after = rules.step(board, action)
            except Exception as exc:  # noqa: BLE001
                if len(errors) < 2:
                    errors.append(f"{action}: {short_error(exc)}")
                continue
            if after is None:
                nones[action] += 1
                continue
            if after == board:
                continue
            changed[action] += 1
            state = key(after)
            if state in parents:
                continue
            parents[state] = (key(board), action)
            depth[state] = here + 1
            try:
                done = rules.won(after)
            except Exception as exc:  # noqa: BLE001
                if len(errors) < 2:
                    errors.append(f"won(): {short_error(exc)}")
                done = False
            if done:
                moves, boards, cursor = [], [], state
                while parents[cursor] is not None:
                    previous, move = parents[cursor]
                    moves.append(move)
                    boards.append([list(row) for row in cursor])
                    cursor = previous
                return {"ok": True, "found": True, "plan": moves[::-1], "boards": boards[::-1],
                        "explored": len(parents), "errors": errors}
            queue.append(after)
    return {"ok": True, "found": False, "explored": len(parents), "exhausted": not limit, "limit": limit,
            "complete_depth": complete, "deepest": max(depth.values()),
            "never_changed": [action for action in actions if not changed[action]],
            "nones": {action: count for action, count in nones.items() if count},
            "unmodelled": [action for action in actions if nones[action] and not changed[action]],
            "errors": errors}


def predict(rules: Rules, job: dict) -> dict:
    """The boards the rule file predicts along a sequence of actions (stops at the first None)."""
    board, boards = [list(row) for row in job["board"]], []
    for action in job["actions"]:
        try:
            after = None if action == "RESET" else rules.step(board, action)
        except Exception as exc:  # noqa: BLE001
            return {"ok": True, "boards": boards, "error": short_error(exc)}
        if after is None:
            break
        boards.append(after)
        board = after
    return {"ok": True, "boards": boards}


def same(rules: Rules, job: dict) -> dict:
    """Whether each (predicted, observed) pair is equal as the rule file's view sees them."""
    try:
        return {"ok": True, "same": [rules.same(p, o) for p, o in job["pairs"]]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": short_error(exc)}


TASKS = {"check": check, "plan": plan, "predict": predict, "same": same}


def main() -> None:
    job = json.loads(sys.stdin.read())
    SOURCE[:] = str(job.get("code", "")).splitlines()
    out, sys.stdout = sys.stdout, io.StringIO()  # whatever the rule file prints is dropped
    try:
        rules = Rules(job["code"])
    except Exception as exc:  # noqa: BLE001
        answer = {"ok": False, "error": "rules.py did not load: " + short_error(exc)}
    else:
        try:
            answer = TASKS[job["task"]](rules, job)
        except Exception as exc:  # noqa: BLE001
            answer = {"ok": False, "error": short_error(exc)}
    sys.stdout = out
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    main()

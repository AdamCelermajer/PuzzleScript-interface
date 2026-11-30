"""The agent's own plan.py: plan(board) replaces the built-in search, with search(board, goal, heuristic) as a
helper; what it returns is replayed with rules.py, and its errors, prints and time limit are reported."""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.planner import rules
from harnesses.planner.server import plan_text
from harnesses.planner.tests.test_oc_planner import make
from harnesses.planner.tests.recorded import ROWS

DATA = Path(__file__).with_name("data")
CODE = (DATA / "modality_rules.py").read_text(encoding="utf-8")
STARTS = json.loads((DATA / "modality-level-starts.json").read_text(encoding="utf-8"))["start_boards"]
ACTIONS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]

SUB_GOAL = '''
def plan(board):
    here = find(board, 5, 6, 7)[0]
    print("player at", here)
    return search(board, lambda b: find(b, 5, 6, 7) and find(b, 5, 6, 7)[0] != here and find(b, 5, 6, 7)[0][0] == here[0] + 1)
'''
TO_WON = '''
def plan(board):
    return search(board, won, heuristic=lambda b: 0)
'''


def test_a_sub_goal_plan_is_replayed_and_need_not_win():
    result = rules.plan(CODE, STARTS["4"], ACTIONS, 100_000, 10, plan_code=SUB_GOAL)
    assert result["ok"] and result["custom"] and result["found"], result
    assert result["plan"] and result["stop"] is None and result["won"] is False
    assert "player at" in result["printed"] and result["searches"][-1]["found"]
    text = plan_text(result)
    assert text.startswith("Your plan(board) in plan.py returned") and "won() is False" in text and "player at" in text


def test_search_with_a_heuristic_reaches_the_goal():
    result = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 10, plan_code=TO_WON)
    assert result["ok"] and result["won"] is True and len(result["plan"]) == 6, result
    assert "won() is True" in plan_text(result)


def test_errors_bad_values_and_the_time_limit_are_reported():
    broken = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 5, plan_code="def plan(board):\n    return 1 / 0\n")
    assert not broken["ok"] and "plan.py line 2" in plan_text(broken)
    wrong = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 5, plan_code="def plan(board):\n    return 3\n")
    assert not wrong["ok"] and "not a list of action names" in plan_text(wrong)
    unknown = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 5, plan_code="def plan(board):\n    return ['JUMP']\n")
    assert unknown["ok"] and "not one of the actions" in plan_text(unknown)
    none = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 5, plan_code="def plan(board):\n    return None\n")
    assert "returned None" in plan_text(none)
    missing = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 5, plan_code="x = 1\n")
    assert "defines no plan(board)" in plan_text(missing)
    refused = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 5, plan_code="import os\ndef plan(board):\n    return []\n")
    assert not refused["ok"] and "import os" in refused["error"]
    slow = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 1, plan_code="def plan(board):\n    while True:\n        pass\n")
    assert not slow["ok"] and slow["error"].startswith("plan(board) in plan.py did not finish")


def test_the_plan_command_runs_plan_py_when_it_is_there(tmp_path):
    server = make(tmp_path)
    for row in ROWS[:5]:
        server.handle("do", row["action"])
    (server.workspace / "rules.py").write_text(CODE, encoding="utf-8")
    ok, built_in = server.handle("plan", "")
    assert ok and built_in.startswith("Plan found")
    (server.workspace / "plan.py").write_text(TO_WON, encoding="utf-8")
    ok, own = server.handle("plan", "")
    assert ok and own.startswith("Your plan(board) in plan.py returned"), own
    log = [json.loads(line) for line in (server.output / "planner_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [entry["custom"] for entry in log] == [False, True]
    assert len(server.actions) == 5

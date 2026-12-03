"""The rules.py engine: a correct hand-written Modality rules.py is planned to the shortest solutions,
and a rule file gets no key, no files, no processes and no network."""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.planner_loop import rules
from harnesses.planner_loop.tests.recorded import step_once

DATA = Path(__file__).with_name("data")
CODE = (DATA / "modality_rules.py").read_text(encoding="utf-8")
STARTS = json.loads((DATA / "modality-level-starts.json").read_text(encoding="utf-8"))["start_boards"]
ACTIONS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]


def test_planner_finds_the_shortest_plans_within_the_default_limits():
    for level, shortest in (("1", 6), ("2", 33), ("3", 66), ("4", 158)):
        result = rules.plan(CODE, STARTS[level], ACTIONS, 100_000, 10)
        assert result["ok"] and result["found"], (level, result)
        assert len(result["plan"]) == shortest, (level, len(result["plan"]))


def test_plan_is_a_star_with_the_rule_files_h():
    # a corridor: ACTION4 moves the 1 right, ACTION3 left; the goal is the right end. h = the distance left.
    code = """
def step(board, action):
    row = board[0]
    i = row.index(1)
    if action == 'ACTION4' and i + 1 < len(row):
        row[i], row[i + 1] = 0, 1
    elif action == 'ACTION3' and i > 0:
        row[i], row[i - 1] = 0, 1
    return board

def won(board):
    return board[0][-1] == 1
"""
    distance = """
def h(board):
    return len(board[0]) - 1 - board[0].index(1)
"""
    raises = """
def h(board):
    return 1 / 0
"""
    start, actions = [[1] + [0] * 29], ["ACTION3", "ACTION4"]
    plain = rules.plan(code, start, actions, 100_000, 10)
    guided = rules.plan(code + distance, start, actions, 100_000, 10)
    assert plain["plan"] == guided["plan"] == ["ACTION4"] * 29
    assert guided["heuristic"] and not plain["heuristic"]
    assert guided["explored"] <= plain["explored"]
    broken = rules.plan(code + raises, start, actions, 100_000, 10)
    assert broken["found"] and broken["plan"] == ["ACTION4"] * 29 and any("h()" in e for e in broken["errors"])


def test_rule_file_gets_no_key_and_no_files_processes_or_network(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-test-key")
    env = rules.worker_env()
    assert "OPENROUTER_API_KEY" not in env and "secret-test-key" not in env.values()
    reads_env = "import os\nKEY = os.environ.get('OPENROUTER_API_KEY')\ndef step(board, action):\n    return None\n"
    refused = step_once(reads_env, [[0]])
    assert not refused["ok"] and "import os (line 1)" in refused["error"]
    for code, word in (("import socket", "import socket"), ("from urllib import request", "import urllib"),
                       ("x = open('f')", "open()"), ("m = __import__('os')", "__import__()")):
        result = step_once(code + "\ndef step(board, action):\n    return None\n", [[0]])
        assert not result["ok"] and word in result["error"], code
    allowed = "import itertools, math, re\ndef step(board, action):\n    return None\n"
    assert step_once(allowed, [[0]])["ok"]

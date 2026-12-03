"""The rules.py engine: a correct hand-written Modality rules.py is planned to the shortest solutions,
and a rule file gets no key, no files, no processes and no network."""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.planner import rules

DATA = Path(__file__).with_name("data")
CODE = (DATA / "modality_rules.py").read_text(encoding="utf-8")
STARTS = json.loads((DATA / "modality-level-starts.json").read_text(encoding="utf-8"))["start_boards"]
ACTIONS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]


def test_planner_finds_the_shortest_plans_within_the_default_limits():
    for level, shortest in (("1", 6), ("2", 33), ("3", 66), ("4", 158)):
        result = rules.plan(CODE, STARTS[level], ACTIONS, 100_000, 10)
        assert result["ok"] and result["found"], (level, result)
        assert len(result["plan"]) == shortest, (level, len(result["plan"]))


def test_rule_file_gets_no_key_and_no_files_processes_or_network(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-test-key")
    env = rules.worker_env()
    assert "OPENROUTER_API_KEY" not in env and "secret-test-key" not in env.values()
    reads_env = "import os\nKEY = os.environ.get('OPENROUTER_API_KEY')\ndef step(board, action):\n    return None\n"
    refused = rules.run(reads_env, "predict", 5, board=[[0]], actions=[])
    assert not refused["ok"] and "import os (line 1)" in refused["error"]
    for code, word in (("import socket", "import socket"), ("from urllib import request", "import urllib"),
                       ("x = open('f')", "open()"), ("m = __import__('os')", "__import__()")):
        result = rules.run(code + "\ndef step(board, action):\n    return None\n", "predict", 5, board=[[0]], actions=[])
        assert not result["ok"] and word in result["error"], code
    allowed = "import itertools, math, re\ndef step(board, action):\n    return None\n"
    assert rules.run(allowed, "predict", 5, board=[[0]], actions=["ACTION1"])["ok"]

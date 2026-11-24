"""Item 13 (diagnostic, test data only): a correct hand-written rules.py for Modality in the model's format.

Can the format express a real game, and does the planner reach the shortest plans (6 moves for level
1, 158 for level 4; frameworks/levels.py) within its default limits of 100,000 boards and 10 s?
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from frameworks.lean import rules
from frameworks.lean.tests.test_recorded import load, replay

DATA = Path(__file__).with_name("data")
CODE = (DATA / "modality_rules.py").read_text(encoding="utf-8")
STARTS = json.loads((DATA / "modality-level-starts.json").read_text(encoding="utf-8"))["start_boards"]
ACTIONS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]


def test_correct_rules_fit_every_recorded_move(tmp_path):
    player = replay("modality-0001-first60.jsonl", tmp_path)
    result = rules.check(CODE, [move.as_job() for move in player.moves])
    assert result["ok"], result
    assert result["mismatch_count"] == 0 and result["error_count"] == 0 and result["none_count"] == 0
    assert result["won_false_at_win"] == [] and result["won_true_no_win_count"] == 0
    print(f"\nchecked {result['checked']} of {result['moves']} moves ({result['outside']} RESET or undo), no contradiction")


def test_planner_finds_the_shortest_plans_within_the_default_limits():
    lengths = {}
    for level, shortest in (("1", 6), ("2", 33), ("3", 66), ("4", 158)):
        started = time.monotonic()
        result = rules.plan(CODE, STARTS[level], ACTIONS, 100_000, 10)
        seconds = time.monotonic() - started
        assert result["ok"] and result["found"], (level, result)
        lengths[level] = (len(result["plan"]), result["explored"], round(seconds, 2))
        assert len(result["plan"]) == shortest, (level, len(result["plan"]))
    print("\nlevel: (plan length, boards searched, seconds)", lengths)


def test_the_rule_file_needs_a_number_table():
    lines = [line for line in CODE.splitlines() if line.strip() and not line.strip().startswith("#")]
    assert "CELL = {" in CODE  # a table of "thing on floor" numbers
    print(f"\nrules.py: {len(CODE.splitlines())} lines ({len(lines)} without comments and blank lines), {len(CODE):,} characters")

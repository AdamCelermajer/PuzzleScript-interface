"""Offline tests of the hybrid world model, goal language and planner (no model call, no game service).

Recorded runs are read from the main checkout (read-only); the tests that need them are skipped when
it is not there. Set HYBRID_RECORDED to another folder holding run-0001.. if needed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from frameworks.hybrid import goals, planner, qwen
from frameworks.hybrid.model import AGENT, BLOCKED, Model, Move, Shape

DATA = Path(__file__).resolve().parents[2] / "lean" / "tests" / "data"
RECORDED = Path(os.environ.get("HYBRID_RECORDED", r"C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/"
                               r"output/workbench/20261105T080749-vast-4x5090-800-xhigh-merged"))
needs_runs = pytest.mark.skipif(not (RECORDED / "run-0001" / "transitions.jsonl").is_file(),
                                reason="the recorded 5 Nov runs are not on this machine")


def load(path: Path) -> list[Move]:
    return [Move.from_record(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def modality_first60() -> list[Move]:
    return load(DATA / "modality-0001-first60.jsonl")


def test_layers_and_directions_from_the_first_60_modality_moves():
    model = Model.fit(modality_first60())
    legend = model.legend()
    assert legend["agent"] == [5, 6, 7]
    assert legend["directions"] == {"ACTION1": [-1, 0], "ACTION2": [1, 0], "ACTION3": [0, -1], "ACTION4": [0, 1]}
    assert {1, 2, 4} <= set(legend["floors"])
    assert legend["pictures"]["A on 1"] == 7 and legend["pictures"]["A on 2"] == 5 and legend["pictures"]["A on 4"] == 6
    assert not model.repeat


def test_a_step_back_is_not_taken_for_an_undo():
    """Up then down: down restored the board before the last change, as an undo would; it is a move action
    (untested), and a down move after a left move tells them apart."""
    board = [[2, 2, 2], [2, 5, 2], [2, 2, 2]]
    up = [[2, 5, 2], [2, 2, 2], [2, 2, 2]]
    left = [[2, 2, 2], [5, 2, 2], [2, 2, 2]]
    down_left = [[2, 2, 2], [2, 2, 2], [5, 2, 2]]
    moves = [Move(1, "ACTION1", board, up, 0, False), Move(2, "ACTION2", up, board, 0, False)]
    model = Model.fit(moves)
    assert model.directions["ACTION2"] == (1, 0) and "ACTION2" in model.ambiguous
    moves += [Move(3, "ACTION3", board, left, 0, False), Move(4, "ACTION2", left, down_left, 0, False)]
    model = Model.fit(moves)
    assert model.directions["ACTION2"] == (1, 0) and "ACTION2" not in model.ambiguous
    undo = moves[:3] + [Move(4, "ACTION7", left, board, 0, False), Move(5, "ACTION1", board, up, 0, False),
                        Move(6, "ACTION7", up, board, 0, False)]
    model = Model.fit(undo)
    assert "ACTION7" not in model.directions and model.undo_actions == {"ACTION7"}


def test_the_floor_under_the_agent_is_remembered():
    """The agent steps onto a target (0) and off it: the target comes back, from memory."""
    moves = modality_first60()
    model = Model.fit(moves)
    leaving = [m for m in moves if not m.level_up and m.action in model.directions
               and any(m.before[r][c] in (5, 6, 7) and m.after[r][c] == 0 for r in range(len(m.before))
                       for c in range(len(m.before[0])))]
    assert leaving, "the recording has the agent leave a target"
    for move in leaving:
        state, shape = model.states[move.i], model.shapes[move.i]
        predicted, _ = model.step(state, shape, move.action)
        assert not model.mismatch(predicted, shape, move.after)


def test_unseen_near_values_are_guesses_and_unwalked_tiles_block():
    model = Model.fit(modality_first60())
    board = [[1, 1, 1], [1, 7, 99], [1, 1, 1]]          # 99: a tile never seen
    shape = Shape(3, 3)
    state = model.initial(board)
    after, how = model.step(state, shape, "ACTION4")
    assert after == state and how == "guess"


@needs_runs
def test_rules_from_one_recorded_modality_run_plan_the_known_solutions():
    """Strict plans (steps a rule covers) from each level's first board, with the right goal: 6/33/66/158
    moves, the board counts of the hand-written correct rules (frameworks/lean/tests/data/modality_rules.py)."""
    starts = json.loads((DATA / "modality-level-starts.json").read_text(encoding="utf-8"))["start_boards"]
    goal = goals.parse({"type": "all_on", "things": [3, 8, 10], "places": [0, 9]})
    for run in ("run-0001", "run-0002"):
        model = Model.fit(load(RECORDED / run / "transitions.jsonl"))
        checker = goals.Checker(model)
        lengths = []
        for level in ("1", "2", "3", "4"):
            board = starts[level]
            plan = planner.search(model, model.initial(board), Shape(len(board), len(board[0])),
                                  sorted(model.directions), lambda s: checker.holds(goal, s), strict=True)
            lengths.append(len(plan.actions) if plan.found else None)
        assert lengths == [6, 33, 66, 158], (run, lengths)


@needs_runs
def test_icecrates_slides_animation_and_the_water_hole():
    model = Model.fit(load(RECORDED / "run-0004" / "transitions.jsonl"))
    legend = model.legend()
    assert legend["repeat"] is True
    assert any(set(group) >= {22, 23, 24, 25, 26} for group in legend["animated"])
    rules = model.rules()
    assert any(r["then"]["moves"] == [[0, 1], [1, None]] and r["then"]["floors"] for r in rules)  # pushed into water
    explained = sum(1 for s in model.statuses if s.get("kind") == "move")
    assert explained >= 400 and len(model.unexplained()) <= 2


def test_goal_language_and_refutation():
    model = Model.fit(modality_first60())
    checker = goals.Checker(model)
    on_grey = goals.parse({"type": "some_on", "things": [5, 6, 7], "places": [4]})
    assert checker.refuted(on_grey)                      # the agent stood on grey and the level went on
    assert goals.parse({"type": "all_on", "things": [], "places": [0]}) is None
    assert goals.parse({"type": "bogus", "things": [3], "places": [0]}) is None
    crate = goals.parse({"type": "all_on", "things": [3, 8, 10], "places": [0, 9]})
    assert not checker.refuted(crate)


def test_reading_qwen_answers():
    found, problem = qwen.parse_goals('Sure.\n```json\n{"goals": [{"type": "all_on", "things": [3], "places": [0]}]}\n```')
    assert problem == "" and found[0].text() == "every 3 on 0"
    assert qwen.parse_goals("no json here")[0] == []
    model = Model.fit(modality_first60())
    hyps, problem = qwen.parse_hypotheses(model, '{"hypotheses": [{"type": "same_tile", "tiles": [22, 23]}, '
                                                 '{"type": "rule", "action": "ACTION1", "when": {"1": {"thing": null, "floor": 2}}, '
                                                 '"then": {"moves": [], "floors": {}}}]}')
    assert problem == "" and hyps[0] == {"type": "same_tile", "tiles": [22, 23]}
    assert hyps[1]["rule"]["when"] == {"m1": "-", "g1": 2, "act": "ACTION1"} and hyps[1]["rule"]["effect"] == BLOCKED


def test_goal_prompt_is_built_from_the_model_only():
    moves = modality_first60()
    model = Model.fit(moves)
    text = qwen.goal_prompt(model, moves[-1].after, 1, 4, 60, [], [], [])
    assert "You (the player" in text and '"goals"' in text
    assert AGENT not in text.split("What the program found out")[0]

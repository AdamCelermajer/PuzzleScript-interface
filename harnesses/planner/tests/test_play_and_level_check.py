"""Auto-check mode additions: play (a list of actions in one call, stopped by rules.py or a level end), the check of
this level's moves apart from the earlier levels', new tile numbers named under the grid, and the prompt after a
reply without a tool call."""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.agentic import agentic
from harnesses.planner import prompt as planner_prompt
from harnesses.planner import run as planner_run
from harnesses.planner.tests.recorded import ROWS, frame
from harnesses.planner.tests.test_oc_planner import make

RULES = (Path(__file__).with_name("data") / "modality_rules.py").read_text(encoding="utf-8")
WRONG = "def step(board, action):\n    return copy(board)\ndef won(board):\n    return False\n"


def auto(tmp_path):
    server = make(tmp_path)
    server.per_level_check = server.play_tool = True
    return server


def actions(start, end):
    return " ".join(row["action"] for row in ROWS[start:end])


def test_play_follows_the_rules_and_stops_before_a_move_they_have_no_rule_for(tmp_path):
    server = auto(tmp_path)
    (server.workspace / "rules.py").write_text(RULES, encoding="utf-8")
    ok, text = server.handle("play", actions(0, 6))
    assert ok and text.startswith("Played 6 of 6 actions") and "Stopped" not in text and "grid:" in text, text
    ok, text = server.handle("play", actions(6, 9))  # ACTION7 is not among the rule file's ACTIONS
    assert ok and text.startswith("Played 0 of 3 actions") and "no rule for move 7 (ACTION7)" in text, text
    assert len(server.actions) == 6 and server.calls["play"] == 2
    logged = [json.loads(line) for line in (server.output / "planner_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(entry["asked"], entry["played"]) for entry in logged] == [(6, 6), (3, 0)]


def test_play_stops_at_the_first_board_the_rules_predict_wrong(tmp_path):
    server = auto(tmp_path)
    (server.workspace / "rules.py").write_text(WRONG, encoding="utf-8")
    ok, text = server.handle("play", actions(0, 6))
    assert ok and text.startswith("Played 1 of 6 actions") and "not what rules.py predicts" in text, text
    assert len(server.actions) == 1


def test_play_without_rules_stops_when_a_level_ends(tmp_path):
    server = auto(tmp_path)
    ok, text = server.handle("play", actions(0, 59))
    assert ok and text.startswith("Played 56 of 59 actions") and "Stopped: the level ended." in text, text
    assert "LEVEL COMPLETED (1/" in text and len(server.actions) == 56


def test_play_is_only_there_in_auto_check_mode(tmp_path):
    server = make(tmp_path)
    ok, text = server.handle("play", "ACTION1")
    assert not ok and not server.actions


def test_the_check_shows_this_level_apart_from_the_earlier_ones(tmp_path):
    server = auto(tmp_path)
    (server.workspace / "rules.py").write_text(WRONG, encoding="utf-8")
    ok, text = server.handle("check", "")
    assert ok and not text.startswith("This level")  # no level ended yet: the plain check
    for row in ROWS[:57]:
        server.handle("do", row["action"])
    ok, text = server.handle("check", "")
    assert ok and text.startswith("This level (moves 57-57):"), text
    assert "Earlier levels (moves 1-56):" in text and "won() False at 1 of 1 level ends" in text, text
    plain = make(tmp_path / "plain")
    for row in ROWS[:57]:
        plain.handle("do", row["action"])
    (plain.workspace / "rules.py").write_text(WRONG, encoding="utf-8")
    assert not plain.handle("check", "")[1].startswith("This level")  # unchanged without auto-check mode


def test_a_tile_number_new_to_the_run_is_named_under_the_grid():
    shim = planner_prompt.module(auto_check=True)
    side = dict(ROWS[0]["before"])
    first = shim.first_message(10, 1, frame(side))
    assert "new tile" not in first
    assert "new tile" not in shim.observation(frame(side), 1, 10, "ACTION1")
    changed = dict(side, grid=[row[:] for row in side["grid"]])
    changed["grid"][0][0] = 99
    text = shim.observation(frame(changed), 2, 10, "ACTION1")
    assert text.endswith("new tile number, never seen before: 99 at (0,0)"), text
    assert "new tile" not in shim.observation(frame(changed), 3, 10, "ACTION1")
    assert "new tile" not in planner_prompt.module(auto_check=False).observation(frame(changed), 1, 10)


def test_a_reply_without_a_tool_call_gets_the_no_action_prompt(tmp_path, monkeypatch):
    seen = {}

    def fake_play(env, output, **kwargs):
        seen["prompt"] = agentic.CONTINUE_PROMPT
        return {"levels_completed": 0, "action_count": 0, "reason": "agent_stopped"}

    monkeypatch.setattr(agentic, "play", fake_play)
    planner_run.play(None, tmp_path, agent="lean-loop")
    assert seen["prompt"] == planner_run.NO_ACTION_PROMPT and "plan" in seen["prompt"]
    assert agentic.CONTINUE_PROMPT != planner_run.NO_ACTION_PROMPT  # put back after the run
    planner_run.play(None, tmp_path, agent="opencode")
    assert seen["prompt"] == agentic.CONTINUE_PROMPT


def test_auto_check_mode_lets_more_turns_go_without_a_game_action(tmp_path, monkeypatch):
    seen = {}
    original = agentic.IDLE_TURNS

    def fake_play(env, output, **kwargs):
        seen["idle"] = agentic.IDLE_TURNS
        return {"levels_completed": 0, "action_count": 0, "reason": "agent_stopped"}

    monkeypatch.setattr(agentic, "play", fake_play)
    planner_run.play(None, tmp_path, agent="lean-loop")
    assert seen["idle"] == planner_run.IDLE_TURNS > original and agentic.IDLE_TURNS == original
    planner_run.play(None, tmp_path, agent="opencode")
    assert seen["idle"] == original


def test_play_reads_action_names_in_any_case_and_compares_boards_through_view(tmp_path):
    server = auto(tmp_path)
    (server.workspace / "rules.py").write_text(RULES, encoding="utf-8")
    ok, text = server.handle("play", actions(0, 3).lower())
    assert ok and text.startswith("Played 3 of 3 actions") and "Stopped" not in text, text
    # a wrong step whose view hides the difference is not stopped
    (server.workspace / "rules.py").write_text(WRONG + "def view(board):\n    return [[0]]\n", encoding="utf-8")
    ok, text = server.handle("play", actions(3, 6))
    assert ok and text.startswith("Played 3 of 3 actions") and "Stopped" not in text, text


def test_play_plays_reset_and_predicts_on_from_the_board_it_gives(tmp_path):
    server = auto(tmp_path)
    (server.workspace / "rules.py").write_text(RULES, encoding="utf-8")
    server.handle("play", actions(0, 6))
    server.handle("do", ROWS[6]["action"])  # ACTION7 has no rule
    assert ROWS[16]["action"] == "RESET"
    ok, text = server.handle("play", actions(7, 20))
    assert ok and text.startswith("Played 13 of 13 actions") and "Stopped" not in text, text
    assert len(server.actions) == 20
    plain = auto(tmp_path / "plain")  # without rules.py RESET is played the same way
    for row in ROWS[:16]:
        plain.handle("do", row["action"])
    ok, text = plain.handle("play", actions(16, 18))
    assert ok and text.startswith("Played 2 of 2 actions"), text


def test_play_stops_when_the_action_budget_runs_out_mid_list(tmp_path):
    from harnesses.planner.server import PlannerServer
    from harnesses.planner.tests.recorded import RecordedEnv
    (tmp_path / "work").mkdir()
    server = PlannerServer(RecordedEnv(), tmp_path / "work", tmp_path / "out", 3)
    server.per_level_check = server.play_tool = True
    ok, text = server.handle("play", actions(0, 6))
    assert ok and text.startswith("Played 3 of 6 actions") and "Stopped: the game is over." in text, text
    assert len(server.actions) == 3
    ok, text = server.handle("play", actions(3, 4))
    assert not ok and "over" in text


def test_play_names_the_new_tiles_of_every_move_it_played(tmp_path):
    with planner_run.substituted(baseline_prompt=planner_prompt.module(auto_check=True)):
        server = auto(tmp_path)
        server._status()  # the first board: its numbers are not new
        server.handle("do", ROWS[0]["action"])
        server.handle("do", ROWS[1]["action"])
        ok, text = server.handle("play", actions(2, 10))  # 6 is new after move 6, 7 after move 9 (of the run)
    assert ok and text.startswith("Played 8 of 8 actions"), text
    assert "after move 6 (ACTION3): new tile number, never seen before: 6 at" in text, text
    assert "after move 9 (ACTION3): new tile number, never seen before: 7 at" in text, text
    with planner_run.substituted(baseline_prompt=planner_prompt.module(auto_check=True)):
        server = auto(tmp_path / "last")
        server._status()
        ok, text = server.handle("play", actions(0, 6))  # the new tile is in the observation shown: once
    assert text.count("never seen before: 6") == 1 and "after move" not in text, text


def test_a_continued_run_counts_the_parents_tile_numbers_as_seen(tmp_path, monkeypatch):
    from harnesses.planner.tests.recorded import RecordedEnv
    parent = auto(tmp_path / "parent")
    for row in ROWS[:9]:
        parent.handle("do", row["action"])
    shown = {}

    def fake_play(env, output, **kwargs):
        workspace = tmp_path / "child-work"
        workspace.mkdir()
        server = agentic.GameServer(env, workspace, output, 800, 0, 0, False, kwargs["parent"])
        shown["text"] = agentic.baseline_prompt.observation(frame(ROWS[5]["after"]), 9, 800)
        shown["moves"] = len(server.moves)
        return {"levels_completed": 0, "action_count": 9, "reason": "agent_stopped"}

    monkeypatch.setattr(agentic, "play", fake_play)
    planner_run.play(RecordedEnv(), tmp_path / "child", agent="lean-loop", parent=parent.output)
    assert shown["moves"] == 9 and "new tile" not in shown["text"], shown
    fresh = planner_prompt.module(auto_check=True)  # without the parent's boards 6 would be new here
    fresh.observation(frame(ROWS[8]["after"]), 9, 800)
    assert "new tile" in fresh.observation(frame(ROWS[5]["after"]), 9, 800)


def test_level_moves_and_call_counts_after_a_continuation_that_crossed_a_level(tmp_path):
    from harnesses.planner.server import PlannerServer
    from harnesses.planner.tests.recorded import RecordedEnv
    parent = auto(tmp_path / "parent")
    for row in ROWS[:57]:
        parent.handle("do", row["action"])
    (parent.workspace / "rules.py").write_text(WRONG, encoding="utf-8")
    parent.handle("check", "")
    parent.handle("plan", "")
    (tmp_path / "work").mkdir()
    child = PlannerServer(RecordedEnv(), tmp_path / "work", tmp_path / "child", 800, continue_from=parent.output)
    current, earlier = child.level_moves()
    assert [move["i"] for move in current] == [57] and [move["i"] for move in earlier] == list(range(1, 57))
    child.handle("do", ROWS[57]["action"])
    assert [move["i"] for move in child.level_moves()[0]] == [57, 58]
    assert child.calls == {"check": 1, "plan": 1}


def test_a_refused_continuation_leaves_nothing_behind(tmp_path):
    import pytest
    from harnesses.planner.server import PlannerServer
    from harnesses.planner.tests.recorded import RecordedEnv
    parent = auto(tmp_path / "parent")
    for row in ROWS[:3]:
        parent.handle("do", row["action"])
    (tmp_path / "work").mkdir()
    with pytest.raises(ValueError, match="no new moves"):
        PlannerServer(RecordedEnv(), tmp_path / "work", tmp_path / "child", 3, continue_from=parent.output)
    assert not (tmp_path / "child").exists()
    with pytest.raises(ValueError, match="no moves"):
        PlannerServer(RecordedEnv(), tmp_path / "work", tmp_path / "child", 9, continue_from=tmp_path / "nothing")
    assert not (tmp_path / "child").exists()


def test_check_texts_report_errors_and_where_a_slow_check_stopped(tmp_path):
    from harnesses.planner import rules
    from harnesses.planner.server import check_text, earlier_text
    server = auto(tmp_path)
    for row in ROWS[:58]:
        server.handle("do", row["action"])
    raises = "def step(board, action):\n    raise ValueError('no idea')\ndef won(board):\n    return False\n"
    current, earlier = server.level_moves()
    result = rules.check(raises, current)
    text = check_text(result, current)
    assert "0 of the 0" not in text and "raised an error on 2 moves" in text and "no idea" in text, text
    assert "an error on 53" in earlier_text(rules.check(raises, earlier), earlier)
    slow = rules.check(RULES, current, seconds=-1)  # the time is up before the first move
    assert slow["stopped_at"] == 57
    stopped = "the check stopped at move 57: rules.py is too slow; move 57 and later were not checked"
    assert stopped in check_text(slow, current)
    assert "stopped at move 1 " in earlier_text(rules.check(RULES, earlier, seconds=-1), earlier)


def test_an_error_in_the_goal_of_plan_py_is_shown():
    from harnesses.planner import rules
    from harnesses.planner.server import plan_text
    code = "def plan(board):\n    return search(board, lambda b: 1 / 0)\n"
    result = rules.plan(RULES, ROWS[0]["before"]["grid"], ["ACTION1"], 1000, 5, plan_code=code)
    text = plan_text(result)
    assert "returned None" in text and "error: goal failed: ZeroDivisionError" in text, text


def test_play_texts_number_moves_as_the_run_does(tmp_path):
    server = auto(tmp_path)
    (server.workspace / "rules.py").write_text(WRONG, encoding="utf-8")
    for row in ROWS[:3]:
        server.handle("do", row["action"])
    ok, text = server.handle("play", actions(3, 6))
    assert ok and "after move 4 (" in text and "after move 1 " not in text, text
    ok, text = server.handle("play", "ACTION6")  # not available: refused, one period
    assert "move 5 (ACTION6) was refused: ACTION6 is not available." in text and ".." not in text, text


def test_plan_py_timeouts_lowercase_names_and_reset():
    from harnesses.planner import rules
    from harnesses.planner.server import plan_text
    board = ROWS[0]["before"]["grid"]
    slow = rules.plan(RULES, board, ["ACTION1"], 1000, 1, plan_code="def plan(board):\n    while True:\n        pass\n")
    assert plan_text(slow).startswith("plan(board) in plan.py did not finish"), plan_text(slow)
    code = "def plan(board):\n    return ['action4', 'RESET', 'action3']\n"
    result = rules.plan(RULES, board, ["ACTION1", "ACTION3", "ACTION4"], 1000, 5, plan_code=code, reset_board=board)
    assert result["plan"] == ["ACTION4", "RESET", "ACTION3"] and result["stop"] is None, result
    assert result["final"] == rules.predict(RULES, board, ["ACTION3"])["boards"][0]
    unknown = rules.plan(RULES, board, ["ACTION1"], 1000, 5, plan_code="def plan(board):\n    return ['JUMP']\n")
    text = plan_text(unknown)
    assert "cannot follow it" in text and "Play it" not in text, text

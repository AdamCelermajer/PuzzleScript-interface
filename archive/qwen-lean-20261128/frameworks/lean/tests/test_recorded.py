"""The lean tools on recorded game data: moves of two 5 Nov 2026 Qwen runs replayed through the player.

data/modality-0001-first60.jsonl and data/icecrates-0003-first80.jsonl are the first moves of
output/workbench/20261105T080749-vast-4x5090-800-xhigh-merged/run-0001 and run-0003 (grids only).
A fake game server answers each action with the recorded next board.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from frameworks.lean import prompt, rules
from frameworks.lean.player import LeanPlayer
from game.types import GameAction, GameState

DATA = Path(__file__).with_name("data")
ACTIONS = [GameAction.ACTION1, GameAction.ACTION2, GameAction.ACTION3, GameAction.ACTION4, GameAction.ACTION5,
           GameAction.ACTION7]


def frame(side: dict) -> SimpleNamespace:
    return SimpleNamespace(frame=[side["grid"]], levels_completed=side["levels_completed"],
                           win_levels=side["win_levels"], available_actions=ACTIONS,
                           state=GameState[side["state"]])


class RecordedServer:
    """Plays back a transitions file: each action must be the recorded one."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows, self.actions, self.max_steps = rows, [], len(rows)
        self.frame = frame(rows[0]["before"])
        self.finished, self.reason = False, ""

    def handle(self, command: str, action: str):
        row = self.rows[len(self.actions)]
        assert row["action"] == action
        self.actions.append(action)
        self.frame = frame(row["after"])
        self.finished = len(self.actions) >= len(self.rows)
        return True, "ok"


def load(name: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / name).read_text(encoding="utf-8").splitlines()]


def replay(name: str, tmp_path: Path) -> LeanPlayer:
    rows = load(name)
    player = LeanPlayer(RecordedServer(rows), SimpleNamespace(replies=[]), prompt.Tools(), tmp_path, tmp_path,
                        max_replies=1)
    for row in rows:
        assert player.play_one(row["action"]) is not None
    return player


@pytest.mark.parametrize("name", ["modality-0001-first60.jsonl", "icecrates-0003-first80.jsonl"])
def test_change_report_on_recorded_moves(name, tmp_path):
    rows = load(name)
    player = replay(name, tmp_path)
    assert len(player.moves) == len(rows)
    for row, move in zip(rows, player.moves):
        unchanged = row["before"]["grid"] == row["after"]["grid"]
        assert (move.events == ["nothing changed"]) == unchanged
        assert move.level_up == (row["after"]["levels_completed"] > row["before"]["levels_completed"])
        assert 1 <= len(move.events) <= 5


def test_undo_and_reset_are_named_without_knowing_what_they_are(tmp_path):
    player = replay("icecrates-0003-first80.jsonl", tmp_path)
    undo = [move for move in player.moves if move.action == "ACTION7" and move.events != ["nothing changed"]]
    assert undo and all(move.note.startswith("same board as before move") for move in undo)
    resets = [move for move in player.moves if move.action == "RESET" and move.events != ["nothing changed"]]
    assert all(move.note.startswith("same board as before move") for move in resets)


def test_checker_on_recorded_moves(tmp_path):
    player = replay("modality-0001-first60.jsonl", tmp_path)
    jobs = [move.as_job() for move in player.moves]
    still = "def step(board, action):\n    return board\n\ndef won(board):\n    return False\n"
    result = rules.check(still, jobs)
    changed = sum(1 for move in player.moves if move.events != ["nothing changed"] and not move.level_up
                  and move.action != "RESET")
    assert result["ok"] and result["mismatch_count"] == changed
    assert result["won_false_at_win"]  # the level ended once in these moves, and won() never says so


def test_state_message_from_recorded_moves(tmp_path):
    player = replay("icecrates-0003-first80.jsonl", tmp_path)
    player.code = "def step(board, action):\n    return board\n\ndef won(board):\n    return False\n"
    player.since = player.moves[-20:]
    player.refresh()
    text = player.render()
    for title in ("# Game status", "# Your rule file, rules.py", "# Current board", "# Moves on this level",
                  "# Rule check", "# Planner", "# Untried"):
        assert title in text
    assert "contradict them" in text
    assert "No plan: your rules reach 1 board from here and none satisfies won()" in text
    assert "The search has no depth limit" in text and "This is about your rules, not the level." in text
    assert "--- moves played after your last reply:" in text
    assert "# Board at the start of this level" not in text  # the last move was a RESET
    assert len(text) < 12_000


def test_game_service_failure_is_reported_then_ends_the_run(tmp_path):
    class Failing(RecordedServer):
        def handle(self, command, action):
            raise ConnectionError("502 Bad Gateway")

    player = LeanPlayer(Failing(load("modality-0001-first60.jsonl")), SimpleNamespace(replies=[]), prompt.Tools(),
                        tmp_path, tmp_path, max_replies=1)
    assert player.play_one("ACTION1") is None and "the game service failed" in player.stops[-1]
    assert player.play_one("ACTION1") is None
    with pytest.raises(RuntimeError, match="3 times in a row"):
        player.play_one("ACTION1")


def test_level_start_board_is_shown_once_the_board_differs(tmp_path):
    player = replay("modality-0001-first60.jsonl", tmp_path)
    start = player.level_start()
    assert start == player.moves[55].after  # level 2 began after move 56
    assert start != player.board
    assert "# Board at the start of this level" in player.render()


def test_old_thinking_is_dropped_unless_kept(tmp_path):
    player = replay("modality-0001-first60.jsonl", tmp_path)
    player.thoughts = ["I think tile 5 is the player."]
    assert "tile 5 is the player" not in player.render()
    player.tools.keep_thinking = 1
    assert "# Your thinking in your last replies\nI think tile 5 is the player." in player.render()


def test_a_100_move_level_shows_40_lines_and_a_count(tmp_path):
    from frameworks.lean import movelog
    player = replay("modality-0001-first60.jsonl", tmp_path)
    board = [[0, 1], [2, 3]]
    player.moves = [movelog.Move(i, "ACTION1", board, board, player.level, False, ["nothing changed"])
                    for i in range(1, 101)]
    player.since = player.moves[-3:]
    title, body = player.level_moves()
    lines = body.splitlines()
    assert title == "Moves on this level" and lines[0] == "(60 earlier moves on this level not shown)"
    assert sum(1 for line in lines if line.startswith("#")) == 40
    assert lines.index("--- moves played after your last reply:") == 38


def test_checker_none_cannot_hide(tmp_path):
    player = replay("modality-0001-first60.jsonl", tmp_path)
    jobs = [move.as_job() for move in player.moves]
    always = "def step(board, action):\n    return None\n\ndef won(board):\n    return True\n"
    result = rules.check(always, jobs)
    assert result["checked"] == 0 and result["won_true_no_win_count"] > 0 and result["none_count"] > 0
    player.code, player.check = always, result
    lines = player.check_lines()
    assert lines[0].startswith("Your rules predict nothing yet")
    assert any(line.startswith("won() is True on") for line in lines)
    assert any(line.startswith("step returned None for") for line in lines)


def test_a_new_rule_file_that_predicts_fewer_moves_is_named(tmp_path):
    player = replay("modality-0001-first60.jsonl", tmp_path)
    player.tools.rules = "required"  # rule files without won(): checked only under "required"
    player.code = "def step(board, action):\n    return copy(board)\n"
    player.refresh()
    player.code = "def step(board, action):\n    return None\n"
    player.refresh()
    assert any(line.startswith("This rules.py predicts 0 moves; the one before it predicted") for line in player.check_lines())


# -- item 8: no paid reply thrown away -------------------------------------------------------
def test_short_action_names_and_unknown_acts_keep_the_reply(tmp_path):
    from frameworks.lean.reply import parse
    assert parse("<act>A1 A2*2 ACTION3</act>").moves == ["ACTION1", "ACTION2", "ACTION2", "ACTION3"]
    reply = parse("<notes>keep me</notes><rules>def step(b, a):\n    return None\n</rules><act>jump left</act>")
    assert not reply.empty and reply.moves == []
    player = replay("modality-0001-first60.jsonl", tmp_path)
    player.apply(reply)
    assert player.notes == "keep me" and "return None" in player.code
    assert player.stops[-1] == "not understood in <act>: jump left (no move was played)"


def test_a_rule_file_that_does_not_load_keeps_the_last_good_one(tmp_path):
    from frameworks.lean.reply import parse
    player = replay("modality-0001-first60.jsonl", tmp_path)
    player.apply(parse("<rules>def step(board, action):\n    return None\n</rules>"))
    good = player.code
    player.apply(parse("<rules>def step(board, action)\n    return None\n</rules>"))  # syntax error
    assert player.code == good and player.rules_error.startswith("Your new rules.py did not load, so the one before is kept")
    assert "# Rule file\nYour new rules.py did not load" in player.render()
    assert (tmp_path / "rules_rejected.py").is_file()


def test_a_forced_reply_that_fails_is_counted_with_its_error(tmp_path):
    from harnesses.base import TurnResult

    class Session:
        replies: list = []

        def __init__(self):
            self.calls = 0

        def turn(self, instruction, images=(), timeout=None, *, thinking=True):
            self.calls += 1
            self.replies.append({"turn": self.calls, "thinking_on": thinking})
            if thinking:
                return TurnResult(text="I am not sure yet.", session_id="s", usage={})
            return TurnResult(text="", session_id="s", usage={}, exit_code=1, error="ProviderError: HTTP 500")

    player = LeanPlayer(RecordedServer(load("modality-0001-first60.jsonl")), Session(), prompt.Tools(), tmp_path, tmp_path,
                        max_replies=10)
    assert player.run() == "reply_budget_exhausted"  # a good first reply resets the failures-in-a-row count
    rows = [json.loads(line) for line in (tmp_path / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
    forced = [row for row in rows if row["forced_action_reply"]]
    assert len(forced) == 5 and all(row["error"] == "ProviderError: HTTP 500" for row in forced)
    assert player.replies == 10  # both replies of each round are counted



# -- rules = "optional" (the default since 24 Nov) ----------------------------------------------
def test_optional_rules_show_the_tools_only_with_a_loadable_rule_file_with_won(tmp_path):
    from frameworks.lean.reply import parse
    player = replay("modality-0001-first60.jsonl", tmp_path)
    assert player.optional
    text = player.render()
    for absent in ("# Your rule file", "# Rule check", "# Planner"):
        assert absent not in text, absent
    assert text.index("# Your notes") < text.index("# Current board")
    assert text.rstrip().endswith("Your turn: reply with <act>, <notes>, <query> or <rules> blocks.")
    player.apply(parse("<rules>def step(board, action):\n    return copy(board)\n</rules>"))  # no won() yet
    player.refresh()
    text = player.render()
    assert "# Your rule file, rules.py" in text and "# Rule check" not in text and "# Planner" not in text
    assert player.check is None and player.plan is None and not player.rules_active()
    player.apply(parse("<rules>def step(board, action):\n    return copy(board)\n\ndef won(board):\n    return False\n</rules>"))
    player.refresh()
    text = player.render()
    assert player.rules_active() and "# Rule check" in text and "# Planner" in text


def test_required_rules_keep_the_stage_1_state_message(tmp_path):
    player = replay("modality-0001-first60.jsonl", tmp_path)
    player.tools.rules = "required"
    text = player.render()
    assert "# Your rule file, rules.py\n(none yet)" in text and "# Planner" in text
    assert text.index("# Your rule file") < text.index("# Your notes")

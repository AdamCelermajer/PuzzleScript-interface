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
    for title in ("# Game status", "# Your rule file, rules.py", "# Current board", "# Moves since your last reply",
                  "# Rule check", "# Planner", "# Untried"):
        assert title in text
    assert "contradict your rules" in text
    assert "No plan: your rules allow no board" in text and "This is about your rules, not the level." in text
    assert "... 8 moves ..." in text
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

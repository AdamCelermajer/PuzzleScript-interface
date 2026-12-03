"""60 recorded Modality moves, played back as a game environment for offline tests."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from game.types import GameAction, GameState

DATA = Path(__file__).with_name("data")
ROWS = [json.loads(line) for line in (DATA / "modality-0001-first60.jsonl").read_text(encoding="utf-8").splitlines()]
ACTIONS = [GameAction.ACTION1, GameAction.ACTION2, GameAction.ACTION3, GameAction.ACTION4, GameAction.ACTION5,
           GameAction.ACTION7]


def frame(side: dict) -> SimpleNamespace:
    return SimpleNamespace(frame=[side["grid"]], levels_completed=side["levels_completed"], win_levels=side["win_levels"],
                           available_actions=ACTIONS, state=GameState[side["state"]], rendered_frame=None, projection={})


class RecordedEnv:
    """Plays back the recorded moves; reset() at the start gives the first board."""

    def __init__(self) -> None:
        self.index = -1

    def reset(self):
        if self.index < 0:
            self.index = 0
            return frame(ROWS[0]["before"])
        return self._next("RESET")

    def step(self, action):
        return self._next(action.name)

    def _next(self, name):
        row = ROWS[self.index]
        assert row["action"] == name, (self.index, row["action"], name)
        self.index += 1
        return frame(row["after"])


def step_once(code: str, board: list, action: str = "ACTION1") -> dict:
    """rules.py's step(board, action) run through the worker's check task: {"ok", "boards": [the board after it]}
    (no board when step returned None or raised), or the worker's error."""
    from harnesses.planner_loop import rules
    move = {"i": 1, "action": action, "before": board, "after": [[-1]], "level_up": False}  # never the prediction
    result = rules.check(code, [move], seconds=5)
    if not result.get("ok"):
        return result
    return {"ok": True, "boards": [item["predicted"] for item in result["mismatches"]]}

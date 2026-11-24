"""The move log: every move the harness played, with the reports built from it.

- ``Move``: one recorded move (boards before and after, levels, the change report lines).
- ``query``: the move-log query (``move 12``, ``moves 10-20``, ``action ACTION3``, ``tile 5``).
- ``untried``: actions never pressed on this level, and per set of tile numbers on screen.
- ``conflicts``: the same board and action seen with two different results (hidden state or
  animation: no board-to-board rule file can fit both).
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from frameworks.lean.board import Board, key


@dataclass
class Move:
    i: int                  # 1-based index over the whole run (the action count after it)
    action: str
    before: Board
    after: Board
    level: int              # levels completed before the move
    level_up: bool
    events: list[str] = field(default_factory=list)
    note: str = ""          # "same board as before move N", "LEVEL COMPLETED", ...

    def line(self) -> str:
        text = "; ".join(self.events)
        return f"#{self.i} {self.action}: {text}" + (f" [{self.note}]" if self.note else "")

    def as_job(self) -> dict:
        return {"i": self.i, "action": self.action, "before": self.before, "after": self.after,
                "level_up": self.level_up}


def tiles(board: Board) -> frozenset:
    return frozenset(value for row in board for value in row)


def query(moves: list[Move], text: str, limit: int = 12) -> list[str]:
    text = text.strip()
    found: list[Move]
    if match := re.fullmatch(r"moves?\s+(\d+)\s*-\s*(\d+)", text, re.I):
        low, high = int(match[1]), int(match[2])
        found = [move for move in moves if low <= move.i <= high]
    elif match := re.fullmatch(r"moves?\s+(\d+)", text, re.I):
        found = [move for move in moves if move.i == int(match[1])]
    elif match := re.fullmatch(r"action\s+(\w+)", text, re.I):
        found = [move for move in moves if move.action == match[1].upper()]
    elif match := re.fullmatch(r"tile\s+(\d+)", text, re.I):
        word = f"tile {match[1]} "
        found = [move for move in moves if any(line.startswith(word) or f"tiles {match[1]} " in line
                                                for line in move.events)]
    else:
        return [f"query {text!r} not understood; use: move N | moves A-B | action ACTIONn | tile T"]
    if not found:
        return [f"query {text!r}: no matching move"]
    shown = found[-limit:]
    head = [f"query {text!r}: {len(found)} moves" + (f", the last {limit} shown" if len(found) > limit else "")]
    return head + [move.line() for move in shown]


def untried(moves: list[Move], level: int, board: Board, available: list[str]) -> list[str]:
    actions = [action for action in available if action != "RESET"]
    here = [move for move in moves if move.level == level]
    pressed = Counter(move.action for move in here)
    lines = []
    never = [action for action in actions if not pressed[action]]
    if never:
        lines.append(f"never pressed on this level: {' '.join(never)}")
    screen = tiles(board)
    same = [move for move in moves if tiles(move.before) == screen]
    counts = Counter(move.action for move in same)
    changed = Counter(move.action for move in same if move.events != ["nothing changed"])
    ids = " ".join(str(tile) for tile in sorted(screen))
    tried = ", ".join(f"{action} x{counts[action]} ({changed[action]} changed the board)"
                      for action in actions if counts[action])
    missing = [action for action in actions if not counts[action]]
    lines.append(f"with exactly the tiles now on screen ({ids}): " + (tried or "no move yet")
                 + (f"; never: {' '.join(missing)}" if missing and tried else ""))
    return lines


def conflicts(moves: list[Move], limit: int = 3) -> list[str]:
    """Moves where the same board and action gave different results."""
    seen: dict = {}
    lines = []
    for move in moves:
        if move.action == "RESET" or move.level_up:
            continue
        state = (key(move.before), move.action)
        if state in seen and seen[state][1] != key(move.after):
            lines.append(f"moves {seen[state][0]} and {move.i}: the same board and {move.action}, different results")
        else:
            seen.setdefault(state, (move.i, key(move.after)))
    if len(lines) > limit:
        lines = lines[:limit] + [f"(+{len(lines) - limit} more)"]
    return lines

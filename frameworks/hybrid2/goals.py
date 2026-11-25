"""The goal language: what ends a level, as a condition on the abstract state.

A goal names tile numbers, as the board shows them; the world model maps them to movers and floors:

- ``all_on``: every thing (a mover shown by one of ``things``) stands on a place (a floor in ``places``);
  there is at least one thing.
- ``all_covered``: every place has a thing on it; there is at least one place.
- ``some_on``: at least one thing stands on a place.
- ``none_left``: no thing remains (a thing that never moved counts by its tile number).
- ``exact``: ``all_on`` and ``all_covered`` at once (as many things on places as places; PuzzleScript
  games often state both).

A goal is refuted when it holds on a board where the level went on (every recorded board after a move
that did not end the level, and every level's first board). Nothing here knows any game.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

KINDS = ("all_on", "all_covered", "some_on", "none_left", "exact")


@dataclass
class Goal:
    kind: str
    things: tuple[int, ...]
    places: tuple[int, ...] = ()
    source: str = "qwen"          # qwen | fallback | test
    call: int | None = None       # the Qwen call that proposed it
    status: str = "open"          # open | refuted | confirmed
    why: str = ""
    levels: list[int] = field(default_factory=list)  # levels it completed
    picked_by: list = field(default_factory=list)     # Qwen calls that picked it

    def text(self) -> str:
        things = "/".join(map(str, self.things))
        places = "/".join(map(str, self.places))
        return {"all_on": f"every {things} on {places}", "all_covered": f"every {places} covered by {things}",
                "some_on": f"some {things} on {places}", "none_left": f"no {things} left",
                "exact": f"every {things} on {places} and every {places} covered"}[self.kind]

    def as_json(self) -> dict:
        return {"type": self.kind, "things": list(self.things), "places": list(self.places), "source": self.source,
                "call": self.call, "status": self.status, "why": self.why, "levels": self.levels,
                "picked_by": self.picked_by}


def parse(item: Any) -> Goal | None:
    """One goal from Qwen's JSON, or None if it does not fit the schema."""
    if not isinstance(item, dict):
        return None
    kind = str(item.get("type") or "").strip()
    if kind not in KINDS:
        return None
    try:
        things = tuple(sorted({int(x) for x in item.get("things") or []}))
        places = tuple(sorted({int(x) for x in item.get("places") or []}))
    except (TypeError, ValueError):
        return None
    if not things or (kind != "none_left" and not places):
        return None
    return Goal(kind, things, places)


class Checker:
    """Evaluates goals on a fitted model's abstract states."""

    def __init__(self, model) -> None:
        self.model = model

    def _things(self, goal: Goal) -> tuple[set, set]:
        movers, static = set(), set()
        for tile in goal.things:
            mover = self.model.kind(tile)
            if mover is None:
                static.add(self.model.v(tile))
            else:
                movers.add(mover)
        return movers, static

    def _places(self, goal: Goal) -> set:
        places = set()
        for tile in goal.places:
            mover = self.model.kind(tile)
            if mover is None:
                places.add(self.model.v(tile))
            else:  # a picture of a mover on a floor: the floors it shows
                places |= {g for (m, g), t in self.model.show.items() if m == mover and t == self.model.v(tile)}
        return places

    def holds(self, goal: Goal, state: tuple) -> bool:
        movers, static = self._things(goal)
        places = self._places(goal)

        def is_thing(cell) -> bool:
            mover, floor = cell
            return (mover is not None and mover in movers) or (mover is None and floor in static)

        if goal.kind == "none_left":
            return not any(is_thing(cell) for cell in state)
        if goal.kind == "all_on":
            things = [cell for cell in state if is_thing(cell)]
            return bool(things) and all(cell[1] in places for cell in things)
        if goal.kind == "all_covered":
            spots = [cell for cell in state if cell[1] in places]
            return bool(spots) and all(cell[0] is not None and cell[0] in movers for cell in spots)
        if goal.kind == "some_on":
            return any(is_thing(cell) and cell[1] in places for cell in state)
        if goal.kind == "exact":
            things = [cell for cell in state if is_thing(cell)]
            spots = [cell for cell in state if cell[1] in places]
            return (bool(things) and all(cell[1] in places for cell in things)
                    and all(cell[0] is not None and cell[0] in movers for cell in spots))
        return False

    def distance(self, goal: Goal, state: tuple, width: int) -> int:
        """A rough count of moves still needed (0 when the goal holds): for each thing not on a place (or
        place not covered), the grid distance to the nearest place (thing); for "none left", the things."""
        movers, static = self._things(goal)
        places = self._places(goal)
        things, spots = [], []
        for index, (mover, floor) in enumerate(state):
            if (mover is not None and mover in movers) or (mover is None and floor in static):
                things.append((divmod(index, width), floor in places))
            if floor in places:
                spots.append((divmod(index, width), mover is not None and mover in movers))
        if goal.kind == "none_left":
            return len(things)

        def nearest(cell, others) -> int:
            return min((abs(cell[0] - o[0]) + abs(cell[1] - o[1]) for o in others), default=0)

        if goal.kind == "exact":
            return (sum(nearest(cell, [c for c, _ in spots]) for cell, on in things if not on)
                    + sum(nearest(cell, [c for c, _ in things]) for cell, covered in spots if not covered))
        if goal.kind == "all_on":
            return sum(nearest(cell, [c for c, _ in spots]) for cell, on in things if not on)
        if goal.kind == "all_covered":
            return sum(nearest(cell, [c for c, _ in things]) for cell, covered in spots if not covered)
        if goal.kind == "some_on":
            return 0 if any(on for _, on in things) else min(
                (nearest(cell, [c for c, _ in spots]) for cell, _ in things), default=0)
        return 0

    def applies(self, goal: Goal, state: tuple) -> bool:
        """Whether the goal's things and places are on this board at all."""
        movers, static = self._things(goal)
        places = self._places(goal)
        has_thing = any((m is not None and m in movers) or (m is None and g in static) for m, g in state)
        has_place = any(g in places for _, g in state)
        if goal.kind == "none_left":
            return has_thing
        return has_thing and has_place

    def refuted(self, goal: Goal, since: int = 0) -> str:
        """Why the recorded boards rule the goal out ("" if they do not); only moves from position ``since``
        of the record on (the earlier ones were checked on the same model)."""
        model = self.model
        level = model.moves[since - 1].level if 0 < since <= len(model.moves) else None
        for move in model.moves[since:]:
            state = model.states.get(move.i)
            if move.level != level and state is not None:
                level = move.level
                if self.holds(goal, state):
                    return f"it holds on the first board of level {move.level + 1}"
            after = model.after_states.get(move.i)
            if after is not None and not move.level_up and self.holds(goal, after):
                return f"it holds after move {move.i}, and the level went on"
        return ""


def candidates(model, state: tuple, known: set[str], limit: int = 24) -> list[Goal]:
    """Code's goals for this board, in code's order, without the ``known`` ones and the ones the recorded
    boards rule out. A *rare* tile is a floor tile on the board at most 4 times (rarest first). In order:
    for each kind of thing on the board and each rare tile, every thing on it / it covered / both; the
    player on a rare tile; no thing of a kind left; no rare tile left. At most ``limit``."""
    from collections import Counter

    from frameworks.hybrid2.model import AGENT

    counts = Counter(g for _, g in state if isinstance(g, int))
    rare = [g for g, n in sorted(counts.items(), key=lambda kv: (kv[1], kv[0])) if n <= 4]
    kinds: dict[str, list[int]] = {}
    for tile, mover in model.mover_of.items():
        kinds.setdefault(mover, []).append(tile)
    present = sorted({m for m, _ in state if m is not None} - {AGENT})
    goals = [Goal(kind, tuple(sorted(kinds[m])), (g,), source="code")
             for m in present for g in rare for kind in ("all_on", "all_covered", "exact")]
    if AGENT in kinds and any(m == AGENT for m, _ in state):
        goals += [Goal("some_on", tuple(sorted(kinds[AGENT])), (g,), source="code") for g in rare]
    goals += [Goal("none_left", tuple(sorted(kinds[m])), (), source="code") for m in present]
    goals += [Goal("none_left", (g,), (), source="code") for g in rare]
    checker = Checker(model)
    out, texts = [], set(known)
    for goal in goals:
        if goal.text() in texts or not checker.applies(goal, state) or checker.refuted(goal):
            continue
        texts.add(goal.text())
        out.append(goal)
        if len(out) >= limit:
            break
    return out

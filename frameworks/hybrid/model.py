"""The hybrid system's world model: learned from the recorded moves alone, used to predict and to plan.

Nothing here knows any game. The model is fitted again from all recorded moves whenever the controller
needs it (``Model.fit``); a fit is deterministic. Its built-in assumptions are the rule language
(frameworks/hybrid/README.md):

1. The board is a grid of tile numbers; one number is one picture.
2. One object, the agent, moves with the move actions, and each move action has one direction.
   The agent is found as the one-cell tile that changes place most often; its other pictures are
   found where it changes picture while it moves.
3. Two layers: a mover (the agent, or a thing it can move) stands on a floor. A tile number shows a floor
   alone, or one mover on one floor (the appearance table). What lies under a mover is remembered
   from when the cell was last seen uncovered, and an earlier board seen again on the level brings
   back what was remembered then (undo, reset).
4. A move changes only the cells on the line from the agent in the move's direction. Its effect: some
   movers on that line advance or vanish, and some floors change.
5. Which effect happens depends only on the window: the floor under the agent and the mover and floor
   of the next three cells (or the board's edge). The four directions share their rules unless the
   recorded moves say otherwise (the action is a feature the learner uses last).
6. If a recorded move carried the agent more than one cell, moves repeat until blocked (sliding),
   and each recorded move is explained as a chain of one-cell steps.
7. Tiles that change in place away from the agent's line are one tile with several pictures
   (animation): the model compares boards with such tiles merged.
8. An action that brings back the board before the last change is an undo; RESET brings back the
   level's first board. Other actions that change nothing are no-ops.

Effects and rules are data: an effect is ``(moves, floors)``, ``moves`` a tuple of ``(from, to)``
offsets along the line (``to`` None: the mover vanished) and ``floors`` a tuple of ``(offset, new floor)``.
Which effect happens in which window is learned as a decision tree over the window's features; its
leaves are the readable rules (``rules()``).
"""
from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable

Board = list[list[int]]
EDGE = "edge"        # outside the board, as a feature value
NOTHING = "-"        # no mover in a cell
UNKNOWN = "?"        # a floor not seen yet (under a mover since the level began)
AGENT = "A"
BLOCKED = ((), ())   # the effect "nothing changes"
FEATURES = ("g0", "m1", "g1", "m2", "g2", "m3", "g3", "act")
GROUND_FEATURES = {0, 2, 4, 6}   # indices of floor features
ACT = 7
WINDOW = 3                        # cells ahead of the agent that the features look at
MAX_REPEAT = 64                   # one-cell steps at most in one repeated move


# ---------------------------------------------------------------------------------------------
# recorded moves


@dataclass
class Move:
    """One recorded transition (a row of transitions.jsonl)."""
    i: int
    action: str
    before: Board
    after: Board
    level: int          # levels completed before the move
    level_up: bool

    @classmethod
    def from_record(cls, record: dict) -> "Move":
        before, after = record["before"], record["after"]
        return cls(int(record.get("action_index") or 0), str(record["action"]), before["grid"], after["grid"],
                   int(before.get("levels_completed") or 0),
                   int(after.get("levels_completed") or 0) > int(before.get("levels_completed") or 0))


def key(board: Board) -> tuple:
    return tuple(tuple(row) for row in board)


def same_shape(a: Board, b: Board) -> bool:
    return len(a) == len(b) and all(len(x) == len(y) for x, y in zip(a, b))


def changed(a: Board, b: Board) -> list[tuple[int, int]]:
    return [(r, c) for r, (ra, rb) in enumerate(zip(a, b)) for c, (x, y) in enumerate(zip(ra, rb)) if x != y]


def ids_at(board: Board) -> dict[int, list[tuple[int, int]]]:
    found: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for r, row in enumerate(board):
        for c, value in enumerate(row):
            found[value].append((r, c))
    return found


class UnionFind:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)

    def groups(self) -> dict[Any, set]:
        out: dict[Any, set] = defaultdict(set)
        for x in list(self.parent):
            out[self.find(x)].add(x)
        return out


# ---------------------------------------------------------------------------------------------
# abstract states: a tuple of (mover, floor) cells in row-major order, with the board's shape


@dataclass(frozen=True)
class Shape:
    h: int
    w: int

    def inside(self, r: int, c: int) -> bool:
        return 0 <= r < self.h and 0 <= c < self.w

    def index(self, r: int, c: int) -> int:
        return r * self.w + c


def agent_index(state: tuple) -> int | None:
    for index, (mover, _) in enumerate(state):
        if mover == AGENT:
            return index
    return None


# ---------------------------------------------------------------------------------------------
# the decision tree


@dataclass
class Leaf:
    label: tuple
    counts: Counter
    examples: list[int] = field(default_factory=list)
    met: dict = field(default_factory=dict)   # ALWAYS feature -> the values its moves had

    @property
    def conflict(self) -> bool:
        return len(self.counts) > 1


@dataclass
class Node:
    feature: int
    children: dict
    default: tuple
    counts: Counter


def entropy(counts: Counter) -> float:
    total = sum(counts.values())
    return -sum(n / total * math.log2(n / total) for n in counts.values() if n)


# Near before far: the mover ahead, the agent's floor, the floor ahead, then the cells beyond; the
# action last. The learner always splits on the first three (ALWAYS) and then on the first feature in
# this order that separates the effects, so a rule about what lies beyond is only made within one
# (mover ahead, agent floor, floor ahead) triple, and a triple never met is a guess, not a rule.
ORDER = (1, 0, 2, 3, 4, 5, 6, ACT)
ALWAYS = (1, 0, 2)   # m1, g0, g1: split on them whenever they vary, gain or not


def build_tree(rows: list[tuple[tuple, tuple, int]], features: Iterable[int], depth: int = 0,
               split: str = "near") -> Leaf | Node:
    """A decision tree over (features, effect, move index) rows. ``split``: "near" (the first feature in
    ``ORDER`` with any information gain) or "gain" (the feature with the most, ID3). Either way the
    action is used only when no other feature separates the rows (the directions share their rules
    unless the data says otherwise)."""
    counts = Counter(label for _, label, _ in rows)
    majority = max(sorted(counts, key=str), key=lambda label: counts[label])

    def leaf() -> Leaf:
        return Leaf(majority, counts, [i for _, _, i in rows], {f: {x[f] for x, _, _ in rows} for f in ALWAYS})

    if len(counts) == 1 or depth > 12:
        return leaf()
    base = entropy(counts)
    best, best_gain = None, 1e-9
    available = set(features)
    if split == "near":  # the cell ahead and the agent's floor always count: a pair never met is a guess
        for f in ALWAYS:
            if f in available and len({x[f] for x, _, _ in rows}) > 1:
                groups: dict[Any, list] = defaultdict(list)
                for row in rows:
                    groups[row[0][f]].append(row)
                remaining = [g for g in available if g != f]
                return Node(f, {value: build_tree(group, remaining, depth + 1, split) for value, group in groups.items()},
                            majority, counts)
    usable = [f for f in ORDER if f in available and f != ACT]
    for pass_features in (usable, [ACT] if ACT in available else []):
        for f in pass_features:
            groups_f: dict[Any, Counter] = defaultdict(Counter)
            for x, label, _ in rows:
                groups_f[x[f]][label] += 1
            if len(groups_f) < 2:
                continue
            rest = sum(sum(c.values()) / len(rows) * entropy(c) for c in groups_f.values())
            gain = base - rest
            if gain > best_gain + 1e-12:
                best, best_gain = f, gain
                if split == "near":
                    break
        if best is not None:
            break
    if best is None:
        return leaf()
    groups: dict[Any, list] = defaultdict(list)
    for row in rows:
        groups[row[0][best]].append(row)
    remaining = [f for f in available if f != best]
    return Node(best, {value: build_tree(group, remaining, depth + 1, split) for value, group in groups.items()},
                majority, counts)


# ---------------------------------------------------------------------------------------------
# the model


class Model:
    """Fit with ``Model.fit(moves)``; then ``step``, ``render``, ``state_of``, ``rules``."""

    def __init__(self) -> None:
        self.moves: list[Move] = []
        self.agent_ids: set[int] = set()
        self.directions: dict[str, tuple[int, int]] = {}
        self.ambiguous: set[str] = set()             # move actions whose every change was also an undo
        self.view: dict[int, int] = {}              # tile -> its animation class (the smallest tile in it)
        self.animated: list[list[int]] = []
        self.floors: set[int] = set()               # tiles seen as a floor (entered or uncovered)
        self.mover_of: dict[int, str] = {}           # tile -> mover type ("A" or "M<tile>")
        self.show: dict[tuple[str, int], int] = {}   # (mover, floor) -> tile
        self.show_n: Counter = Counter()
        self.repeat = False
        self.undo_actions: set[str] = set()
        self.noop_actions: set[str] = set()
        self.reset_ok = 0
        self.statuses: list[dict] = []               # one per recorded move: how it was explained
        self.examples: list[tuple[tuple, tuple, int]] = []
        self.tree: Leaf | Node | None = None
        self.tried: set[tuple] = set()               # novelty keys of the windows met
        self.extra_rules: list[dict] = []            # rules from outside (Qwen), tested; they come first
        self.states: dict[int, tuple] = {}           # move index -> abstract state before it
        self.after_states: dict[int, tuple] = {}     # move index -> abstract state after it (not after a level end)
        self.shapes: dict[int, Shape] = {}
        self.current: tuple | None = None            # abstract state after the last move
        self.current_shape: Shape | None = None
        self.level_start: tuple | None = None        # abstract state at the start of the current level
        self.level_start_board: Board | None = None
        self.seen_states: dict[tuple, tuple] = {}    # board -> abstract state, on the current level
        self._cache: dict[tuple, tuple[tuple, str]] = {}
        self.fit_seconds = 0.0

    # -- fitting ---------------------------------------------------------------------------
    @classmethod
    def fit(cls, moves: list[Move], extra_rules: list[dict] | None = None,
            same_tiles: list[list[int]] | None = None, split: str = "near") -> "Model":
        started = time.monotonic()
        model = cls()
        model.moves = list(moves)
        model.extra_rules = list(extra_rules or [])
        model._agent_and_directions()
        model._animation(same_tiles or [])
        model._layers()
        model._replay()
        rows = model.examples
        model.tree = build_tree(rows, range(len(FEATURES)), split=split) if rows else None
        model.fit_seconds = time.monotonic() - started
        return model

    def v(self, tile: int) -> int:
        return self.view.get(tile, tile)

    def vboard(self, board: Board) -> Board:
        if not self.view:
            return board
        return [[self.view.get(x, x) for x in row] for row in board]

    def _effective(self) -> Iterable[Move]:
        for move in self.moves:
            if move.level_up or move.action == "RESET" or not same_shape(move.before, move.after):
                continue
            if move.before != move.after:
                yield move

    def _agent_and_directions(self) -> None:
        moved: Counter = Counter()
        for move in self._effective():
            before, after = ids_at(move.before), ids_at(move.after)
            for tile, cells in before.items():
                if len(cells) == 1 and len(after.get(tile, ())) == 1 and after[tile][0] != cells[0]:
                    moved[tile] += 1
        if not moved:
            return
        core = moved.most_common(1)[0][0]
        hits, tries = self._undo_hits()
        votes: dict[str, Counter] = defaultdict(Counter)
        for move in self._effective():
            before, after = ids_at(move.before), ids_at(move.after)
            if len(before.get(core, ())) == 1 and len(after.get(core, ())) == 1:
                (r0, c0), (r1, c1) = before[core][0], after[core][0]
                if (r0 == r1) != (c0 == c1):
                    votes[move.action][((r1 > r0) - (r1 < r0), (c1 > c0) - (c1 < c0))] += 1
        # A move action carries the agent one fixed way. An undo brings back the board before the last
        # change, so it carries the agent whichever way undoes the last move. When every change an action
        # made fits both (a step back is an undo too), it counts as a move until a test tells them apart.
        for action, counter in votes.items():
            undo_all = tries[action] > 0 and hits[action] == tries[action]
            direction, n = counter.most_common(1)[0]
            if len(counter) == 1:
                self.directions[action] = direction
                if undo_all:
                    self.ambiguous.add(action)
            elif not undo_all and n >= 0.8 * sum(counter.values()):
                self.directions[action] = direction
        agent = {core}
        for _ in range(6):  # the agent's other pictures: where it changes picture while it moves
            grown = False
            for move in self._effective():
                d = self.directions.get(move.action)
                if d is None:
                    continue
                cells_b = [cell for tile in agent for cell in ids_at(move.before).get(tile, [])]
                cells_a = [cell for tile in agent for cell in ids_at(move.after).get(tile, [])]
                counts_a, counts_b = Counter(x for row in move.after for x in row), Counter(x for row in move.before for x in row)
                diff = set(changed(move.before, move.after))
                h, w = len(move.before), len(move.before[0])
                if len(cells_b) == 1 and not cells_a:
                    (r, c) = cells_b[0]
                    for k in range(1, max(h, w)):
                        q = (r + k * d[0], c + k * d[1])
                        if not (0 <= q[0] < h and 0 <= q[1] < w):
                            break
                        if q in diff and counts_a[move.after[q[0]][q[1]]] == 1:
                            agent.add(move.after[q[0]][q[1]])
                            grown = True
                            break
                elif len(cells_a) == 1 and not cells_b:
                    (r, c) = cells_a[0]
                    for k in range(1, max(h, w)):
                        q = (r - k * d[0], c - k * d[1])
                        if not (0 <= q[0] < h and 0 <= q[1] < w):
                            break
                        if q in diff and counts_b[move.before[q[0]][q[1]]] == 1:
                            agent.add(move.before[q[0]][q[1]])
                            grown = True
                            break
            if not grown:
                break
        self.agent_ids = agent

    def _undo_hits(self) -> tuple[Counter, Counter]:
        """For each action, tested as the undo on its own: (changes that brought back the board before
        the last change on the level, changes). Under the hypothesis only that action takes a board off
        the stack; every other change puts one on."""
        hits: Counter = Counter()
        tries: Counter = Counter()
        for candidate in sorted({m.action for m in self.moves if m.action != "RESET"}):
            level, stack = -1, []
            for move in self.moves:
                if move.level != level:
                    level, stack = move.level, []
                if move.level_up:
                    stack = []
                    continue
                if move.before == move.after:
                    continue
                if move.action == candidate:
                    tries[candidate] += 1
                    if stack and key(move.after) == stack[-1]:
                        hits[candidate] += 1
                        stack.pop()
                        continue
                stack.append(key(move.before))
        return hits, tries

    def agent_cell(self, board: Board) -> tuple[int, int] | None:
        cells = [(r, c) for r, row in enumerate(board) for c, x in enumerate(row) if x in self.agent_ids]
        return cells[0] if len(cells) == 1 else None

    def ray(self, board: Board, p: tuple[int, int], d: tuple[int, int]) -> list[tuple[int, int]]:
        h, w = len(board), len(board[0])
        out, (r, c) = [], p
        while 0 <= r < h and 0 <= c < w:
            out.append((r, c))
            r, c = r + d[0], c + d[1]
        return out

    def _animation(self, same_tiles: list[list[int]]) -> None:
        pairs: Counter = Counter()
        for move in self._effective():
            d = self.directions.get(move.action)
            p = self.agent_cell(move.before)
            if d is None or p is None:
                continue
            line = set(self.ray(move.before, p, d))
            for (r, c) in changed(move.before, move.after):
                x, y = move.before[r][c], move.after[r][c]
                if (r, c) not in line and x not in self.agent_ids and y not in self.agent_ids:
                    pairs[(min(x, y), max(x, y))] += 1
        groups = UnionFind()
        for (x, y), n in pairs.items():
            if n >= 2:
                groups.union(x, y)
        for tiles in same_tiles:
            for tile in tiles[1:]:
                groups.union(tiles[0], tile)
        for rep, members in groups.groups().items():
            if len(members) > 1:
                self.animated.append(sorted(members))
                for tile in members:
                    self.view[tile] = rep

    def _layers(self) -> None:
        """Floors, movers and the appearance table, from the moves where the agent went along its line."""
        agent = {self.v(t) for t in self.agent_ids}
        self.agent_ids = self.agent_ids | agent
        movers = UnionFind()
        floors: set[int] = set()
        show: dict[tuple[Any, int], int] = {}
        show_n: Counter = Counter()
        repeat = False
        for move in self._effective():
            d = self.directions.get(move.action)
            before, after = self.vboard(move.before), self.vboard(move.after)
            p = self.agent_cell(before)
            q = self.agent_cell(after)
            if d is None or p is None or q is None or p == q:
                continue
            line = self.ray(before, p, d)
            diff = set(changed(before, after))
            if not diff <= set(line) or q not in line:
                continue
            kq = line.index(q)
            if kq > 1:
                repeat = True
            # Read from the shape of the change alone: cells ahead of where the agent stopped that changed
            # are where pushed things ended; cells it passed that changed are where they started (and the
            # cell it stopped on, when more things ended than started before it).
            ends = [c for c in line[kq + 1:] if c in diff]
            starts = [c for c in line[1:kq] if c in diff]
            if len(ends) > len(starts):
                starts.append(q)
            floors.add(after[p[0]][p[1]])                     # uncovered when the agent left
            for cell in line[1:kq]:
                floors.add(after[cell[0]][cell[1]])           # passed over (or uncovered by a pushed thing)
            if q not in starts:
                landed = before[q[0]][q[1]]
                floors.add(landed)
                show[(AGENT, landed)] = after[q[0]][q[1]]
                show_n[(AGENT, landed)] += 1
            for start, end in zip(starts, ends):
                tile_from, tile_to, under = before[start[0]][start[1]], after[end[0]][end[1]], before[end[0]][end[1]]
                movers.union(tile_from, tile_to)
                floors.add(under)
                show[(tile_to, under)] = tile_to   # the mover's type is set below
                show_n[(tile_to, under)] += 1
        self.repeat = repeat
        groups = movers.groups()
        self.mover_of = {tile: AGENT for tile in agent}
        for rep, members in groups.items():
            name = f"M{rep}"
            for tile in members:
                if tile not in agent:
                    self.mover_of[tile] = name
        self.floors = {f for f in floors if f not in self.mover_of}
        for (who, under), tile in show.items():
            mover = AGENT if who == AGENT else self.mover_of.get(who)
            if mover is not None and under in self.floors:
                self.show[(mover, under)] = tile
                self.show_n[(mover, under)] += show_n[(who, under)]

    def kind(self, tile: int) -> str | None:
        return self.mover_of.get(self.v(tile))

    def under_guess(self, mover: str, tile: int) -> Any:
        """The floor under a mover shown as ``tile``, when nothing is remembered: the floor most often
        seen with that picture; UNKNOWN if none."""
        options = [(self.show_n[(m, g)], g) for (m, g), t in self.show.items() if m == mover and t == tile]
        return max(options)[1] if options else UNKNOWN

    def initial(self, board: Board) -> tuple:
        cells = []
        for row in self.vboard(board):
            for tile in row:
                mover = self.mover_of.get(tile)
                cells.append((None, tile) if mover is None else (mover, self.under_guess(mover, tile)))
        return tuple(cells)

    def advance(self, state: tuple, board: Board) -> tuple:
        """The state after a move, from the board seen: a floor is what was last seen there."""
        cells = []
        for index, tile in enumerate(x for row in self.vboard(board) for x in row):
            mover = self.mover_of.get(tile)
            if mover is None:
                cells.append((None, tile))
                continue
            under = state[index][1] if index < len(state) else UNKNOWN
            if under == UNKNOWN or (under in self.floors and self.show.get((mover, under), tile) != tile):
                under = self.under_guess(mover, tile)
            cells.append((mover, under))
        return tuple(cells)

    # -- explaining the recorded moves ---------------------------------------------------------
    def features(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], action: str) -> tuple:
        r, c = divmod(p, shape.w)
        values: list[Any] = [state[p][1]]
        for k in range(1, WINDOW + 1):
            rr, cc = r + k * d[0], c + k * d[1]
            if shape.inside(rr, cc):
                mover, floor = state[shape.index(rr, cc)]
                values += [mover or NOTHING, floor]
            else:
                values += [EDGE, EDGE]
        values.append(action)
        return tuple(values)

    @staticmethod
    def novelty(features: tuple) -> tuple:
        g0, m1, g1, m2, g2 = features[:5]
        return (g0, m1, g1, m2, g2) if m1 not in (NOTHING, EDGE) else (g0, m1, g1)

    def apply(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], effect: tuple) -> tuple | None:
        """The state after one effect at agent index ``p``; None when the effect cannot happen here."""
        moves, grounds = effect
        if not moves and not grounds:
            return state
        r, c = divmod(p, shape.w)

        def at(k: int) -> int | None:
            rr, cc = r + k * d[0], c + k * d[1]
            return shape.index(rr, cc) if shape.inside(rr, cc) else None

        cells = list(state)
        carried = {}
        for src, _ in moves:
            index = at(src)
            if index is None or cells[index][0] is None:
                return None
            carried[src] = cells[index][0]
        sources = {at(src) for src, _ in moves}
        for src, _ in moves:
            index = at(src)
            cells[index] = (None, cells[index][1])
        for src, dst in moves:
            if dst is None:
                continue
            index = at(dst)
            if index is None or (cells[index][0] is not None and index not in sources):
                return None
            if cells[index][0] is not None:  # a mover that also moved has not left yet in this order
                return None
            cells[index] = (carried[src], cells[index][1])
        for k, floor in grounds:
            index = at(k)
            if index is None:
                return None
            cells[index] = (cells[index][0], floor)
        return tuple(cells)

    def _target(self, state: tuple, board: Board) -> tuple:
        """What ``board`` says about the cells, using the floors remembered in ``state``."""
        return self.advance(state, board)

    def _explain_single(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], target: tuple,
                        line: list[int]) -> tuple | None:
        diff = [k for k, index in enumerate(line) if state[index] != target[index]]
        if not diff:
            return BLOCKED
        before = defaultdict(list)
        after = defaultdict(list)
        for k, index in enumerate(line):
            if state[index][0] is not None:
                before[state[index][0]].append(k)
            if target[index][0] is not None:
                after[target[index][0]].append(k)
        moves = []
        for mover in set(before) | set(after):
            b, a = before.get(mover, []), after.get(mover, [])
            if len(a) > len(b):
                return None
            vanish = len(b) - len(a)
            # the movers that vanished: the ones furthest ahead (a pushed thing that fell into something)
            kept = b[:len(b) - vanish] if vanish else b
            for src, dst in zip(kept, a):
                if src != dst:
                    moves.append((src, dst))
            for src in b[len(b) - vanish:] if vanish else []:
                moves.append((src, None))
        grounds = []
        for k, index in enumerate(line):
            g0, g1 = state[index][1], target[index][1]
            if g0 != g1 and g0 != UNKNOWN and g1 != UNKNOWN:
                grounds.append((k, g1))
        effect = (tuple(sorted(moves, key=lambda m: m[0])), tuple(grounds))
        result = self.apply(state, shape, p, d, effect)
        if result is None:
            return None
        return effect

    def _generic(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], target: tuple) -> list[tuple]:
        """One-cell effects a repeated move is explained with (sliding): step, push one, push two,
        push into something that swallows the pushed thing (its floor changes to what the board shows)."""
        r, c = divmod(p, shape.w)
        out = [((0, 1),), ((0, 1), (1, 2)), ((0, 1), (1, 2), (2, 3))]
        effects = [(m, ()) for m in out]
        rr, cc = r + 2 * d[0], c + 2 * d[1]
        if shape.inside(rr, cc):
            index = shape.index(rr, cc)
            floor = target[index][1]
            if floor != state[index][1] and floor != UNKNOWN:
                effects.append((((0, 1), (1, None)), ((2, floor),)))
        effects.append((((0, 1), (1, None)), ()))
        return effects

    def _decompose(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], target: tuple,
                   line: list[int], action: str) -> list[tuple[tuple, tuple]] | None:
        """A repeated move as one-cell steps: [(features, effect)], ending with a blocked step."""
        line_set = set(line)
        if any(state[i] != target[i] for i in range(len(state)) if i not in line_set):
            return None

        def search(current: tuple, at: int, depth: int) -> list | None:
            feats = self.features(current, shape, at, d, action)
            if all(current[i] == target[i] for i in line):
                return [(feats, BLOCKED)]
            if depth >= MAX_REPEAT:
                return None
            for effect in self._generic(current, shape, at, d, target):
                nxt = self.apply(current, shape, at, d, effect)
                if nxt is None:
                    continue
                to = at + d[0] * shape.w + d[1]
                if nxt[to][0] != AGENT:
                    continue
                k_to = line.index(to) if to in line_set else None
                if k_to is None:
                    continue
                if any(nxt[i] != target[i] for i in line[:k_to]):  # cells passed must be final
                    continue
                rest = search(nxt, to, depth + 1)
                if rest is not None:
                    return [(feats, effect)] + rest
            return None

        return search(state, p, 0)

    def _replay(self) -> None:
        state: tuple | None = None
        shape: Shape | None = None
        level, start_state, start_board = -1, None, None
        stack: list[tuple] = []
        seen: dict[tuple, tuple] = {}
        undo_ok: Counter = Counter()
        undo_bad: Counter = Counter()
        noop_seen: Counter = Counter()
        noop_bad: Counter = Counter()
        for move in self.moves:
            before = self.vboard(move.before)
            after = self.vboard(move.after)
            if state is None or move.level != level or shape is None or (shape.h, shape.w) != (len(before), len(before[0])):
                shape = Shape(len(before), len(before[0]))
                if move.level != level:  # a new level: nothing remembered yet
                    level, stack, seen = move.level, [], {}
                    start_board = before
                    start_state = self.initial(move.before)
                    seen[key(before)] = start_state
                state = seen.get(key(before)) or self.initial(move.before)
                seen.setdefault(key(before), state)
            self.states[move.i] = state
            self.shapes[move.i] = shape
            status: dict[str, Any] = {"i": move.i, "action": move.action}
            if move.level_up:
                status["kind"] = "level_up"
                self.statuses.append(status)
                state = None
                continue
            if not same_shape(before, after):
                status.update(kind="unexplained", why="the board changed size")
                self.statuses.append(status)
                state = None
                continue
            board_changed = before != after
            if move.action == "RESET":
                status["kind"] = "reset"
                if key(after) == key(start_board):
                    self.reset_ok += 1
                else:
                    status.update(kind="unexplained", why="RESET did not bring back the level's first board")
            elif move.action in self.directions:
                status.update(self._explain_move(move, state, shape, after))
            else:
                top = stack[-1] if stack else key(before)
                if key(after) == top and board_changed:
                    undo_ok[move.action] += 1
                    status["kind"] = "undo"
                elif not board_changed:
                    noop_seen[move.action] += 1
                    status["kind"] = "nothing"
                else:
                    undo_bad[move.action] += 1
                    noop_bad[move.action] += 1
                    status.update(kind="unexplained", why=f"{move.action} changed the board in a way no rule covers")
            self.statuses.append(status)
            # the next state: an earlier board on this level brings back what was remembered then
            if not board_changed:
                nxt = state
            elif key(after) in seen:
                nxt = seen[key(after)]
            else:
                nxt = self.advance(state, move.after)
            if status.get("kind") == "undo" and stack:
                stack.pop()
            elif board_changed:
                stack.append(key(before))
            seen.setdefault(key(after), nxt)
            state = nxt
            self.after_states[move.i] = state
        self.undo_actions = {a for a, n in undo_ok.items() if n and not undo_bad[a]}
        self.noop_actions = {a for a, n in noop_seen.items() if n and not noop_bad[a] and a not in self.undo_actions}
        self.current, self.current_shape = state, shape
        self.level_start = start_state
        self.level_start_board = start_board
        self.seen_states = seen

    def _explain_move(self, move: Move, state: tuple, shape: Shape, after: Board) -> dict:
        d = self.directions[move.action]
        p = agent_index(state)
        if p is None:
            return {"kind": "unexplained", "why": "no agent on the board"}
        target = self._target(state, move.after)
        r, c = divmod(p, shape.w)
        line = [shape.index(rr, cc) for rr, cc in self.ray(after, (r, c), d)]
        off = [i for i in range(len(state)) if state[i] != target[i] and i not in set(line)]
        if off:
            cells = [divmod(i, shape.w) for i in off[:4]]
            return {"kind": "unexplained", "why": "cells off the agent's line changed: "
                    + " ".join(f"({a},{b})" for a, b in cells)}
        if self.repeat:
            steps = self._decompose(state, shape, p, d, target, line, move.action)
            if steps is None:
                return {"kind": "unexplained", "why": "no chain of one-cell steps explains this move"}
            for feats, effect in steps:
                self.examples.append((feats, effect, move.i))
                self.tried.add(self.novelty(feats))
            return {"kind": "move", "steps": len(steps), "effect": effect_text(steps[0][1])}
        effect = self._explain_single(state, shape, p, d, target, line)
        feats = self.features(state, shape, p, d, move.action)
        if effect is None:
            return {"kind": "unexplained", "why": "something appeared on the agent's line"}
        self.examples.append((feats, effect, move.i))
        self.tried.add(self.novelty(feats))
        return {"kind": "move", "effect": effect_text(effect)}

    # -- prediction ---------------------------------------------------------------------------
    def predict_effect(self, feats: tuple) -> tuple[tuple, str]:
        """(effect, how): how is "rule", "guess" (a value the rules never met) or "conflict"."""
        if feats in self._cache:
            return self._cache[feats]
        answer = self._predict(feats)
        self._cache[feats] = answer
        return answer

    def _predict(self, feats: tuple) -> tuple[tuple, str]:
        for rule in self.extra_rules:
            if all(feats[FEATURES.index(name)] == value for name, value in rule["when"].items()):
                return rule["effect"], "rule"
        node = self.tree
        if node is None:
            return BLOCKED, "guess"
        how = "rule"
        while isinstance(node, Node):
            value = feats[node.feature]
            if value in node.children:
                node = node.children[value]
                continue
            if node.feature in GROUND_FEATURES and value not in self.floors:
                return BLOCKED, "guess"     # a tile never walked on: presumed to block
            return node.default, "guess"
        for f in ALWAYS:  # a near value this rule's moves never had: the rule is only a guess here
            if node.met and feats[f] not in node.met.get(f, ()):
                if f in GROUND_FEATURES and feats[f] not in self.floors:
                    return BLOCKED, "guess"
                return node.label, "guess"
        if node.conflict:
            how = "conflict"
        return node.label, how

    def step(self, state: tuple, shape: Shape, action: str) -> tuple[tuple | None, str]:
        """The state after ``action``; (None, why) when the model cannot say."""
        d = self.directions.get(action)
        if d is None:
            if action in self.noop_actions:
                return state, "rule"
            return None, "unknown action"
        p = agent_index(state)
        if p is None:
            return None, "no agent"
        how = "rule"
        for _ in range(MAX_REPEAT if self.repeat else 1):
            feats = self.features(state, shape, p, d, action)
            effect, why = self.predict_effect(feats)
            if why != "rule":
                how = why
            if effect == BLOCKED:
                break
            nxt = self.apply(state, shape, p, d, effect)
            if nxt is None:
                break
            moved = agent_index(nxt)
            state = nxt
            if moved is None or moved == p:
                break
            p = moved
        return state, how

    def render(self, state: tuple, shape: Shape) -> list[list[int | None]]:
        """The tiles a state shows; None where the appearance table does not know the picture."""
        rows = []
        for r in range(shape.h):
            row = []
            for c in range(shape.w):
                mover, floor = state[shape.index(r, c)]
                row.append(floor if mover is None else self.show.get((mover, floor)))
            rows.append(row)
        return rows

    def mismatch(self, state: tuple, shape: Shape, board: Board) -> list[tuple[int, int, int | None, int]]:
        """(row, column, predicted, seen) where a predicted state and a board differ (known cells only)."""
        shown = self.render(state, shape)
        seen = self.vboard(board)
        return [(r, c, shown[r][c], seen[r][c]) for r in range(shape.h) for c in range(shape.w)
                if shown[r][c] is not None and shown[r][c] != seen[r][c]]

    # -- reports ------------------------------------------------------------------------------
    def unexplained(self) -> list[dict]:
        return [s for s in self.statuses if s.get("kind") == "unexplained"]

    def conflicts(self) -> list[dict]:
        out = []
        for path, leaf in self._leaves(self.tree, []):
            if isinstance(leaf, Leaf) and leaf.conflict:
                out.append({"when": dict(path), "effects": {effect_text(k): n for k, n in leaf.counts.items()},
                            "moves": leaf.examples[:6]})
        return out

    def _leaves(self, node, path):
        if node is None:
            return
        if isinstance(node, Leaf):
            yield path, node
            return
        for value, child in sorted(node.children.items(), key=lambda kv: str(kv[0])):
            yield from self._leaves(child, path + [(FEATURES[node.feature], value)])

    def rules(self) -> list[dict]:
        """The tree's leaves as rules in the rule language (JSON-ready)."""
        out = [{"when": dict(rule["when"]), "then": effect_json(rule["effect"]), "source": rule.get("source", "outside")}
               for rule in self.extra_rules]
        for path, leaf in self._leaves(self.tree, []):
            out.append({"when": {name: value for name, value in path}, "then": effect_json(leaf.label),
                        "seen": sum(leaf.counts.values()), **({"conflict": True} if leaf.conflict else {})})
        return out

    def legend(self) -> dict:
        kinds: dict[str, list[int]] = defaultdict(list)
        for tile, mover in sorted(self.mover_of.items()):
            kinds[mover].append(tile)
        return {"agent": sorted(kinds.get(AGENT, [])),
                "movers": {name: tiles for name, tiles in sorted(kinds.items()) if name != AGENT},
                "floors": sorted(self.floors),
                "pictures": {f"{m} on {g}": t for (m, g), t in sorted(self.show.items(), key=lambda kv: str(kv[0]))},
                "animated": self.animated, "directions": {a: list(d) for a, d in sorted(self.directions.items())},
                "repeat": self.repeat, "undo": sorted(self.undo_actions), "nothing": sorted(self.noop_actions),
                "untested": sorted(self.ambiguous)}


def effect_text(effect: tuple) -> str:
    moves, grounds = effect
    if not moves and not grounds:
        return "nothing changes"
    parts = [f"{a}->{'gone' if b is None else b}" for a, b in moves]
    parts += [f"floor {k} becomes {g}" for k, g in grounds]
    return ", ".join(parts)


def effect_json(effect: tuple) -> dict:
    moves, grounds = effect
    return {"moves": [[a, b] for a, b in moves], "floors": {str(k): g for k, g in grounds}}


def effect_from_json(data: dict) -> tuple:
    moves = tuple((int(a), None if b is None else int(b)) for a, b in data.get("moves") or [])
    floors = tuple(sorted((int(k), int(g)) for k, g in (data.get("floors") or {}).items()))
    return (tuple(sorted(moves, key=lambda m: m[0])), floors)

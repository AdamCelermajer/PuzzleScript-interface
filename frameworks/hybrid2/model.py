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
BLOCKED = ((), (), ())   # the effect "nothing changes": (moves, floors, spawns)
FEATURES = ("g0", "m1", "g1", "m2", "g2", "m3", "g3", "mb", "gb", "mb2", "gb2", "act")
GROUND_FEATURES = {0, 2, 4, 6, 8, 10}   # indices of floor features
ACT = 11
WINDOW = 3                        # cells ahead of the agent that the features look at
BACK = 2                          # cells behind the agent an effect may change (pull, repel)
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


# Near before far: the mover ahead, the agent's floor, the floor ahead, the cells beyond and behind;
# the action last. Two trees are learned. The specific one (as in hybrid) always splits on m1, g0, g1
# (ALWAYS) and then on the first feature in this order that separates the effects; the general one splits
# by information gain. A prediction is the specific tree's rule when its leaf's examples had the query's
# value of every feature the specific tree splits on somewhere; otherwise it is a guess, and the general
# tree's effect is used (25 Nov: the specific tree alone said a crate behind the agent stays put when the agent stands
# on a target, from three examples, and hid okosban's plans).
ORDER = (1, 0, 2, 3, 4, 7, 8, 9, 10, 5, 6, ACT)
ALWAYS = (1, 0, 2)   # m1, g0, g1


def build_tree(rows: list[tuple[tuple, tuple, int]], features: Iterable[int], depth: int = 0,
               split: str = "near") -> Leaf | Node:
    """A decision tree over (features, effect, move index) rows. ``split``: "near" (the first feature in
    ``ORDER`` with any information gain) or "gain" (the feature with the most, ID3). Either way the
    action is used only when no other feature separates the rows (the directions share their rules
    unless the data says otherwise)."""
    counts = Counter(label for _, label, _ in rows)
    majority = max(sorted(counts, key=str), key=lambda label: counts[label])

    def leaf() -> Leaf:
        return Leaf(majority, counts, [i for _, _, i in rows], {f: {x[f] for x, _, _ in rows} for f in range(len(FEATURES))})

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
        self.show: dict[tuple[str, int], int] = {}   # (mover, floor) -> tile (the most common picture)
        self.show_sets: dict[tuple[str, int], set] = defaultdict(set)   # (mover, floor) -> every picture seen
        self.show_n: Counter = Counter()
        self.repeat = False
        self.undo_actions: set[str] = set()
        self.noop_actions: set[str] = set()
        self.reset_ok = 0
        self.statuses: list[dict] = []               # one per recorded move: how it was explained
        self.examples: list[tuple[tuple, tuple, int]] = []
        self.tree: Leaf | Node | None = None
        self.general: Leaf | Node | None = None      # the tree split by information gain
        self.relevant: set[int] = set()              # features the specific tree splits on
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
        model.general = build_tree(rows, range(len(FEATURES)), split="gain") if rows else None
        model.relevant = split_features(model.tree)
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
        """The agent is followed by its cell, not by one tile number. Its first picture is the one-cell
        tile whose moves agree best with the actions (each action one way); its other pictures are found
        where that cell's picture changes: a move after which no known picture is on the board, and one
        changed cell next to (or at) the agent's cell shows a tile that is on the board once and was not
        on it before. A picture never shares a board with another of the agent's pictures."""
        effective = list(self._effective())
        by_tile: dict[int, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
        for move in effective:
            before, after = ids_at(move.before), ids_at(move.after)
            for tile, cells in before.items():
                if len(cells) == 1 and len(after.get(tile, ())) == 1 and after[tile][0] != cells[0]:
                    (r0, c0), (r1, c1) = cells[0], after[tile][0]
                    if (r0 == r1) != (c0 == c1):
                        by_tile[tile][move.action][((r1 > r0) - (r1 < r0), (c1 > c0) - (c1 < c0))] += 1
        if not by_tile:
            return
        score = lambda t: sum(c.most_common(1)[0][1] for c in by_tile[t].values())  # noqa: E731
        core = max(sorted(by_tile), key=score)
        agent = {core}
        # Other one-cell tiles that move the same way under the same actions (the agent on another level,
        # or in another picture) are its pictures too, if they never share a board with one.
        ways = {a: c.most_common(1)[0][0] for a, c in by_tile[core].items()}
        for tile in sorted(by_tile, key=lambda t: -score(t)):
            if tile in agent:
                continue
            agree = sum(n for a, c in by_tile[tile].items() for d, n in c.items() if ways.get(a) == d)
            total = sum(n for c in by_tile[tile].values() for n in c.values())
            if total and agree >= 0.8 * total and not self._shares_board(tile, agent):
                agent.add(tile)
                for a, c in by_tile[tile].items():
                    ways.setdefault(a, c.most_common(1)[0][0])
        for _ in range(8):
            grown = False
            for move in effective:
                b = [(r, c) for r, row in enumerate(move.before) for c, x in enumerate(row) if x in agent]
                a = [(r, c) for r, row in enumerate(move.after) for c, x in enumerate(row) if x in agent]
                new = None
                if len(b) == 1 and not a:
                    new = self._follow(move, b[0], move.after, move.before)
                elif len(a) == 1 and not b:
                    new = self._follow(move, a[0], move.before, move.after)
                if new is not None and new not in agent and not self._shares_board(new, agent):
                    agent.add(new)
                    grown = True
            if not grown:
                break
        hits, tries = self._undo_hits()
        votes: dict[str, Counter] = defaultdict(Counter)
        for move in effective:
            p, q = self._cell_of(move.before, agent), self._cell_of(move.after, agent)
            if p is not None and q is not None and p != q:
                (r0, c0), (r1, c1) = p, q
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
        self.agent_ids = agent

    @staticmethod
    def _cell_of(board: Board, tiles: set) -> tuple[int, int] | None:
        cells = [(r, c) for r, row in enumerate(board) for c, x in enumerate(row) if x in tiles]
        return cells[0] if len(cells) == 1 else None

    @staticmethod
    def _follow(move: "Move", p: tuple[int, int], board: Board, other: Board) -> int | None:
        """The agent's new picture on ``board`` (the side where no known picture is), from its cell ``p`` on
        ``other``: the one changed cell at or next to ``p`` whose tile is on ``board`` once and is not on
        ``other`` outside the changed cells. None when there is not exactly one such cell."""
        diff = set(changed(move.before, move.after))
        counts = Counter(x for row in board for x in row)
        elsewhere = {other[r][c] for r, row in enumerate(other) for c in range(len(row)) if (r, c) not in diff}
        found = []
        for (r, c) in diff:
            if abs(r - p[0]) + abs(c - p[1]) > 1:
                continue
            tile = board[r][c]
            if counts[tile] == 1 and tile not in elsewhere:
                found.append(tile)
        return found[0] if len(found) == 1 else None

    def _shares_board(self, tile: int, agent: set) -> bool:
        """Whether ``tile`` is ever on a board together with one of ``agent``'s pictures, or twice."""
        tiles = agent | {tile}
        for move in self.moves:
            for board in (move.before, move.after):
                n = sum(1 for row in board for x in row if x in tiles)
                if n > 1 and any(x == tile for row in board for x in row):
                    return True
        return False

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

    @staticmethod
    def behind(board: Board, p: tuple[int, int], d: tuple[int, int]) -> list[tuple[int, int]]:
        """The cells 1..BACK behind ``p`` (against ``d``) that are on the board, nearest first."""
        h, w = len(board), len(board[0])
        out = []
        for k in range(1, BACK + 1):
            r, c = p[0] - k * d[0], p[1] - k * d[1]
            if not (0 <= r < h and 0 <= c < w):
                break
            out.append((r, c))
        return out

    def _animation(self, same_tiles: list[list[int]]) -> None:
        pairs: Counter = Counter()
        for move in self._effective():
            d = self.directions.get(move.action)
            p = self.agent_cell(move.before)
            if d is None or p is None:
                continue
            line = set(self.ray(move.before, p, d)) | set(self.behind(move.before, p, d))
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
        """Floors, movers and the appearance table, from the moves where the agent went along its line.
        Cells that changed off the line (and the BACK cells behind the agent) are left out here."""
        agent = {self.v(t) for t in self.agent_ids}
        self.agent_ids = self.agent_ids | agent
        movers = UnionFind()
        floors: set[int] = set()
        seen: Counter = Counter()          # (who, floor under, picture) -> times
        repeat = False
        for move in self._effective():
            d = self.directions.get(move.action)
            before, after = self.vboard(move.before), self.vboard(move.after)
            p = self.agent_cell(before)
            q = self.agent_cell(after)
            if d is None or p is None or q is None or p == q:
                continue
            line = self.ray(before, p, d)
            if q not in line:
                continue
            diff = set(changed(before, after))
            kq = line.index(q)
            if kq > 1:
                repeat = True
            at = lambda board, cell: board[cell[0]][cell[1]]  # noqa: E731
            # Read from the shape of the change alone: cells ahead of where the agent stopped that changed
            # are where pushed things ended; cells it passed that changed are where they started (and the
            # cell it stopped on, when more things ended than started before it).
            ends = [c for c in line[kq + 1:] if c in diff]
            starts = [c for c in line[1:kq] if c in diff]
            if len(ends) > len(starts):
                starts.append(q)
            # Behind the agent: both cells changed = a thing moved away (repelled); only the next one, and
            # the agent's old cell now shows that thing's picture = it followed (pulled).
            back = self.behind(before, p, d)
            b1 = back[0] if back and back[0] in diff else None
            b2 = back[1] if len(back) > 1 and back[1] in diff else None
            pulled = False
            if b1 is not None and b2 is not None:
                movers.union(at(before, b1), at(after, b2))
                floors.add(at(after, b1))
                floors.add(at(before, b2))
                seen[(at(after, b2), at(before, b2), at(after, b2))] += 1
            elif b1 is not None and kq == 1 and at(after, p) == at(before, b1):
                movers.union(at(before, b1), at(after, p))
                floors.add(at(after, b1))
                pulled = True
            if not pulled:
                floors.add(at(after, p))                      # uncovered when the agent left
            for cell in line[1:kq]:
                floors.add(at(after, cell))                   # passed over (or uncovered by a pushed thing)
            if q not in starts:
                landed = at(before, q)
                floors.add(landed)
                seen[(AGENT, landed, at(after, q))] += 1
            for start, end in zip(starts, ends):
                tile_from, tile_to, under = at(before, start), at(after, end), at(before, end)
                movers.union(tile_from, tile_to)
                floors.add(under)
                seen[(tile_to, under, tile_to)] += 1         # the mover's type is set below
        self.repeat = repeat
        groups = movers.groups()
        self.mover_of = {tile: AGENT for tile in agent}
        for rep, members in groups.items():
            name = f"M{rep}"
            for tile in members:
                if tile not in agent:
                    self.mover_of[tile] = name
        self.floors = {f for f in floors if f not in self.mover_of}
        best: dict[tuple, Counter] = defaultdict(Counter)
        for (who, under, tile), n in seen.items():
            mover = AGENT if who == AGENT else self.mover_of.get(who)
            if mover is not None and under in self.floors:
                best[(mover, under)][tile] += n
                self.show_sets[(mover, under)].add(tile)
                self.show_n[(mover, under)] += n
        for slot, counter in best.items():
            self.show[slot] = max(sorted(counter), key=lambda t: counter[t])

    def kind(self, tile: int) -> str | None:
        return self.mover_of.get(self.v(tile))

    def under_guess(self, mover: str, tile: int) -> Any:
        """The floor under a mover shown as ``tile``, when nothing is remembered: the floor most often
        seen with that picture; UNKNOWN if none."""
        options = [(self.show_n[(m, g)], str(g), g) for (m, g), tiles in self.show_sets.items()
                   if m == mover and tile in tiles]
        return max(options)[2] if options else UNKNOWN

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
            # The agent's picture may show its facing as well as its floor, so a remembered floor stands;
            # another mover shown in a picture never seen on the remembered floor is re-read from it.
            if under == UNKNOWN or (mover != AGENT and under in self.floors and self.show_sets.get((mover, under))
                                    and tile not in self.show_sets[(mover, under)]):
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
        for k in range(1, BACK + 1):
            rr, cc = r - k * d[0], c - k * d[1]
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
        mb = features[7]
        near = (g0, m1, g1, m2, g2) if m1 not in (NOTHING, EDGE) else (g0, m1, g1)
        return near + (mb,) if mb not in (NOTHING, EDGE) else near

    def apply(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], effect: tuple) -> tuple | None:
        """The state after one effect at agent index ``p``; None when the effect cannot happen here."""
        moves, grounds, spawns = effect
        if not moves and not grounds and not spawns:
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
        for k, mover in spawns:
            index = at(k)
            if index is None or cells[index][0] is not None:
                return None
            cells[index] = (mover, cells[index][1])
        return tuple(cells)

    def _target(self, state: tuple, board: Board) -> tuple:
        """What ``board`` says about the cells, using the floors remembered in ``state``."""
        return self.advance(state, board)

    def _explain_single(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], target: tuple,
                        cells: list[tuple[int, int]]) -> tuple | None:
        """The effect that turns ``state`` into ``target`` on ``cells`` ((offset, index) pairs: the BACK cells
        behind the agent, its cell and the cells ahead), or None if no effect of the language does."""
        diff = [k for k, index in cells if state[index] != target[index]]
        if not diff:
            return BLOCKED
        before = defaultdict(list)
        after = defaultdict(list)
        for k, index in cells:
            if state[index][0] is not None:
                before[state[index][0]].append(k)
            if target[index][0] is not None:
                after[target[index][0]].append(k)
        moves = []
        spawns = []
        for mover in sorted(set(before) | set(after)):
            b, a = before.get(mover, []), after.get(mover, [])
            if len(a) > len(b):
                # things that appeared: where none was before, nearest the agent's old cell first
                if mover == AGENT:
                    return None
                new = sorted((k for k in a if k not in b), key=lambda k: (abs(k), k))[:len(a) - len(b)]
                if len(new) < len(a) - len(b):
                    return None
                spawns += [(k, mover) for k in new]
                a = [k for k in a if k not in new]
            vanish = len(b) - len(a)
            # the movers that vanished: the ones furthest ahead (a pushed thing that fell into something)
            kept = b[:len(b) - vanish] if vanish else b
            for src, dst in zip(kept, a):
                if src != dst:
                    moves.append((src, dst))
            for src in b[len(b) - vanish:] if vanish else []:
                moves.append((src, None))
        grounds = []
        for k, index in cells:
            g0, g1 = state[index][1], target[index][1]
            if g0 != g1 and g0 != UNKNOWN and g1 != UNKNOWN:
                grounds.append((k, g1))
        effect = (tuple(sorted(moves, key=lambda m: m[0])), tuple(grounds), tuple(sorted(spawns)))
        result = self.apply(state, shape, p, d, effect)
        if result is None:
            return None
        return effect

    def _generic(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], target: tuple) -> list[tuple]:
        """One-cell effects a repeated move is explained with (sliding): step, push one, push two,
        push into something that swallows the pushed thing (its floor changes to what the board shows)."""
        r, c = divmod(p, shape.w)
        out = [((0, 1),), ((0, 1), (1, 2)), ((0, 1), (1, 2), (2, 3))]
        effects = [(m, (), ()) for m in out]
        rr, cc = r + 2 * d[0], c + 2 * d[1]
        if shape.inside(rr, cc):
            index = shape.index(rr, cc)
            floor = target[index][1]
            if floor != state[index][1] and floor != UNKNOWN:
                effects.append((((0, 1), (1, None)), ((2, floor),), ()))
        effects.append((((0, 1), (1, None)), (), ()))
        return effects

    def _decompose(self, state: tuple, shape: Shape, p: int, d: tuple[int, int], target: tuple,
                   line: list[int], action: str) -> list[tuple[tuple, tuple]] | None:
        """A repeated move as one-cell steps: [(features, effect)], ending with a blocked step. Cells off
        the line are not looked at (the caller records them)."""
        line_set = set(line)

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
        back = [shape.index(rr, cc) for rr, cc in self.behind(after, (r, c), d)]
        near = set(line) | set(back)
        # Cells that changed off the line are masked: the move is still learned from its line, and the
        # status says which cells the language left out ("partial").
        off = [i for i in range(len(state)) if state[i] != target[i] and i not in near]
        extra = {"off": [list(divmod(i, shape.w)) for i in off[:6]], "kind": "partial"} if off else {}
        if self.repeat:
            steps = self._decompose(state, shape, p, d, target, line, move.action)
            if steps is None:
                return {"kind": "unexplained", "why": "no chain of one-cell steps explains this move"}
            for feats, effect in steps:
                self.examples.append((feats, effect, move.i))
                self.tried.add(self.novelty(feats))
            return {"kind": "move", "steps": len(steps), "effect": effect_text(steps[0][1]), **extra}
        cells = [(-k, index) for k, index in enumerate(back, start=1)][::-1] + list(enumerate(line))
        effect = self._explain_single(state, shape, p, d, target, cells)
        feats = self.features(state, shape, p, d, move.action)
        if effect is None:
            return {"kind": "unexplained", "why": "something appeared on the agent's line"}
        self.examples.append((feats, effect, move.i))
        self.tried.add(self.novelty(feats))
        return {"kind": "move", "effect": effect_text(effect), **extra}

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
            return self._general(feats), "guess"
        for f in sorted(self.relevant | set(ALWAYS)):  # a value this rule's moves never had: only a guess here
            if f != ACT and node.met and feats[f] not in node.met.get(f, ()):
                if f in ALWAYS and f in GROUND_FEATURES and feats[f] not in self.floors:
                    return BLOCKED, "guess"
                return self._general(feats), "guess"
        if node.conflict:
            how = "conflict"
        return node.label, how

    def _general(self, feats: tuple) -> tuple:
        """The general tree's effect for ``feats`` (an unseen value takes the node's majority)."""
        node = self.general
        while isinstance(node, Node):
            value = feats[node.feature]
            if value not in node.children:
                if node.feature in GROUND_FEATURES and value not in self.floors:
                    return BLOCKED
                return node.default
            node = node.children[value]
        return node.label if node is not None else BLOCKED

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

    def mismatch(self, state: tuple, shape: Shape, board: Board,
                 cells: set | None = None) -> list[tuple[int, int, int | None, int]]:
        """(row, column, predicted, seen) where a predicted state and a board differ (known cells only;
        only ``cells`` (row, column) when given). Any two of the agent's pictures count as equal."""
        shown = self.render(state, shape)
        seen = self.vboard(board)
        agent = self.agent_ids
        return [(r, c, shown[r][c], seen[r][c]) for r in range(shape.h) for c in range(shape.w)
                if (cells is None or (r, c) in cells) and shown[r][c] is not None and shown[r][c] != seen[r][c]
                and not (shown[r][c] in agent and seen[r][c] in agent)]

    def near_cells(self, state: tuple, shape: Shape, action: str) -> set | None:
        """The cells a move of ``action`` may change in the language: the agent's line and BACK cells
        behind it (None when the action has no direction or there is no agent)."""
        d = self.directions.get(action)
        p = agent_index(state)
        if d is None or p is None:
            return None
        r, c = divmod(p, shape.w)
        board_like = [[0] * shape.w for _ in range(shape.h)]
        return set(self.ray(board_like, (r, c), d)) | set(self.behind(board_like, (r, c), d))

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


def split_features(node) -> set[int]:
    if not isinstance(node, Node):
        return set()
    out = {node.feature}
    for child in node.children.values():
        out |= split_features(child)
    return out


def effect_text(effect: tuple) -> str:
    moves, grounds, spawns = effect
    if not moves and not grounds and not spawns:
        return "nothing changes"
    parts = [f"{a}->{'gone' if b is None else b}" for a, b in moves]
    parts += [f"floor {k} becomes {g}" for k, g in grounds]
    parts += [f"{m} appears at {k}" for k, m in spawns]
    return ", ".join(parts)


def effect_json(effect: tuple) -> dict:
    moves, grounds, spawns = effect
    out = {"moves": [[a, b] for a, b in moves], "floors": {str(k): g for k, g in grounds}}
    if spawns:
        out["appear"] = {str(k): m for k, m in spawns}
    return out


def effect_from_json(data: dict) -> tuple:
    moves = tuple((int(a), None if b is None else int(b)) for a, b in data.get("moves") or [])
    floors = tuple(sorted((int(k), int(g)) for k, g in (data.get("floors") or {}).items()))
    spawns = tuple(sorted((int(k), str(m)) for k, m in (data.get("appear") or {}).items()))
    return (tuple(sorted(moves, key=lambda m: m[0])), floors, spawns)

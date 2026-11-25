"""Search on the world model: a plan to a goal, or the way to the nearest window never tried.

Both are breadth-first searches over abstract states with the model's ``step`` (shortest first, no
depth limit, stopped at ``max_states`` states or ``seconds``). Predicted steps the model only guessed
are allowed: the controller plays a plan move by move and stops at the first board the model did not
predict.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from frameworks.hybrid2.model import Model, Shape, agent_index


@dataclass
class Plan:
    found: bool
    actions: list[str] = field(default_factory=list)
    states: list[tuple] = field(default_factory=list)   # predicted state after each action
    explored: int = 0
    limit: str = ""        # why the search stopped early ("" = it searched everything it could reach)
    seconds: float = 0.0
    note: str = ""
    reached: set = field(default_factory=set)            # explore: every state searched (when nothing was found)


def _path(parents: dict, end: tuple) -> tuple[list[str], list[tuple]]:
    actions, states = [], []
    cursor = end
    while parents[cursor] is not None:
        previous, action = parents[cursor]
        actions.append(action)
        states.append(cursor)
        cursor = previous
    return actions[::-1], states[::-1]


def search(model: Model, start: tuple, shape: Shape, actions: list[str], done, *, max_states: int = 200_000,
           seconds: float = 20.0, strict: bool = False) -> Plan:
    """Shortest action sequence from ``start`` to a state where ``done(state)`` is true. ``strict``: use
    only steps a rule covers (no guess, no conflict)."""
    began = time.monotonic()
    if done(start):
        return Plan(True, [], [], 1, "", 0.0, "already true")
    parents: dict = {start: None}
    queue = deque([start])
    limit = ""
    while queue:
        if len(parents) >= max_states:
            limit = f"stopped at {max_states:,} states"
            break
        if time.monotonic() - began > seconds:
            limit = f"stopped after {seconds:g} s"
            break
        state = queue.popleft()
        for action in actions:
            nxt, how = model.step(state, shape, action)
            if nxt is None or nxt == state or nxt in parents or (strict and how != "rule"):
                continue
            parents[nxt] = (state, action)
            if done(nxt):
                path, states = _path(parents, nxt)
                return Plan(True, path, states, len(parents), "", time.monotonic() - began)
            queue.append(nxt)
    return Plan(False, [], [], len(parents), limit, time.monotonic() - began)


def explore(model: Model, start: tuple, shape: Shape, actions: list[str], *, max_states: int = 50_000,
            seconds: float = 10.0) -> Plan:
    """The shortest way to a state where a move action meets a window never tried; the last action of
    the plan is that move (its result is not predicted)."""
    began = time.monotonic()
    tried = model.tried
    moves = [a for a in actions if a in model.directions]

    def fresh(state: tuple) -> str | None:
        p = agent_index(state)
        if p is None:
            return None
        for action in moves:
            if model.novelty(model.features(state, shape, p, model.directions[action], action)) not in tried:
                return action
        return None

    parents: dict = {start: None}
    queue = deque([start])
    limit = ""
    while queue:
        if len(parents) >= max_states:
            limit = f"stopped at {max_states:,} states"
            break
        if time.monotonic() - began > seconds:
            limit = f"stopped after {seconds:g} s"
            break
        state = queue.popleft()
        action = fresh(state)
        if action is not None:
            path, states = _path(parents, state)
            return Plan(True, path + [action], states, len(parents), "", time.monotonic() - began)
        for move in moves:
            nxt, _ = model.step(state, shape, move)
            if nxt is None or nxt == state or nxt in parents:
                continue
            parents[nxt] = (state, move)
            queue.append(nxt)
    return Plan(False, [], [], len(parents), limit, time.monotonic() - began, reached=set(parents))


def weighted(model: Model, start: tuple, shape: Shape, actions: list[str], done, *, guess_cost: int = 4,
             max_states: int = 200_000, seconds: float = 20.0, avoid: set | None = None, h=None,
             weight: float = 2.0, strict: bool = False) -> Plan:
    """Cheapest plan when a step the model only guessed costs ``guess_cost`` and a step a rule covers
    costs 1: known ways first, a guess where it saves enough. ``avoid``: (state, action) pairs not to use
    (they surprised the controller twice). ``h``: an estimate of the moves still needed (best-first with
    ``weight``; the plan is then not always the shortest). ``strict``: rule-covered steps only."""
    import heapq

    began = time.monotonic()
    if done(start):
        return Plan(True, [], [], 1, "", 0.0, "already true")
    avoid = avoid or set()
    parents: dict = {start: None}
    cost = {start: 0}
    estimate = (lambda state: weight * h(state)) if h is not None else (lambda state: 0)
    heap = [(estimate(start), 0, 0, start)]
    counter = 1
    limit = ""
    closed: set = set()
    while heap:
        if len(parents) >= max_states:
            limit = f"stopped at {max_states:,} states"
            break
        if time.monotonic() - began > seconds:
            limit = f"stopped after {seconds:g} s"
            break
        _, spent, _, state = heapq.heappop(heap)
        if state in closed:
            continue
        closed.add(state)
        if done(state):
            path, states = _path(parents, state)
            return Plan(True, path, states, len(parents), "", time.monotonic() - began)
        for action in actions:
            if (state, action) in avoid:
                continue
            nxt, how = model.step(state, shape, action)
            if nxt is None or nxt == state or (strict and how != "rule"):
                continue
            total = spent + (1 if how == "rule" else guess_cost)
            if nxt not in cost or total < cost[nxt]:
                cost[nxt] = total
                parents[nxt] = (state, action)
                heapq.heappush(heap, (total + estimate(nxt), total, counter, nxt))
                counter += 1
    return Plan(False, [], [], len(parents), limit, time.monotonic() - began)

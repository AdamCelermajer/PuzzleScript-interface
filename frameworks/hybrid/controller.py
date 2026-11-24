"""The hybrid loop: a deterministic controller plays and learns; Qwen answers two small questions.

Each turn of the loop, the controller refits the world model on every recorded move (model.py), then:

1. tries each game action it has never tried, once;
2. if it has no goal that applies to this board, asks Qwen for goal candidates (qwen.py), or, when Qwen
   gives none it can use, takes goals made by code (goals.fallback);
3. with a goal, plans: first only with steps a rule covers, then letting guessed steps cost more
   (planner.py); plays the plan and stops at the first board the model did not predict. A plan that
   ends without the level ending refutes the goal;
4. without a plan, walks to the nearest window never tried and tries it (exploration);
5. with nothing left to try here, plans or explores from the level's first board and plays RESET;
   failing that, marks the goal "no plan" and takes the next one.

Recorded moves the rule language cannot explain trigger a surprise question (rate-limited); a
hypothesis is kept only if a refit with it explains more moves and loses none.

Every Qwen reply is one line of replies.jsonl (the lean shape, plus ``purpose``); a reply over the 15k
thinking limit is logged and dropped, and the run goes on. Every controller decision is one line of
hybrid_log.jsonl. Nothing here knows any game.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from frameworks.baseline.prompt import available
from frameworks.hybrid import goals as goal_language
from frameworks.hybrid import planner, qwen
from frameworks.hybrid.model import Model, Move, Shape, agent_index, changed, key
from game.grid import last_grid

STUCK_LIMIT = 30          # loop turns in a row without a move before the run ends


class Controller:
    def __init__(self, server, session, workspace: Path, output: Path, *, max_calls: int = 40,
                 max_cost: float = 0.7, goal_calls_per_level: int = 3, surprise_calls: int = 4,
                 surprise_every: int = 30, plan_states: int = 200_000, plan_seconds: float = 20.0,
                 picture: bool = True, use_qwen: bool = True) -> None:
        self.server, self.session = server, session
        self.workspace, self.output = workspace, output
        self.max_calls, self.max_cost = max_calls, max_cost
        self.goal_calls_per_level, self.surprise_calls, self.surprise_every = goal_calls_per_level, surprise_calls, surprise_every
        self.plan_states, self.plan_seconds = plan_states, plan_seconds
        self.picture, self.use_qwen = picture, use_qwen
        self.moves: list[Move] = []
        self.model = Model.fit([])
        self.goals: list[goal_language.Goal] = []
        self.same_tiles: list[list[int]] = []
        self.extra_rules: list[dict] = []
        self.shown_unexplained: set[int] = set()
        self.calls = 0
        self.cost = 0.0
        self.goal_calls: dict[int, int] = {}
        self.surprises_asked = 0
        self.last_surprise_move = -10_000
        self.no_plan: dict[int, set[str]] = {}       # level -> goals with no plan there
        self.surprised: dict[tuple, int] = {}        # (state, action) -> surprises
        self.avoid: set = set()
        self.reset_tried: set = set()                # (level, board) where a RESET was played for lack of a plan
        self.counts = {"try": 0, "test": 0, "plan": 0, "explore": 0, "reset": 0, "surprises": 0}
        self.tests: dict[str, int] = {}              # action -> undo-or-move tests played
        self.level_moves: dict[int, int] = {}
        self.log = output / "hybrid_log.jsonl"
        self.replies_log = output / "replies.jsonl"
        self.reason = ""

    # -- the game ---------------------------------------------------------------------------
    @property
    def board(self) -> list[list[int]]:
        return last_grid(self.server.frame.frame)

    @property
    def level(self) -> int:
        return int(self.server.frame.levels_completed)

    def game_actions(self) -> list[str]:
        return [a for a in available(self.server.frame) if a != "RESET"]

    def move_actions(self) -> list[str]:
        """Actions the planner may use: move actions the model is sure of (not the untested ones)."""
        return [a for a in sorted(self.model.directions) if a not in self.model.ambiguous]

    def note(self, kind: str, **fields: Any) -> None:
        line = {"t": round(time.time(), 1), "move": len(self.server.actions), "level": self.level + 1, "kind": kind, **fields}
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(line, default=str) + "\n")

    def play(self, action: str, why: str) -> Move | None:
        before, level = self.board, self.level
        ok, text = self.server.handle("do", action)
        if not ok:
            self.note("refused", action=action, text=text.splitlines()[0] if text else "")
            return None
        after = self.board
        move = Move(len(self.server.actions), action, before, after, level, self.level > level)
        self.moves.append(move)
        self.counts[why] = self.counts.get(why, 0) + 1
        self.level_moves[level + 1] = self.level_moves.get(level + 1, 0) + 1
        return move

    # -- the model --------------------------------------------------------------------------
    def refit(self) -> None:
        self.model = Model.fit(self.moves, self.extra_rules, self.same_tiles)
        checker = goal_language.Checker(self.model)
        for goal in self.goals:
            if goal.status in ("open", "no_plan"):
                why = checker.refuted(goal)
                if why:
                    goal.status, goal.why = "refuted", why
                    self.note("goal_refuted", goal=goal.text(), why=why)

    def state(self) -> tuple[tuple, Shape]:
        board = self.board
        shape = Shape(len(board), len(board[0]))
        model = self.model
        last = self.moves[-1] if self.moves else None
        if (model.current is not None and last is not None and not last.level_up and last.after == board
                and len(model.current) == shape.h * shape.w):
            return model.current, shape
        return model.initial(board), shape

    def level_start(self) -> tuple[tuple, Shape] | None:
        model = self.model
        if model.level_start is None or model.level_start_board is None:
            return None
        board = model.level_start_board
        last = self.moves[-1] if self.moves else None
        if last is None or last.level_up or last.level != self.level:
            return None
        return model.level_start, Shape(len(board), len(board[0]))

    # -- goals ------------------------------------------------------------------------------
    def active_goal(self, state: tuple) -> goal_language.Goal | None:
        checker = goal_language.Checker(self.model)
        blocked = self.no_plan.get(self.level, set())
        ranked = sorted(self.goals, key=lambda g: (g.status != "confirmed", g.source != "qwen"))
        for goal in ranked:
            if goal.status in ("confirmed", "open") and goal.text() not in blocked and checker.applies(goal, state):
                return goal
        return None

    def budget_left(self) -> bool:
        return self.use_qwen and self.calls < self.max_calls and self.cost < self.max_cost

    def ask(self, purpose: str, user: str) -> tuple[str, dict]:
        """One Qwen call; returns (answer text, record). A reply over the thinking limit comes back empty."""
        self.session.system_prompt = qwen.SYSTEM
        pictures = [self.workspace / "frame.png"] if self.picture and (self.workspace / "frame.png").is_file() else []
        result = self.session.turn(user, pictures)
        record = dict(self.session.replies[-1]) if getattr(self.session, "replies", None) else {}
        self.calls += 1
        self.cost += float(record.get("cost_usd") or 0)
        dropped = ""
        if record.get("thinking_fail"):
            dropped = f"thinking over the limit ({record.get('thinking_tokens', 0):,} tokens): answer dropped"
        elif result.timed_out:
            dropped = result.error or "wall-clock limit"
        elif result.error:
            dropped = result.error
        record.update({"reply": self.calls, "purpose": purpose, "level": self.level, "moves_total": len(self.server.actions),
                       "dropped": dropped or None, "answer": (result.text or "")[:2000]})
        with self.replies_log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, default=str) + "\n")
        self.note("qwen", purpose=purpose, call=self.calls, thinking=record.get("thinking_tokens"),
                  dropped=dropped or None, cost=record.get("cost_usd"))
        return ("" if dropped else (result.text or "")), record

    def ask_goal(self, state: tuple) -> bool:
        """Ask Qwen for goals (or make them by code); True if a new goal was added."""
        level = self.level
        asked = self.goal_calls.get(level, 0)
        known = {g.text() for g in self.goals}
        added: list[goal_language.Goal] = []
        why = ""
        if self.budget_left() and asked < self.goal_calls_per_level and not self.server.out_of_time:
            self.goal_calls[level] = asked + 1
            frame = self.server.frame
            prompt = qwen.goal_prompt(self.model, self.board, level + 1, frame.win_levels, len(self.server.actions),
                                      [g.text() for g in self.goals if g.status == "confirmed"],
                                      [f"{g.text()} ({g.why})" for g in self.goals if g.status == "refuted"],
                                      sorted(self.no_plan.get(level, set())))
            text, record = self.ask("goal", prompt)
            candidates, why = qwen.parse_goals(text) if text else ([], record.get("dropped") or "empty answer")
            checker = goal_language.Checker(self.model)
            for rank, goal in enumerate(candidates):
                goal.call, goal.source = record.get("reply"), "qwen"
                if goal.text() in known:
                    continue
                refuted = checker.refuted(goal)
                if refuted:
                    goal.status, goal.why = "refuted", refuted
                self.goals.append(goal)
                known.add(goal.text())
                if goal.status == "open":
                    added.append(goal)
            self.note("goal_answer", call=record.get("reply"), goals=[g.text() for g in candidates],
                      kept=[g.text() for g in added], problem=why or None)
        if not added and not self.active_goal(state):
            for goal in goal_language.fallback(self.model, state, known):
                self.goals.append(goal)
                added.append(goal)
            if added:
                self.note("goal_fallback", goals=[g.text() for g in added], because=why or "no Qwen call left")
        return bool(added)

    # -- surprises --------------------------------------------------------------------------
    def maybe_surprise(self) -> None:
        unexplained = [s for s in self.model.unexplained() if s["i"] not in self.shown_unexplained]
        if not unexplained or not self.budget_left() or self.surprises_asked >= self.surprise_calls:
            return
        if len(self.server.actions) - self.last_surprise_move < self.surprise_every:
            return
        by_index = {m.i: m for m in self.moves}
        cases = []
        for status in unexplained[-2:]:
            move = by_index.get(status["i"])
            if move is None:
                continue
            cells = [(r, c, move.before[r][c], move.after[r][c]) for r, c in changed(move.before, move.after)]
            cases.append({"i": move.i, "action": move.action, "why": status.get("why", ""), "before": move.before,
                          "after": move.after, "changed": cells})
        if not cases:
            return
        self.surprises_asked += 1
        self.last_surprise_move = len(self.server.actions)
        self.shown_unexplained |= {s["i"] for s in unexplained}
        text, record = self.ask("surprise", qwen.surprise_prompt(self.model, cases))
        hypotheses, why = qwen.parse_hypotheses(self.model, text) if text else ([], record.get("dropped") or "empty")
        verdicts = []
        base = self.model
        base_explained = {s["i"] for s in base.statuses if s.get("kind") not in ("unexplained",)}
        for hypothesis in hypotheses:
            same = self.same_tiles + ([hypothesis["tiles"]] if hypothesis["type"] == "same_tile" else [])
            rules = self.extra_rules + ([hypothesis["rule"]] if hypothesis["type"] == "rule" else [])
            trial = Model.fit(self.moves, rules, same)
            explained = {s["i"] for s in trial.statuses if s.get("kind") not in ("unexplained",)}
            right_before, right_after = consistency(base), consistency(trial)
            keep = (len(explained) > len(base_explained) and base_explained <= explained) or (
                right_after > right_before and len(explained) >= len(base_explained))
            verdicts.append({"hypothesis": hypothesis.get("raw") or hypothesis, "kept": keep,
                             "explained": [len(base_explained), len(explained)], "right": [right_before, right_after]})
            if keep:
                self.same_tiles, self.extra_rules = same, rules
                base, base_explained = trial, explained
        self.model = base
        self.note("surprise_answer", call=record.get("reply"), cases=[c["i"] for c in cases], verdicts=verdicts,
                  problem=why or None)

    # -- playing plans ------------------------------------------------------------------------
    def follow(self, plan: planner.Plan, shape: Shape, why: str, goal: goal_language.Goal | None) -> str:
        """Play a plan; stop at a level end, the game's end, or the first board the model did not predict."""
        start_state, _ = self.state()
        state = start_state
        for index, action in enumerate(plan.actions):
            if self.server.finished:
                return "game over"
            predicted = plan.states[index] if index < len(plan.states) else None
            move = self.play(action, why)
            if move is None:
                return "refused"
            if move.level_up:
                credited = [goal] if goal is not None else self.goals_true_after(state, shape, action)
                for won in credited:
                    won.status = "confirmed"
                    won.levels.append(move.level + 1)
                self.note("level_completed", level=move.level + 1, goal=[g.text() for g in credited] or None, by=why)
                return "level"
            if predicted is None:
                return "tried"
            wrong = self.model.mismatch(predicted, shape, move.after)
            if wrong:
                self.counts["surprises"] += 1
                hit = (key(move.before), action)
                self.surprised[hit] = self.surprised.get(hit, 0) + 1
                if self.surprised[hit] >= 2:
                    self.avoid.add((state, action))
                self.note("surprise", action=action, step=index + 1, of=len(plan.actions), by=why,
                          cells=[list(c) for c in wrong[:6]])
                return "surprise"
            state = predicted
        if why == "plan" and goal is not None and not self.server.finished:
            goal.status, goal.why = "refuted", "a plan reached it and the level went on"
            self.note("goal_refuted", goal=goal.text(), why=goal.why)
        return "done"

    def test_action(self, state: tuple, shape: Shape) -> bool:
        """An action whose every change so far was both a step one way and an undo: step a perpendicular
        way first, then play it (a move goes its own way again; an undo goes back). True if played."""
        for action in sorted(self.model.ambiguous):
            if self.tests.get(action, 0) >= 2:
                continue
            d = self.model.directions[action]
            for other in self.move_actions():
                e = self.model.directions[other]
                if e[0] * d[0] + e[1] * d[1] != 0:   # not perpendicular
                    continue
                nxt, how = self.model.step(state, shape, other)
                if nxt is None or how != "rule" or agent_index(nxt) == agent_index(state):
                    continue
                self.tests[action] = self.tests.get(action, 0) + 1
                self.note("test", action=action, after=other)
                move = self.play(other, "test")
                if move is not None and not move.level_up and not self.server.finished:
                    self.play(action, "test")
                return True
        return False

    def goals_true_after(self, state: tuple, shape: Shape, action: str) -> list[goal_language.Goal]:
        """Open goals that hold on the board the model predicts after the move that ended the level."""
        predicted, _ = self.model.step(state, shape, action)
        if predicted is None:
            return []
        checker = goal_language.Checker(self.model)
        return [g for g in self.goals if g.status in ("open", "no_plan") and checker.holds(g, predicted)]

    def plan_for(self, goal: goal_language.Goal, state: tuple, shape: Shape) -> planner.Plan:
        checker = goal_language.Checker(self.model)
        moves = self.move_actions()
        done = lambda s: checker.holds(goal, s)  # noqa: E731
        plan = planner.search(self.model, state, shape, moves, done, max_states=self.plan_states,
                              seconds=self.plan_seconds, strict=True)
        if plan.found:
            plan.note = "strict"
            return plan
        plan = planner.weighted(self.model, state, shape, moves, done, max_states=self.plan_states,
                                seconds=self.plan_seconds, avoid=self.avoid)
        plan.note = "with guesses"
        return plan

    # -- the loop -----------------------------------------------------------------------------
    def run(self) -> str:
        idle = 0
        level_seen = -1
        while not self.server.finished:
            if idle >= STUCK_LIMIT:
                return "controller_stuck"
            moves_before = len(self.server.actions)
            self.refit()
            if self.level != level_seen:
                level_seen = self.level
                self.note("level_start", board=self.board)
            self.maybe_surprise()
            state, shape = self.state()
            self.step(state, shape)
            idle = 0 if len(self.server.actions) > moves_before else idle + 1
        return self.server.reason

    def step(self, state: tuple, shape: Shape) -> None:
        tried = {m.action for m in self.moves}
        for action in self.game_actions():
            if action not in tried:
                self.note("try", action=action)
                self.play(action, "try")
                return
        if self.test_action(state, shape):
            return
        goal = self.active_goal(state)
        if goal is None:
            self.ask_goal(state)
            self.refit()
            goal = self.active_goal(state)
        if goal is not None:
            plan = self.plan_for(goal, state, shape)
            self.note("plan", goal=goal.text(), found=plan.found, length=len(plan.actions), how=plan.note,
                      explored=plan.explored, limit=plan.limit or None, seconds=round(plan.seconds, 2))
            if plan.found and plan.actions:
                self.follow(plan, shape, "plan", goal)
                return
            if plan.found and not plan.actions:  # true already, but the level goes on
                goal.status, goal.why = "refuted", "it holds here and the level went on"
                return
        plan = planner.explore(self.model, state, shape, self.move_actions())
        if plan.found:
            self.note("explore", length=len(plan.actions), explored=plan.explored)
            self.follow(plan, shape, "explore", None)
            return
        start = self.level_start()
        here = (self.level, key(self.board))
        if start is not None and start[0] != state and here not in self.reset_tried:
            s0, shape0 = start
            again = (goal is not None and self.plan_for(goal, s0, shape0).found) or \
                planner.explore(self.model, s0, shape0, self.move_actions()).found
            if again:
                self.reset_tried.add(here)
                self.note("reset", why="a plan or something new to try from the level's first board")
                self.play("RESET", "reset")
                return
        if goal is not None:
            self.no_plan.setdefault(self.level, set()).add(goal.text())
            if goal.status == "confirmed":
                pass
            self.note("no_plan", goal=goal.text())
            return
        if not self.ask_goal(state):
            self.note("nothing_to_do")
            if here not in self.reset_tried:
                self.reset_tried.add(here)
                self.play("RESET", "reset")


def consistency(model: Model) -> int:
    """How many recorded moves the fitted model predicts right from its own tracked states."""
    right = 0
    for move in model.moves:
        if move.level_up or move.action not in model.directions:
            continue
        state = model.states.get(move.i)
        shape = model.shapes.get(move.i)
        if state is None or shape is None:
            continue
        predicted, _ = model.step(state, shape, move.action)
        if predicted is not None and not model.mismatch(predicted, shape, move.after):
            right += 1
    return right

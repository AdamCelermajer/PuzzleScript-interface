"""The hybrid2 loop: a deterministic controller plays and learns; Qwen answers one narrow question.

Each turn the controller refits the world model on every recorded move (model.py), then:

1. retries each action with no known direction on a board it was not tried on (the first tries too);
2. plans for the level's goals in order (goals.candidates; Qwen's picks first when Qwen is on): best-first
   on the model, rule-backed steps first, then guesses at a higher cost (planner.py); plays the plan
   and stops at the first board the model did not predict; a plan that ends without the level ending
   refutes the goal;
3. walks to the nearest window of the model never tried (exploration);
4. else wanders the game's own board graph (least-tried action, RESET out of dead ends).

Every search stops at a number of states, never on a clock, so a run without Qwen is the same run
every time. Every Qwen reply is one line of replies.jsonl; a reply over the 15k thinking limit is a
FAIL for that call (its files in fails/), its answer is dropped and the run goes on as without Qwen.
Every controller decision is one line of hybrid_log.jsonl. Nothing here knows any game.
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any

from frameworks.baseline.prompt import available
from frameworks.hybrid2 import goals as goal_language
from frameworks.hybrid2 import planner, qwen
from frameworks.hybrid2.model import Model, Move, Shape, key
from game.grid import last_grid

STUCK_LIMIT = 30          # loop turns in a row without a move before the run ends
GOAL_CALLS = 2            # goal questions at most per level (a second only on a changed model)
GOAL_AFTER = 20           # moves since the later of the level's start and the model's last change before a question
RETRY_BOARDS = 8          # boards on which an action with no known direction is tried again
PLAN_GOALS = 6            # goal searches at most in one turn (a goal with no plan on the same model is passed over)
PLAN_TURN_STATES = 150_000  # states searched for goals in one turn before the controller explores instead
REPLAN_EVERY = 10         # moves before a goal with no plan is searched again (and only on a changed model)
SAME_MODEL = "no plan on the same model before"


class Controller:
    def __init__(self, server, session, workspace: Path, output: Path, *, max_calls: int = 40,
                 max_cost: float = 0.7, plan_states: int = 50_000,
                 picture: bool = True, use_qwen: bool = True, use_goals: bool = True, seed: int = 0,
                 question: str = "state") -> None:
        self.server, self.session = server, session
        self.workspace, self.output = workspace, output
        self.max_calls, self.max_cost = max_calls, max_cost
        self.plan_states = plan_states
        self.picture, self.use_qwen, self.use_goals = picture, use_qwen and use_goals, use_goals
        self.rng = random.Random(seed)
        self.question = question                      # "state": Qwen states goals; "pick": Qwen picks from code's list
        self.visits: dict[tuple, int] = {}            # (level, board) -> times seen
        self.edges: dict[tuple, tuple] = {}           # (level, board, action) -> board after
        self.retried: dict[str, set] = {}             # action -> boards it was tried on
        self.dead_sig: tuple | None = None            # model signature of ``dead``
        self.dead: set = set()                        # states from which no new window is reachable
        self.failed_plans: dict[tuple, tuple] = {}    # (goal key, level, from) -> (signature, move) of a search without a plan
        self.level_order: dict[int, list] = {}        # level -> goals in the order to try them
        self.call_sigs: dict[int, list] = {}          # level -> model signature at each Qwen call
        self.skip_noted: set[int] = set()             # levels where a call was skipped for a confirmed goal
        self.level_start_move = 0                     # moves played when the current level began
        self.sig_move = 0                             # moves played when the model last changed
        self.first_board: list[list[int]] | None = None   # the current level's first board
        self.avoid_sig: tuple | None = None           # model signature ``avoid`` belongs to
        self.candidates_sig: tuple | None = None
        self.refuted_upto = 0                         # moves already checked against the open goals
        self.refuted_sig: tuple | None = None
        self.moves: list[Move] = []
        self.model = Model.fit([])
        self.goals: list[goal_language.Goal] = []
        self.calls = 0
        self.cost = 0.0
        self.surprised: dict[tuple, int] = {}        # (state, action) -> surprises
        self.avoid: set = set()
        self.counts = {"retry": 0, "plan": 0, "explore": 0, "wander": 0, "reset": 0, "surprises": 0}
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
        """Actions the planner may use: the move actions (each has a direction)."""
        return sorted(self.model.directions)

    def note(self, kind: str, **fields: Any) -> None:
        line = {"t": round(time.time(), 1), "move": len(self.server.actions), "level": self.level + 1, "kind": kind, **fields}
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(line, default=str) + "\n")

    def play(self, action: str, why: str, state: tuple | None = None, goal=None) -> Move | None:
        """Play one action. A move that ends the level is logged, and the goals that hold on the board the
        model predicts after it (from ``state``, the abstract state before it) are confirmed. RESET makes
        the level's failed goal searches be tried again. ``goal``: the goal of the plan this move belongs to."""
        before, level = self.board, self.level
        shape = Shape(len(before), len(before[0]))
        if state is None:
            state = self.state()[0]
        ok, text = self.server.handle("do", action)
        if not ok:
            self.note("refused", action=action, text=text.splitlines()[0] if text else "")
            return None
        after = self.board
        move = Move(len(self.server.actions), action, before, after, level, self.level > level)
        self.edges[(level, key(before), action)] = key(after) if not move.level_up else None
        here = (self.level, key(after))
        self.visits[here] = self.visits.get(here, 0) + 1
        self.retried.setdefault(action, set()).add(key(before))
        self.moves.append(move)
        self.counts[why] = self.counts.get(why, 0) + 1
        self.level_moves[level + 1] = self.level_moves.get(level + 1, 0) + 1
        if move.level_up:
            credited = self.goals_true_after(state, shape, action)
            for won in credited:
                won.status = "confirmed"
                won.levels.append(level + 1)
            self.note("level_completed", level=level + 1, goal=[g.text() for g in credited] or None, by=why,
                      plan_goal=goal.text() if goal is not None else None)
        if action == "RESET":
            self.failed_plans = {k: v for k, v in self.failed_plans.items() if k[1] != level}
        return move

    # -- the model --------------------------------------------------------------------------
    def refit(self) -> None:
        self.model = Model.fit(self.moves)
        checker = goal_language.Checker(self.model)
        model_sig = self.signature()
        if model_sig != self.avoid_sig:  # pairs that surprised the controller on an older model may work now
            self.avoid_sig, self.avoid, self.sig_move = model_sig, set(), len(self.server.actions)
        sig = model_sig if self.goals else None
        since = self.refuted_upto if sig == self.refuted_sig else 0   # all boards again once the model changed
        self.refuted_sig, self.refuted_upto = sig, len(self.moves)
        for goal in self.goals:
            if goal.status == "open":
                why = checker.refuted(goal, since)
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

    # -- goals ------------------------------------------------------------------------------
    def goal_order(self, state: tuple) -> list[goal_language.Goal]:
        """The goals to try here, in order: confirmed ones, then this level's order (Qwen's picks first
        when Qwen was asked, then code's order), then any other open goal that applies to the board."""
        checker = goal_language.Checker(self.model)
        order = self.level_order.get(self.level, [])
        rank = {id(g): i for i, g in enumerate(order)}
        index = {id(g): i for i, g in enumerate(self.goals)}
        usable = [g for g in self.goals if g.status in ("confirmed", "open") and checker.applies(g, state)]
        usable.sort(key=lambda g: (g.status != "confirmed", rank.get(id(g), len(order)), index[id(g)]))
        out, keys = [], set()
        for goal in usable:   # a goal once named with fewer pictures of the same things is the same goal
            k = checker.key(goal)
            if k not in keys:
                keys.add(k)
                out.append(goal)
        return out

    def level_start(self) -> tuple | None:
        """The abstract state of the level's first board (with the floors remembered when it was seen)."""
        board = self.first_board
        if board is None or len(board) * len(board[0]) != len(self.state()[0]):
            return None
        return self.model.seen_states.get(key(board)) or self.model.initial(board)

    def budget_left(self) -> bool:
        return self.use_qwen and self.calls < self.max_calls and self.cost < self.max_cost

    def ask(self, purpose: str, user: str) -> tuple[str, dict]:
        """One Qwen call; returns (answer text, record). A reply over the thinking limit comes back empty,
        and its prompt, thinking and why.md are kept in fails/<call>/fail/ (the lean harness's FAIL files)."""
        self.session.system_prompt = qwen.SYSTEM
        pictures = [self.workspace / "frame.png"] if self.picture and (self.workspace / "frame.png").is_file() else []
        result = self.session.turn(user, pictures)
        record = dict(self.session.replies[-1]) if getattr(self.session, "replies", None) else {}
        self.calls += 1
        self.cost += float(record.get("cost_usd") or 0)
        dropped = ""
        if record.get("thinking_fail"):
            dropped = f"thinking over the limit ({record.get('thinking_tokens', 0):,} tokens): answer dropped"
            try:
                from frameworks.lean import fail
                record["fail_files"] = fail.write(self.output / "fails" / f"{self.calls:03d}-{purpose}", self.session,
                                                  record, reply=self.calls, level=self.level + 1,
                                                  moves_used=len(self.server.actions),
                                                  limit=int(getattr(self.session, "thinking_fail_limit", 15000)))
            except Exception as exc:  # the FAIL is still recorded in replies.jsonl
                record["fail_files_error"] = f"{type(exc).__name__}: {exc}"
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

    def update_goals(self, state: tuple) -> None:
        """Code's candidates for this board, made again whenever the model has changed; new ones go after
        the level's order."""
        level = self.level
        sig = (level, self.signature())
        if self.candidates_sig == sig:
            return
        self.candidates_sig = sig
        checker = goal_language.Checker(self.model)
        self.goals += goal_language.candidates(self.model, state, {checker.key(g) for g in self.goals})
        order = self.level_order.setdefault(level, [])
        new = [g for g in self.goal_order(state) if all(g is not o for o in order)]
        if new:
            order += new
            self.note("goal_order", order=[g.text() for g in order], new=[g.text() for g in new])

    def maybe_ask(self, state: tuple) -> None:
        """Qwen's question, after a turn whose goal search found no plan: once GOAL_AFTER moves have passed
        since the later of the level's start and the model's last change; never while a confirmed goal
        applies; at most GOAL_CALLS a level, a second only on a model that differs from the first call's.
        Qwen's goals (or picks) go first in the level's order; code's list stays behind them."""
        level = self.level
        calls = self.call_sigs.setdefault(level, [])
        sig = self.signature()
        if (not self.budget_left() or self.server.out_of_time or len(calls) >= GOAL_CALLS
                or (calls and sig == calls[0])
                or len(self.server.actions) - max(self.level_start_move, self.sig_move) < GOAL_AFTER):
            return
        checker = goal_language.Checker(self.model)
        if any(g.status == "confirmed" and checker.applies(g, state) for g in self.goals):
            if level not in self.skip_noted:
                self.skip_noted.add(level)
                self.note("goal_call_skipped", why="a confirmed goal applies")
            return
        calls.append(sig)
        code = self.goal_order(state)
        frame = self.server.frame
        confirmed = [g for g in self.goals if g.status == "confirmed"]
        if self.question == "pick":
            here = code[:len(qwen.LETTERS)]
            prompt = qwen.goal_prompt(self.model, self.board, level + 1, frame.win_levels, len(self.server.actions),
                                      [qwen.goal_text(g) for g in confirmed], [qwen.goal_text(g) for g in here])
            text, record = self.ask("goal", prompt)
            picks, why = qwen.parse_pick(text, len(here)) if text else ([], record.get("dropped") or "empty answer")
            stated = [here[index] for index in picks]
        else:
            prompt = qwen.state_prompt(self.model, self.board, level + 1, frame.win_levels, len(self.server.actions),
                                       [qwen.goal_json(g) for g in confirmed], [qwen.goal_json(g) for g in code[:8]])
            text, record = self.ask("goal", prompt)
            tiles = {x for row in self.board for x in row} | set(self.model.floors) | set(self.model.mover_of)
            stated, why = qwen.parse_goals(text, tiles) if text else ([], record.get("dropped") or "empty answer")
        code_keys = [checker.key(g) for g in code]
        chosen, logged = [], []
        for goal in stated:
            k = checker.key(goal)
            same = next((g for g in self.goals if checker.key(g) == k), None)
            if same is None:   # a goal code did not have: checked against the recorded boards like code's
                refuted = checker.refuted(goal)
                if refuted:
                    goal.status, goal.why = "refuted", refuted
                self.goals.append(goal)
                same = goal
            same.picked_by.append(record.get("reply"))
            rank = code_keys.index(k) if k in code_keys else None
            logged.append({"goal": same.text(), "code_rank": rank, "status": same.status})
            if same.status in ("open", "confirmed") and all(same is not c for c in chosen):
                chosen.append(same)
        order = self.level_order.setdefault(level, [])
        self.level_order[level] = chosen + [g for g in order if all(g is not c for c in chosen)]
        self.note("goal_stated", call=record.get("reply"), question=self.question, stated=logged, problem=why or None)

    # -- playing plans ------------------------------------------------------------------------
    def follow(self, plan: planner.Plan, shape: Shape, why: str, goal: goal_language.Goal | None) -> str:
        """Play a plan; stop at a level end, the game's end, or the first board the model did not predict."""
        start_state, _ = self.state()
        state = start_state
        for index, action in enumerate(plan.actions):
            if self.server.finished:
                return "game over"
            predicted = plan.states[index] if index < len(plan.states) else None
            move = self.play(action, why, state, goal)
            if move is None:
                return "refused"
            if move.level_up:
                return "level"
            if predicted is None:
                return "tried"
            wrong = self.model.mismatch(predicted, shape, move.after, self.model.near_cells(state, shape, action))
            if wrong:
                self.surprise(move, state, action, f"step {index + 1} of {len(plan.actions)}", by=why,
                              cells=[list(c) for c in wrong[:6]])
                return "surprise"
            last = (move, state, action)
            state = predicted
        if why == "plan" and goal is not None and not self.server.finished:
            if goal_language.Checker(self.model).holds(goal, self.model.advance(state, self.board)):
                goal.status, goal.why = "refuted", "a plan reached it and the level went on"
                self.note("goal_refuted", goal=goal.text(), why=goal.why)
            else:  # the board differs from the prediction where the model did not look: a surprise
                self.surprise(*last, "the goal does not hold on the board the plan reached", by=why)
        return "done"

    def surprise(self, move: Move, state: tuple, action: str, where: str, **fields: Any) -> None:
        """Count a board the model did not predict; an action from a state that surprised twice is avoided
        by plans on this model."""
        self.counts["surprises"] += 1
        hit = (key(move.before), action)
        self.surprised[hit] = self.surprised.get(hit, 0) + 1
        if self.surprised[hit] >= 2:
            self.avoid.add((state, action))
        self.note("surprise", action=action, where=where, **fields)

    def goals_true_after(self, state: tuple, shape: Shape, action: str) -> list[goal_language.Goal]:
        """Open goals that hold on the board the model predicts after the move that ended the level."""
        predicted, _ = self.model.step(state, shape, action)
        if predicted is None:
            return []
        checker = goal_language.Checker(self.model)
        return [g for g in self.goals if g.status in ("open", "confirmed") and checker.holds(g, predicted)]

    def signature(self) -> tuple:
        """What a plan on the model depends on besides the start state: its rules and objects."""
        m = self.model
        rules = tuple(sorted(str((r["when"], r["then"], r.get("conflict"))) for r in m.rules()))
        return (rules, frozenset(m.agent_ids), tuple(sorted(m.directions.items())),
                frozenset(m.floors), tuple(sorted(m.mover_of.items())))

    def explore(self, state: tuple, shape: Shape) -> planner.Plan:
        """planner.explore, skipped when ``state`` was among the states of a search that found nothing new
        on the same model (it would search the same states again)."""
        sig = (self.signature(), len(self.model.tried))   # exploring also depends on the windows met
        if self.dead_sig != sig:
            self.dead_sig, self.dead = sig, set()
        if state in self.dead:
            return planner.Plan(False, limit="known: nothing new reachable")
        plan = planner.explore(self.model, state, shape, self.move_actions())
        if plan.found:      # not issued again from here unless it taught something (the signature changes)
            self.dead.add(state)
        elif not plan.limit:
            self.dead |= plan.reached
        return plan

    def plan_for(self, goal: goal_language.Goal, state: tuple, shape: Shape, origin: str = "here") -> planner.Plan:
        """A plan to the goal from ``state``. From here, a goal with no plan is not searched again on this
        level until the model has learned something (its signature changed) and REPLAN_EVERY moves have
        passed, or a RESET; from the level's first board (``origin="start"``), once per signature."""
        failed = (goal_language.Checker(self.model).key(goal), self.level, origin)
        sig = self.signature()
        before = self.failed_plans.get(failed)
        if before is not None and (before[0] == sig or (origin == "here"
                                                         and len(self.server.actions) - before[1] < REPLAN_EVERY)):
            return planner.Plan(False, limit=SAME_MODEL)
        plan = self._plan_for(goal, state, shape)
        if not plan.found or origin == "start":
            self.failed_plans[failed] = (sig, len(self.server.actions))
        return plan

    def _plan_for(self, goal: goal_language.Goal, state: tuple, shape: Shape) -> planner.Plan:
        """Best-first search on the model towards the goal; a step the model only guessed costs 4."""
        checker = goal_language.Checker(self.model)
        plan = planner.weighted(self.model, state, shape, self.move_actions(), lambda s: checker.holds(goal, s),
                                max_states=self.plan_states, avoid=self.avoid,
                                h=lambda s: checker.distance(goal, s, shape.w))
        plan.note = "with guesses" if plan.guessed else "rules only"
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
                level_seen, self.first_board, self.level_start_move = self.level, self.board, len(self.server.actions)
                self.note("level_start", board=self.board)
            state, shape = self.state()
            self.step(state, shape)
            if len(self.server.actions) == moves_before and not self.server.finished:
                self.wander()
            idle = 0 if len(self.server.actions) > moves_before else idle + 1
        return self.server.reason

    def wander(self) -> None:
        """Explore the game's own board graph, without the rule language: an action not yet played from
        this board (actions with a known direction first, undo last), else the action whose recorded result
        was seen least; out of a dead end (every action leads back here or to the last board), RESET."""
        level, board = self.level, key(self.board)
        actions = [a for a in self.game_actions()]
        undo = self.model.undo_actions
        fresh = [a for a in actions if (level, board, a) not in self.edges]
        if fresh:
            fresh.sort(key=lambda a: (a in undo, a not in self.model.directions, self.rng.random()))
            action = fresh[0]
        else:
            def seen(a: str) -> tuple:
                after = self.edges[(level, board, a)]
                return (after == board, self.visits.get((level, after), 0) + (2 if a in undo else 0), self.rng.random())
            action = min(actions, key=seen) if actions else "RESET"
            after = self.edges.get((level, board, action))
            if after == board or (self.visits.get((level, after), 0) > 6 and self.rng.random() < 0.25):
                action = "RESET"
        self.note("wander", action=action)
        self.play(action, "wander" if action != "RESET" else "reset")

    def retry(self) -> bool:
        """An action with no known direction (it did nothing so far, or its moves disagree) is tried again
        on a board it was not tried on, at most RETRY_BOARDS boards. True if one was played."""
        board = key(self.board)
        for action in self.game_actions():
            if action in self.model.directions or action in self.model.undo_actions:
                continue
            boards = self.retried.get(action, set())
            if board in boards or len(boards) >= RETRY_BOARDS:
                continue
            self.note("retry", action=action, boards=len(boards))
            self.play(action, "retry")
            return True
        return False

    def step(self, state: tuple, shape: Shape) -> None:
        """One decision: retry actions with no known direction on new boards (this is also how every
        action is tried first), plan for goals, explore the model; if none of these moves, run() wanders."""
        if self.retry():
            return
        if self.use_goals and self.plan_goals(state, shape):
            return
        plan = self.explore(state, shape)
        if plan.found:
            self.note("explore", length=len(plan.actions), explored=plan.explored)
            self.follow(plan, shape, "explore", None)

    def plan_goals(self, state: tuple, shape: Shape) -> bool:
        """Plan for this level's goals in order: at most PLAN_GOALS searches and PLAN_TURN_STATES states a
        turn; a goal with no plan on the same model is passed over without a search, so every goal in the
        order is reached over the turns. True if a move was played."""
        self.update_goals(state)
        searches, searched = 0, 0
        start = self.level_start()
        for goal in self.goal_order(state):
            plan = self.plan_for(goal, state, shape)
            if not plan.found and start is not None and start != state:
                again = self.plan_for(goal, start, shape, origin="start")
                if again.found and again.actions:  # a dead end here (a move that cannot be undone): start over
                    self.note("reset", why=f"no plan for {goal.text()} from here, one from the level's first board")
                    self.play("RESET", "reset")
                    return True
            if plan.limit == SAME_MODEL:
                continue
            self.note("plan", goal=goal.text(), found=plan.found, length=len(plan.actions), how=plan.note,
                      explored=plan.explored, limit=plan.limit or None)
            if plan.found and plan.actions:
                self.follow(plan, shape, "plan", goal)
                return True
            if plan.found:  # true already, but the level goes on
                goal.status, goal.why = "refuted", "it holds here and the level went on"
                continue
            searches, searched = searches + 1, searched + plan.explored
            if searches >= PLAN_GOALS or searched > PLAN_TURN_STATES:
                break
        self.maybe_ask(state)
        return False

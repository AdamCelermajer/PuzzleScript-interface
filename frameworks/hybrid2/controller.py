"""The hybrid2 loop: a deterministic controller plays and learns; Qwen answers two narrow questions.

Each turn the controller refits the world model on every recorded move (model.py), then:

1. retries each action with no known direction on a board it was not tried on (the first tries too);
2. tests an action that could be an undo (a perpendicular step, then the action);
3. plans for the level's goals in order (goals.candidates; Qwen's picks first when Qwen is on): best-first
   on the model, rule-backed steps first, then guesses at a higher cost (planner.py); plays the plan
   and stops at the first board the model did not predict; a plan that ends without the level ending
   refutes the goal;
4. walks to the nearest window of the model never tried (exploration);
5. else wanders the game's own board graph (least-tried action, RESET out of dead ends).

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
from frameworks.hybrid2.model import Model, Move, Shape, agent_index, key
from game.grid import last_grid

STUCK_LIMIT = 30          # loop turns in a row without a move before the run ends
GOAL_CALLS = 2            # goal questions at most per level (each when the list holds candidates Qwen has not seen)
GOAL_AFTER = 20           # moves before the first goal question in the run's first level
RETRY_BOARDS = 8          # boards on which an action with no known direction is tried again
PLAN_GOALS = 6            # goal searches at most in one turn (a goal with no plan on the same model is passed over)
PLAN_TURN_STATES = 150_000  # states searched for goals in one turn before the controller explores instead
REPLAN_EVERY = 10         # moves before a goal with no plan is searched again (and only on a changed model)
SAME_CALLS = 3            # same-object questions at most in a run (one per level)
SAME_AFTER = 12           # moves on a level before the same-object question
SAME_MODEL = "no plan on the same model before"


class Controller:
    def __init__(self, server, session, workspace: Path, output: Path, *, max_calls: int = 40,
                 max_cost: float = 0.7, plan_states: int = 50_000,
                 picture: bool = True, use_qwen: bool = True, use_goals: bool = True, seed: int = 0) -> None:
        self.server, self.session = server, session
        self.workspace, self.output = workspace, output
        self.max_calls, self.max_cost = max_calls, max_cost
        self.plan_states = plan_states
        self.picture, self.use_qwen, self.use_goals = picture, use_qwen and use_goals, use_goals
        self.rng = random.Random(seed)
        self.visits: dict[tuple, int] = {}            # (level, board) -> times seen
        self.edges: dict[tuple, tuple] = {}           # (level, board, action) -> board after
        self.retried: dict[str, set] = {}             # action -> boards it was tried on
        self.dead_sig: tuple | None = None            # model signature of ``dead``
        self.dead: set = set()                        # states from which no new window is reachable
        self.failed_plans: dict[tuple, tuple] = {}    # (goal key, level, from) -> (signature, move) of a search without a plan
        self.level_order: dict[int, list] = {}        # level -> goals in the order to try them
        self.shown: dict[int, set] = {}               # level -> goal keys Qwen was shown
        self.first_board: list[list[int]] | None = None   # the current level's first board
        self.avoid_sig: tuple | None = None           # model signature ``avoid`` belongs to
        self.first_level = int(server.frame.levels_completed)
        self.candidates_sig: tuple | None = None
        self.same_asked: set[int] = set()             # levels where the same-object question was asked
        self.refuted_upto = 0                         # moves already checked against the open goals
        self.refuted_sig: tuple | None = None
        self.moves: list[Move] = []
        self.model = Model.fit([])
        self.goals: list[goal_language.Goal] = []
        self.same_tiles: list[list[int]] = []
        self.calls = 0
        self.cost = 0.0
        self.goal_calls: dict[int, int] = {}
        self.surprised: dict[tuple, int] = {}        # (state, action) -> surprises
        self.avoid: set = set()
        self.counts = {"retry": 0, "test": 0, "plan": 0, "explore": 0, "wander": 0, "reset": 0, "surprises": 0}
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

    def play(self, action: str, why: str, state: tuple | None = None) -> Move | None:
        """Play one action. A move that ends the level is logged, and the goals that hold on the board the
        model predicts after it (from ``state``, the abstract state before it) are confirmed. RESET makes
        the level's failed goal searches be tried again."""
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
            self.note("level_completed", level=level + 1, goal=[g.text() for g in credited] or None, by=why)
        if action == "RESET":
            self.failed_plans = {k: v for k, v in self.failed_plans.items() if k[1] != level}
        return move

    # -- the model --------------------------------------------------------------------------
    def refit(self) -> None:
        self.model = Model.fit(self.moves, self.same_tiles)
        checker = goal_language.Checker(self.model)
        model_sig = self.signature()
        if model_sig != self.avoid_sig:  # pairs that surprised the controller on an older model may work now
            self.avoid_sig, self.avoid = model_sig, set()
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
        the level's order. When Qwen is on and the list holds candidates it has not seen, it picks from the
        level's list (at most GOAL_CALLS a level; in the run's first level only after GOAL_AFTER moves, so
        the basic moves and rules are known): its picks go first, every other candidate keeps code's order."""
        level = self.level
        sig = (level, self.signature())
        checker = goal_language.Checker(self.model)
        if self.candidates_sig != sig:
            self.candidates_sig = sig
            self.goals += goal_language.candidates(self.model, state, {checker.key(g) for g in self.goals})
            order = self.level_order.setdefault(level, [])
            new = [g for g in self.goal_order(state) if all(g is not o for o in order)]
            if new:
                order += new
                self.note("goal_order", order=[g.text() for g in order], new=[g.text() for g in new])
        here = self.goal_order(state)[:len(qwen.LETTERS)]
        shown = self.shown.setdefault(level, set())
        ready = level > self.first_level or len(self.server.actions) >= GOAL_AFTER
        if (not ready or all(checker.key(g) in shown for g in here) or not self.budget_left()
                or self.goal_calls.get(level, 0) >= GOAL_CALLS or self.server.out_of_time):
            return
        self.goal_calls[level] = self.goal_calls.get(level, 0) + 1
        shown |= {checker.key(g) for g in here}
        frame = self.server.frame
        prompt = qwen.goal_prompt(self.model, self.board, level + 1, frame.win_levels, len(self.server.actions),
                                  [qwen.goal_text(g) for g in self.goals if g.status == "confirmed"],
                                  [qwen.goal_text(g) for g in here])
        text, record = self.ask("goal", prompt)
        picks, why = qwen.parse_pick(text, len(here)) if text else ([], record.get("dropped") or "empty answer")
        picked = [here[index] for index in picks]
        for goal in picked:
            goal.picked_by.append(record.get("reply"))
        order = self.level_order.setdefault(level, [])
        self.level_order[level] = picked + [g for g in order if all(g is not p for p in picked)]
        self.note("goal_pick", order=[g.text() for g in self.level_order[level]], qwen_picks=[g.text() for g in picked],
                  problem=why or None)

    # -- perception: tiles that show the same object ---------------------------------------------
    def explained(self, model: Model) -> set[int]:
        return {s["i"] for s in model.statuses if s.get("kind") not in ("unexplained", "partial")}

    def try_same(self, groups: list[list[int]], source: str) -> list[dict]:
        """Refit with each group of tiles merged; keep a group if more recorded moves are explained (or
        predicted right) and none that was explained is lost."""
        verdicts = []
        base = self.model
        base_explained, base_right = self.explained(base), consistency(base)
        for group in groups:
            trial = Model.fit(self.moves, self.same_tiles + [group])
            explained, right = self.explained(trial), consistency(trial)
            keep = base_explained <= explained and (len(explained) > len(base_explained) or right > base_right)
            verdicts.append({"group": group, "kept": keep, "explained": [len(base_explained), len(explained)],
                             "right": [base_right, right], "source": source})
            if keep:
                self.same_tiles = self.same_tiles + [group]
                base, base_explained, base_right = trial, explained, right
        self.model = base
        return verdicts

    def maybe_ask_same(self) -> None:
        """Once per level (at most SAME_CALLS a run), after SAME_AFTER moves on it, when some of the level's
        moves are not fully explained: ask Qwen which tiles show the same object, and test each group."""
        level = self.level
        if (not self.budget_left() or level in self.same_asked or len(self.same_asked) >= SAME_CALLS
                or self.server.out_of_time):
            return
        mine = [s for s in self.model.statuses if any(m.i == s["i"] and m.level == level for m in self.moves[-200:])]
        if len(mine) < SAME_AFTER:
            return
        bad = [s for s in mine if s.get("kind") in ("unexplained", "partial")]
        if len(bad) < 0.2 * len(mine):
            return
        self.same_asked.add(level)
        frame = self.server.frame
        text, record = self.ask("same", qwen.same_prompt(self.model, self.board, level + 1, frame.win_levels))
        tiles = {x for row in self.board for x in row}
        groups, why = qwen.parse_same(text, tiles) if text else ([], record.get("dropped") or "empty answer")
        verdicts = self.try_same(groups, "qwen") if groups else []
        self.note("same_answer", call=record.get("reply"), groups=groups, verdicts=verdicts, problem=why or None)

    # -- playing plans ------------------------------------------------------------------------
    def follow(self, plan: planner.Plan, shape: Shape, why: str, goal: goal_language.Goal | None) -> str:
        """Play a plan; stop at a level end, the game's end, or the first board the model did not predict."""
        start_state, _ = self.state()
        state = start_state
        for index, action in enumerate(plan.actions):
            if self.server.finished:
                return "game over"
            predicted = plan.states[index] if index < len(plan.states) else None
            move = self.play(action, why, state)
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
        return [g for g in self.goals if g.status in ("open", "confirmed") and checker.holds(g, predicted)]

    def signature(self) -> tuple:
        """What a plan on the model depends on besides the start state: its rules and objects."""
        m = self.model
        rules = tuple(sorted(str((r["when"], r["then"], r.get("conflict"))) for r in m.rules()))
        return (rules, frozenset(m.agent_ids), tuple(sorted(m.directions.items())),
                frozenset(m.floors), tuple(sorted(m.mover_of.items())), tuple(sorted(m.view.items())),
                frozenset(m.ambiguous))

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
                level_seen, self.first_board = self.level, self.board
                self.note("level_start", board=self.board)
            self.maybe_ask_same()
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
        action is tried first), test possible undos, plan for goals, explore the model; if none of these
        moves, run() wanders."""
        if self.retry() or self.test_action(state, shape):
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
        return False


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

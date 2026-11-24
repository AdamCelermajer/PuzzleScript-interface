"""The lean loop: one model reply per call, the tools run by the harness, plans played without a call per move.

Each call: the harness first brings its reports up to date (rule check if the rule file or the move
log changed, planner if the rule file or the board changed, untried actions), renders the whole state
into one message and asks for one reply. It then installs the reply's notes and rule file, answers
its query next time, and plays its moves: in order, stopping at a level end, at the end of the game,
or at the first move whose result the rule file predicted wrong. A reply with no usable block is
followed by one forced reply with thinking off. A reply whose thinking passes the 15k limit ends the run
as a FAIL (nothing of it is played; the fail files are written); a reply cut by the wall-clock limit ends
it too, with the reason recorded. Nothing here knows any game.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from frameworks.baseline.prompt import available
from frameworks.lean import board as boards
from frameworks.lean import fail, movelog, prompt, rules
from frameworks.lean.reply import Reply, parse
from frameworks.lean.rules_worker import scan
from game.grid import last_grid

NOTES_LIMIT, RULES_LIMIT, REPLY_LIMIT = 4_000, 16_000, 1_500
IDLE_LIMIT = 6          # replies in a row that play no move before the run ends as idle
NUDGE_AFTER = 2         # replies in a row without a move before the prompt asks for one
FAILED_LIMIT = 3        # failed model calls in a row before the run ends with an error
SHOWN_MOVES = 40        # moves of the current level shown in every prompt; older ones as a count
FORCE = ("\n\n[Your last reply had no <act>, <rules>, <notes> or <query> block the harness could use. "
         "Reply now with at least one move in an <act> block.]")
WORLD_MODEL = "world_model.md"


class LeanPlayer:
    def __init__(self, server, session, tools: prompt.Tools, workspace: Path, output: Path, *,
                 max_replies: int) -> None:
        self.server, self.session, self.tools = server, session, tools
        self.workspace, self.output = workspace, output
        self.max_replies = max_replies
        self.moves: list[movelog.Move] = []
        self.seen: dict = {}            # board -> first move it stood before, on the current level
        self.code = ""                  # rules.py
        self.notes = ""
        self.rules_error = ""
        self.check: dict | None = None
        self.check_key: tuple | None = None
        self.checked_before: tuple[str, int] | None = None  # (rule-file digest, moves it predicted) of the last check
        self.fewer = ""                 # "the new rule file predicts fewer moves than the one before"
        self.plan: dict | None = None
        self.plan_key: tuple | None = None
        self.autoplayed: set = set()
        self.since: list[movelog.Move] = []   # moves played since the last reply
        self.stops: list[str] = []            # why the last sequences stopped
        self.query_lines: list[str] = []
        self.previous: list[str] = []
        self.thoughts: list[str] = []       # thinking of each reply, for keep_thinking
        self.idle = 0
        self.replies = 0
        self.game_errors = 0           # game-service failures in a row
        self.fail: dict | None = None  # the fail object of result.json, after a 15k FAIL
        self.log = output / "replies.jsonl"

    # -- game ---------------------------------------------------------------------------
    @property
    def board(self) -> list[list[int]]:
        return last_grid(self.server.frame.frame)

    @property
    def level(self) -> int:
        return int(self.server.frame.levels_completed)

    def actions(self) -> list[str]:
        return available(self.server.frame)

    def play_one(self, action: str) -> movelog.Move | None:
        """Play one action through the game server (it records the move); None when it was refused."""
        before, level = self.board, self.level
        try:
            ok, text = self.server.handle("do", action)
        except Exception as exc:  # the game service failed: report it, end the run if it keeps failing
            self.game_errors += 1
            if self.game_errors >= FAILED_LIMIT:
                raise RuntimeError(f"the game service failed {self.game_errors} times in a row: {exc}") from exc
            self.stops.append(f"{action} was not played: the game service failed ({type(exc).__name__}); try again")
            return None
        self.game_errors = 0
        if not ok:
            self.stops.append(f"{action} was not played: {text.splitlines()[0]}")
            return None
        after = self.board
        index = len(self.server.actions)
        self.seen.setdefault(boards.key(before), index)
        level_up = self.level > level
        move = movelog.Move(index, action, before, after, level, level_up,
                            boards.events(before, after) if self.tools.changes else [])
        if level_up:
            move.note = f"LEVEL COMPLETED ({self.level}/{self.server.frame.win_levels})"
            self.seen = {}
        elif after != before and boards.key(after) in self.seen:
            move.note = f"same board as before move {self.seen[boards.key(after)]}"
        self.moves.append(move)
        self.since.append(move)
        return move

    @property
    def optional(self) -> bool:
        return getattr(self.tools, "rules", "required") == "optional"

    def rules_active(self) -> bool:
        """Whether the rule file is in use: always when there is one under "required"; under "optional"
        only once a loadable rules.py defines won()."""
        if not self.code:
            return False
        return not self.optional or bool(re.search(r"^def\s+won\s*\(", self.code, re.M))

    def play(self, actions: list[str], predicted: list | None = None, label: str = "") -> None:
        """Play ``actions`` in order; stop at a level end, the game's end or the first wrong prediction."""
        predicted = predicted if (self.tools.player and predicted) else []
        view = self.code if re.search(r"^def\s+view\s*\(", self.code, re.M) else ""
        for k, action in enumerate(actions):
            if self.server.finished:
                self.stops.append(f"the game is over ({self.server.reason})")
                return
            move = self.play_one(action)
            if move is None:
                return
            if move.level_up:
                if k + 1 < len(actions):
                    self.stops.append(f"stopped after move {move.i}: the level ended ({len(actions) - k - 1} moves of "
                                      f"{label or 'your sequence'} not played)")
                return
            if k < len(predicted):
                same = (predicted[k] == move.after if not view
                        else rules.same(view, [(predicted[k], move.after)]).get("same", [True])[0])
                if not same:
                    self.stops.append(
                        f"stopped at move {move.i} ({action}, step {k + 1} of {len(actions)}): your rules predicted "
                        f"another board: {boards.describe_diff(move.before, predicted[k], move.after)}")
                    return
        if label == "the plan" and actions and not self.server.finished:
            self.stops.append("the plan reached a board your won() accepts, but the level did not end")

    # -- tools run by the harness ---------------------------------------------------------
    def refresh(self) -> None:
        if not self.rules_active():
            self.check = self.plan = None
            return
        digest = rules.digest(self.code)
        if self.tools.checker and self.check_key != (digest, len(self.moves)):
            self.check = rules.check(self.code, [move.as_job() for move in self.moves])
            self.check_key = (digest, len(self.moves))
            checked = int((self.check or {}).get("checked") or 0)
            if self.checked_before and self.checked_before[0] != digest:
                self.fewer = (f"This rules.py predicts {checked} moves; the one before it predicted "
                              f"{self.checked_before[1]}." if checked < self.checked_before[1] else "")
            self.checked_before = (digest, checked)
        board = self.board
        plan_key = (digest, boards.key(board), tuple(self.actions()))
        if self.tools.planner and self.plan_key != plan_key:
            self.plan = rules.plan(self.code, board, [a for a in self.actions() if a != "RESET"],
                                   self.tools.plan_states, self.tools.plan_seconds)
            self.plan_key = plan_key

    def autoplay(self) -> bool:
        """Play a found plan before asking the model (switch ``autoplay``); True if it played."""
        if not (self.tools.autoplay and self.plan and self.plan.get("found") and self.plan.get("plan")):
            return False
        if self.plan_key in self.autoplayed:
            return False
        self.autoplayed.add(self.plan_key)
        self.stops.append(f"the harness played the planner's plan ({len(self.plan['plan'])} moves) without asking")
        self.play(self.plan["plan"], self.plan.get("boards"), "the plan")
        return True

    # -- the state message ----------------------------------------------------------------
    def render(self) -> str:
        frame = self.server.frame
        budget = self.server.max_steps
        parts = []
        status = (f"Level {self.level + 1} of {frame.win_levels} ({self.level} completed). "
                  f"Moves used: {len(self.server.actions)} of {budget} (one budget for the whole game). "
                  f"Actions: {' '.join(self.actions())}")
        if self.since and any(move.level_up for move in self.since):
            status += f"\nNEW LEVEL: the board below is level {self.level + 1}."
        parts.append(prompt.section("Game status", status))
        code = self.code[:RULES_LIMIT] + ("\n# [cut: rules.py is longer than the prompt shows]" if len(self.code) > RULES_LIMIT else "")
        notes = self.notes[:NOTES_LIMIT] + (" [cut]" if len(self.notes) > NOTES_LIMIT else "")
        if self.optional:  # notes first; the rule file only once there is one
            parts.append(prompt.section("Your notes", notes or "(none yet)"))
            if self.code:
                parts.append(prompt.section("Your rule file, rules.py", f"```python\n{code}\n```"))
        else:
            parts.append(prompt.section("Your rule file, rules.py", f"```python\n{code}\n```" if self.code else "(none yet)"))
            parts.append(prompt.section("Your notes", notes or "(none yet)"))
        start = self.level_start()
        if start is not None and start != self.board:
            parts.append(prompt.section("Board at the start of this level", boards.render(start)))
        parts.append(prompt.section("Current board", boards.render(self.board)))
        parts.append(prompt.section(*self.level_moves()))
        if self.rules_error:
            parts.append(prompt.section("Rule file", self.rules_error))
        if self.tools.checker and self.rules_active():
            parts.append(prompt.section(f"Rule check: rules.py replayed on all {len(self.moves)} recorded moves",
                                        "\n".join(self.check_lines())))
        if self.tools.planner and (self.rules_active() or not self.optional):
            parts.append(prompt.section("Planner: search with your rules from the current board",
                                        "\n".join(self.plan_lines())))
        if self.tools.untried:
            parts.append(prompt.section("Untried", "\n".join(movelog.untried(self.moves, self.level, self.board,
                                                                              self.actions()))))
        if self.query_lines:
            parts.append(prompt.section("Move-log query", "\n".join(self.query_lines)))
        if self.previous and self.tools.recent:
            shown = "\n---\n".join(self.previous[-self.tools.recent:])
            parts.append(prompt.section("Your previous reply (its thinking is not kept)", shown))
        if self.tools.keep_thinking and any(self.thoughts[-self.tools.keep_thinking:]):
            kept = "\n---\n".join(t for t in self.thoughts[-self.tools.keep_thinking:] if t)
            parts.append(prompt.section("Your thinking in your last replies", kept))
        if self.idle >= NUDGE_AFTER:
            parts.append(f"You have played no move in your last {self.idle} replies: play at least one move now.")
        if self.optional:
            parts.append("Your turn: reply with <act>, <notes>" + (", <query>" if self.tools.movelog else "")
                         + " or <rules> blocks.")
        else:
            parts.append("Your turn: reply with <act>, <rules>, <notes>" + (" or <query>" if self.tools.movelog else "")
                         + " blocks.")
        return "\n\n".join(parts)

    def level_start(self) -> list[list[int]] | None:
        """The board the current level started from: after the move that completed the last level, else the first."""
        for move in reversed(self.moves):
            if move.level_up:
                return move.after
        return self.moves[0].before if self.moves else None

    def level_moves(self) -> tuple[str, str]:
        """Every move of the current level, one line each (the last ``SHOWN_MOVES``), with a mark before
        the moves of the last reply; moves of the last reply on the level before are included."""
        since = {move.i for move in self.since}
        moves = [move for move in self.moves if move.level == self.level or move.i in since]
        title = "Moves on this level"
        if not moves:
            return title, "(no move yet)" + ("\n" + "\n".join(self.stops) if self.stops else "")

        def line(move: movelog.Move) -> str:
            if self.tools.changes:
                return move.line()
            return f"#{move.i} {move.action}" + (f" [{move.note}]" if move.level_up else "")

        lines: list[str] = []
        shown = moves[-SHOWN_MOVES:]
        if len(moves) > len(shown):
            lines.append(f"({len(moves) - len(shown)} earlier moves on this level not shown)")
        marked = False
        for move in shown:
            if move.i in since and not marked:
                lines.append("--- moves played after your last reply:")
                marked = True
            lines.append(line(move))
        if since and not marked:
            lines.append("--- your last reply's moves are above the cut")
        if not since and self.moves:
            lines.append("--- your last reply played no move")
        lines += self.stops
        return title, "\n".join(lines)

    def check_lines(self) -> list[str]:
        result = self.check or {}
        if not result.get("ok"):
            return [result.get("error") or "not run"]
        by_index = {move.i: move for move in self.moves}
        checked, fit = result["checked"], result["fit"]
        lines = []
        if result.get("stopped_at") is not None:
            lines.append(f"(the check stopped at move {result['stopped_at']}: rules.py is too slow)")
        if not checked and not result["mismatch_count"] and not result["error_count"]:
            lines.append("Your rules predict nothing yet: step returned None (or the move was RESET or outside ACTIONS) "
                         "for every recorded move.")
        elif not result["mismatch_count"] and not result["error_count"]:
            lines.append(f"No contradiction in the {checked} moves your rules predict. That does not prove them right.")
        else:
            lines.append(f"{checked - fit} of the {checked} moves your rules predict contradict them. Earliest:")
            for item in result["mismatches"][:3]:
                move = by_index.get(item["i"])
                if move is not None:
                    lines.append(f"  #{move.i} {move.action}: " + boards.describe_diff(move.before, item["predicted"], move.after))
            more = [i for i in result["mismatch_moves"][3:]]
            if more:
                lines.append("  also wrong: " + " ".join(f"#{i}" for i in more[:15]) + (" ..." if len(more) > 15 else ""))
            for item in result["errors"][:2]:
                lines.append(f"  #{item['i']} {item['action']}: error {item['error']}")
        if result.get("none_count"):
            lines.append(f"step returned None for {result['none_count']} moves: "
                         + " ".join(f"#{i}" for i in result["none_moves"])
                         + (" ..." if result["none_count"] > len(result["none_moves"]) else "")
                         + " (not checked: a None predicts nothing)")
        if self.fewer:
            lines.append(self.fewer)
        if result["won_defined"]:
            if result["won_false_at_win"]:
                lines.append("won() is False on the predicted board after moves that completed a level: "
                             + " ".join(f"#{i}" for i in result["won_false_at_win"]))
            if result["won_true_no_win_count"]:
                lines.append(f"won() is True on {result['won_true_no_win_count']} boards where the level went on: "
                             + " ".join(f"after #{i}" for i in result["won_true_no_win"][:6]))
            for item in result["won_errors"][:1]:
                lines.append(f"won() error after #{item['i']}: {item['error']}")
        else:
            lines.append("rules.py has no won(board) yet: the goal is not checked and the planner is idle.")
        conflicts = movelog.conflicts(self.moves)
        if conflicts:
            lines.append("The same board and action gave different results, so the result depends on more than the "
                         "board (history, hidden state or animation): " + "; ".join(conflicts))
        return lines

    def plan_lines(self) -> list[str]:
        """At most 3 lines: the plan, or why there is none."""
        if not self.code:
            return ["(no rule file yet: once rules.py has step() and won(), the planner searches with it)"]
        result = self.plan or {}
        if not result.get("ok"):
            return [result.get("error") or "not run"]
        if result.get("no_goal"):
            return ["No goal yet (rules.py has no won()): the planner is idle."]
        if result.get("found"):
            plan = result["plan"]
            if not plan:
                return ["won() is already True on the current board, but the level has not ended: your goal guess is wrong."]
            line = f"Plan found ({len(plan)} moves, {result['explored']:,} boards searched): {' '.join(plan)}"
            return [line, "Reply <act>PLAN</act> to play it; it stops at the first move your rules get wrong."]
        nones = result.get("nones") or {}
        none_line = ("In the search step returned None for " + ", ".join(f"{action} ({count:,} times)"
                                                                     for action, count in nones.items())
                     + "; the planner cannot pass a None." if nones else "")
        if result.get("exhausted"):
            reached = result["explored"]
            lines = [f"No plan: your rules reach {reached:,} board{'s' if reached != 1 else ''} from here and none satisfies won(). "
                     f"The search has no depth limit (it stops only at {self.tools.plan_states:,} boards or "
                     f"{self.tools.plan_seconds:g} s). This is about your rules, not the level."]
        else:
            stop = (f"the search stopped at {self.tools.plan_states:,} boards" if "boards" in (result.get("limit") or "")
                    else f"the search stopped after {self.tools.plan_seconds:g} s, at {result['explored']:,} boards")
            lines = [f"No plan of {result.get('complete_depth', 0)} moves or fewer under your rules ({stop}); "
                     "longer plans were not searched."]
        if none_line:
            lines.append(none_line)
        errors = result.get("errors") or []
        if errors:
            lines.append("error: " + "; ".join(errors))
        return lines[:3]

    def apply(self, reply: Reply) -> list[str]:
        """Install notes and rules, answer the query, then play the moves. Returns the moves asked for."""
        if reply.notes is not None:
            self.notes = reply.notes.strip()
            (self.workspace / "notes.md").write_text(self.notes + "\n", encoding="utf-8")
        self.imports = None
        if reply.rules is not None:
            code = reply.rules.strip("\n") + "\n"
            self.imports = scan(code)[0]  # recorded with the reply, so a run can be audited
            loaded = rules.run(code, "predict", 5, board=self.board, actions=[])
            if loaded.get("ok"):
                self.code, self.rules_error = code, ""
                (self.workspace / "rules.py").write_text(self.code, encoding="utf-8")
            else:  # a file that does not load never replaces the last one that did
                kept = "the one before is kept" if self.code else "no rule file is installed"
                self.rules_error = f"Your new rules.py did not load, so {kept}: {loaded.get('error', 'unknown error')}"
                (self.workspace / "rules_rejected.py").write_text(code, encoding="utf-8")
        if reply.notes is not None or reply.rules is not None:
            (self.workspace / WORLD_MODEL).write_text(
                f"# Notes\n\n{self.notes}\n\n# rules.py\n\n```python\n{self.code}```\n", encoding="utf-8")
        self.query_lines = movelog.query(self.moves, reply.query) if (reply.query and self.tools.movelog) else []
        self.since, self.stops = [], []
        if reply.unknown_moves:
            self.stops.append("not understood in <act>: " + " ".join(reply.unknown_moves[:8])
                              + (" (no move was played)" if not reply.moves else ""))
        asked = list(reply.moves)
        level = self.level
        for index, chunk in enumerate(self.chunks(asked)):
            if self.server.finished:
                self.stops.append(f"not played: {' '.join(chunk)}: the game session is over ({self.server.reason})")
                break
            if self.level != level:  # the model has not seen the new level yet
                if index and not any("the level ended" in stop for stop in self.stops):
                    self.stops.append(f"not played: {' '.join(chunk)}: the level ended before it")
                break
            before = len(self.stops)
            if chunk == ["PLAN"]:
                self.refresh()
                if self.plan and self.plan.get("found") and self.plan.get("plan"):
                    self.play(self.plan["plan"], self.plan.get("boards"), "the plan")
                else:
                    self.stops.append("PLAN: there is no plan to play (see the planner's report)")
            else:
                predicted = None
                if self.rules_active() and self.tools.player:
                    result = rules.predict(self.code, self.board, chunk)
                    predicted = result.get("boards") if result.get("ok") else None
                self.play(chunk, predicted)
            if len(self.stops) > before:
                break
        return asked

    @staticmethod
    def chunks(moves: list[str]):
        """Runs of plain actions, with each PLAN on its own."""
        run: list[str] = []
        for move in moves:
            if move == "PLAN":
                if run:
                    yield run
                    run = []
                yield ["PLAN"]
            else:
                run.append(move)
        if run:
            yield run

    def shown_reply(self, text: str) -> str:
        """The reply as shown again next time: rule-file and notes bodies left out (they are shown anyway)."""
        text = re.sub(r"<rules>.*?</rules>", "<rules>[installed; shown above]</rules>", text, flags=re.S | re.I)
        text = re.sub(r"<notes>.*?</notes>", "<notes>[installed; shown above]</notes>", text, flags=re.S | re.I)
        text = text.strip()
        return text if len(text) <= REPLY_LIMIT else text[:REPLY_LIMIT] + " [cut]"

    def picture(self) -> list[Path]:
        """The board picture sent with every call (switch ``picture``): the game server keeps frame.png current."""
        path = self.workspace / "frame.png"
        return [path] if self.tools.picture and path.is_file() else []

    def ask(self, instruction: str, thinking: bool = True):
        """One model reply; transient failures are retried by the caller's loop."""
        return self.session.turn(instruction, self.picture(), thinking=thinking)

    def over_limit(self) -> bool:
        records = getattr(self.session, "replies", None) or []
        return bool(records and records[-1].get("thinking_fail"))

    def fail_reason(self) -> str:
        limit = int(getattr(self.session, "thinking_fail_limit", 0) or 0)
        return f"thinking_over_{limit // 1000}k" if limit and limit % 1000 == 0 else "thinking_over_limit"

    def run(self) -> str:
        """Play until the game ends, the reply budget is spent, or the model stops playing."""
        failed = 0
        while not self.server.finished and self.replies < self.max_replies:
            self.refresh()
            if self.autoplay():
                continue
            state = self.render()
            result = self.ask(state)
            self.replies += 1
            if self.over_limit():  # Adam's rule: the run ends as a FAIL; nothing of this reply is played
                record = self.session.replies[-1]
                self.fail = fail.write(self.output, self.session, record, reply=self.replies, level=self.level + 1,
                                       moves_used=len(self.server.actions),
                                       limit=int(getattr(self.session, "thinking_fail_limit", 0) or 0))
                self.stops = [f"reply {self.replies} thought {record['thinking_tokens']:,} tokens, over the limit; "
                              "nothing of it was played"]
                self.record(result, Reply(), [], forced=False, error=self.fail_reason())
                return self.fail_reason()
            if result.timed_out:
                self.stops = [f"reply {self.replies}: {result.error or 'the wall-clock limit passed'}"]
                self.record(result, Reply(), [], forced=False, error=result.error or "wall-clock limit")
                return "wall_budget_exhausted"
            if result.error:
                failed += 1
                self.record(result, Reply(), [], forced=False, error=result.error)
                if failed >= FAILED_LIMIT:
                    raise RuntimeError(f"{failed} model calls failed in a row: {result.error}")
                continue
            failed = 0
            reply = parse(result.text)
            forced = False
            if reply.empty and not self.server.finished:
                forced = True
                self.record(result, reply, [], forced=False)
                result = self.ask(state + FORCE, thinking=False)
                self.replies += 1
                if result.timed_out:
                    self.stops = [f"reply {self.replies} (forced): {result.error or 'the wall-clock limit passed'}"]
                    self.record(result, Reply(), [], forced=True, error=result.error or "wall-clock limit")
                    return "wall_budget_exhausted"
                if result.error:  # a forced reply that fails counts as a failed call, with its error
                    failed += 1
                    self.record(result, Reply(), [], forced=True, error=result.error)
                    if failed >= FAILED_LIMIT:
                        raise RuntimeError(f"{failed} model calls failed in a row: {result.error}")
                    continue
                reply = parse(result.text)
            played_before = len(self.server.actions)
            asked = self.apply(reply)
            self.previous.append(self.shown_reply(result.text))
            self.thoughts.append("\n".join(event.get("text", "") for event in result.events
                                           if event.get("type") == "reasoning"))
            played = len(self.server.actions) - played_before
            self.idle = 0 if played else self.idle + 1
            self.record(result, reply, asked, forced=forced, played=played)
            if self.idle >= IDLE_LIMIT:
                return "agent_idle"
        if self.server.finished:
            return self.server.reason
        return "reply_budget_exhausted"

    def record(self, result, reply: Reply, asked: list[str], *, forced: bool, played: int = 0, error: str = "") -> None:
        info: dict[str, Any] = dict(self.session.replies[-1]) if getattr(self.session, "replies", None) else {}
        info.update({"reply": self.replies, "forced_action_reply": forced, "asked": asked, "played": played,
                     "moves_total": len(self.server.actions), "level": self.level,
                     "rules_updated": reply.rules is not None, "notes_updated": reply.notes is not None,
                     "rules_imports": getattr(self, "imports", None) if reply.rules is not None else None,
                     "query": reply.query, "stops": list(self.stops), "error": error or None})
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(info) + "\n")

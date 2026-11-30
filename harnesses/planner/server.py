"""The game server of the planner harness: the agentic baseline's GameServer plus check, plan and play.

``PlannerServer`` is a subclass of harnesses/agentic/agentic.py ``GameServer`` (that file is not
changed). ``do`` is answered exactly as the baseline answers it. On top:

- every move is kept (board before, action, board after, whether it completed a level);
- ``check`` runs the agent's rules.py on all of them; ``plan`` searches with it from the current board,
  or, when the agent's folder has a plan.py, runs that file's own ``plan(board)`` (its own search, with
  the built-in one as a helper) and replays the actions it returns with rules.py.
  Both use rules_worker.py (this folder): the rule file runs in a separate ``python -I`` process with a
  time limit, an empty environment and a best-effort sandbox (see that file).
- in auto-check mode (``per_level_check``, ``play_tool``, set by run.py) the check is not a tool: the
  session's hook runs it whenever rules.py changes (prompt.py). It reports this level's moves apart from
  the earlier levels' (one line), and ``play`` plays a list of actions in one request, stopping where
  rules.py has no rule, at the first board it predicts wrong, or when a level ends.
- ``continue_from``: the moves of a finished planner run are replayed and counted, and its
  planner_calls.jsonl goes on (``_continue``).
- each check, plan and play call is logged in planner_calls.jsonl. Check and plan cost no action.

Nothing here knows any game.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from harnesses.agentic.agentic import GameServer
from harnesses.agentic.continuation import carry_over, restore_game
from harnesses.planner import rules
from harnesses.planner.prompt import NEW_TILES
from game.grid import last_grid

RULES = "rules.py"
PLAN = "plan.py"
PLAN_STATES = 100_000
PLAN_SECONDS = 10
CHECK_SECONDS = 20

GAME_CLI = r'''"""The game. Usage: python game.py do ACTION | python game.py play ACTION... | python game.py check | python game.py plan"""
import json, sys, time, uuid
from pathlib import Path

WAIT = 900  # seconds without an answer before giving up (a long play list takes a while)
command = sys.argv[1] if len(sys.argv) > 1 else ""
if command not in ("do", "play", "check", "plan") or (len(sys.argv) < 3 if command == "play" else
                                                      len(sys.argv) != (3 if command == "do" else 2)):
    raise SystemExit(__doc__)
root = Path(__file__).resolve().parent / ".game"
name = uuid.uuid4().hex
(root / (name + ".tmp")).write_text(json.dumps({"command": command, "action": " ".join(sys.argv[2:])}))
(root / (name + ".tmp")).replace(root / (name + ".request"))
answer = root / (name + ".answer")
deadline = time.monotonic() + WAIT
while not answer.exists():
    if time.monotonic() > deadline:
        (root / (name + ".request")).unlink(missing_ok=True)
        print(f"game error: no answer from the game in {WAIT} seconds; the command may still have run.")
        sys.exit(1)
    time.sleep(0.05)
time.sleep(0.02)
reply = json.loads(answer.read_text())
answer.unlink()
print(reply["text"])
sys.exit(0 if reply["ok"] else 1)
'''


def cells(predicted: list, actual: list, limit: int = 6) -> str:
    """Where a predicted board differs from what happened, as (r,c) predicted->actual."""
    if len(predicted) != len(actual) or any(len(a) != len(b) for a, b in zip(predicted, actual)):
        return "a board of another size"
    diff = [f"({r},{c}) {p}->{a}" for r, (rp, ra) in enumerate(zip(predicted, actual))
            for c, (p, a) in enumerate(zip(rp, ra)) if p != a]
    return ("predicted vs real: " + ", ".join(diff[:limit]) + (f" and {len(diff) - limit} more" if len(diff) > limit else "")
            if diff else "the same board")


def check_text(result: dict, moves: list[dict]) -> str:
    if not result.get("ok"):
        return f"rules.py did not run: {result.get('error', 'unknown error')}"
    by_index = {move["i"]: move for move in moves}
    lines = []
    if result.get("stopped_at") is not None:
        lines.append(f"(the check stopped at move {result['stopped_at']}: rules.py is too slow; move "
                     f"{result['stopped_at']} and later were not checked)")
    checked, fit, wrong, errors = result["checked"], result["fit"], result["mismatch_count"], result["error_count"]
    if not checked and not wrong and not errors:
        lines.append(f"rules.py predicts none of the {len(moves)} moves yet (step returned None, or the move was RESET).")
    elif not wrong and not errors:
        lines.append(f"rules.py predicts all {checked} moves it has a rule for correctly. That does not prove it right.")
    else:
        if checked:
            lines.append(f"rules.py predicts {wrong} of the {checked} moves it has a rule for wrong."
                         + (" Earliest:" if wrong else ""))
        for item in result["mismatches"][:3]:
            move = by_index.get(item["i"])
            if move is not None:
                lines.append(f"  move {move['i']} {move['action']}: {cells(item['predicted'], move['after'])}")
        more = result["mismatch_moves"][3:]
        if more:
            lines.append("  also wrong: moves " + " ".join(str(i) for i in more[:15]) + (" ..." if len(more) > 15 else ""))
        if errors:
            lines.append(f"rules.py raised an error on {errors} move{'s' if errors != 1 else ''}. Earliest:")
        for item in result["errors"][:2]:
            lines.append(f"  move {item['i']} {item['action']}: error {item['error']}")
    if result.get("none_count"):
        lines.append(f"No rule (step returned None) for {result['none_count']} moves: "
                     + " ".join(str(i) for i in result["none_moves"]) + (" ..." if result["none_count"] > len(result["none_moves"]) else ""))
    if not result["won_defined"]:
        lines.append("rules.py has no won(board) yet, so plan has no goal to search for.")
    else:
        if result["won_false_at_win"]:
            lines.append("won() is False after moves that completed a level: moves "
                         + " ".join(str(i) for i in result["won_false_at_win"]))
        if result["won_true_no_win_count"]:
            n = result["won_true_no_win_count"]
            lines.append(f"won() is True on {n} board{'s' if n != 1 else ''} where the level went on: after moves "
                         + " ".join(str(i) for i in result["won_true_no_win"][:6]))
        for item in result["won_errors"][:1]:
            lines.append(f"won() error after move {item['i']}: {item['error']}")
    return "\n".join(lines)


def grid_rows(board: list) -> str:
    return "\n".join(" ".join(str(cell) for cell in row) for row in board)


def custom_plan_text(result: dict) -> str:
    """What the agent's own plan(board) in plan.py gave, replayed with rules.py."""
    printed = (result.get("printed") or "").strip()
    tail = [f"plan.py printed:\n{printed}"] if printed else []
    searches = result.get("searches") or []
    if searches:
        last = searches[-1]
        errors = list(last.get("errors") or []) + ([last["error"]] if last.get("error") else [])
        tail.append(f"search() called {result.get('search_count', len(searches))} time(s); the last one: "
                    + ("found a plan" if last.get("found") else "no plan" + (f" ({last['limit']})" if last.get("limit") else ""))
                    + f", {last.get('explored') or 0:,} boards" + (f"; error: {'; '.join(errors)}" if errors else ""))
    if not result.get("ok"):
        return "\n".join([result.get("error", "plan.py did not run")] + tail)
    if not result.get("found"):
        return "\n".join(["Your plan(board) in plan.py returned None: no plan."] + tail)
    plan = result["plan"]
    lines = [f"Your plan(board) in plan.py returned {len(plan)} action{'s' if len(plan) != 1 else ''}:\n{' '.join(plan)}"]
    if result.get("stop"):
        lines.append(f"rules.py cannot follow it: {result['stop']}.")
    elif result.get("won") is None:
        lines.append("rules.py follows it to the end; rules.py has no won(board) to test the last board.")
    else:
        lines.append("Under rules.py it ends on a board where won() is " + ("True." if result["won"] else
                     "False (not the goal: fine if it is a step towards it)."))
    if result.get("final") is not None:
        lines.append(("The board where rules.py stops:\n" if result.get("stop") else "The board where it ends:\n")
                     + grid_rows(result["final"]))
    if not result.get("stop"):
        lines.append("It follows your rules, which may be wrong. Play it with the do tool.")
    return "\n".join(lines + tail)


def earlier_text(result: dict, moves: list[dict]) -> str:
    """One line on the moves of the levels before this one."""
    head = f"Earlier levels (moves {moves[0]['i']}-{moves[-1]['i']}): "
    if not result.get("ok"):
        return head + f"rules.py did not run: {result.get('error', 'unknown error')}"
    parts = [f"{result['mismatch_count']} of the {result['checked']} moves it has a rule for predicted wrong"]
    if result.get("error_count"):
        parts.append(f"an error on {result['error_count']}")
    if result.get("none_count"):
        parts.append(f"no rule for {result['none_count']}")
    if result.get("stopped_at") is not None:
        parts.append(f"stopped at move {result['stopped_at']} (rules.py is too slow)")
    ends = sum(1 for move in moves if move["level_up"])
    if result.get("won_defined") and ends:
        parts.append(f"won() False at {len(result['won_false_at_win'])} of {ends} level ends")
    return head + "; ".join(parts) + ". Rules can differ between levels; plan needs this level right."


def level_check_text(result: dict | None, current: list[dict], before: dict, earlier: list[dict]) -> str:
    """The check of this level's moves, then one line on the earlier levels."""
    if not current:
        body = "This level: no move yet."
    else:
        body = f"This level (moves {current[0]['i']}-{current[-1]['i']}):\n" + check_text(result, current)
    return body + "\n" + earlier_text(before, earlier)


def play_text(played: list[str], asked: int, stop: str, observation: str, tiles: list[str] = ()) -> str:
    """``tiles``: the new-tile lines of the moves before the one whose observation is shown."""
    head = f"Played {len(played)} of {asked} action{'s' if asked != 1 else ''}" + (f": {' '.join(played)}" if played else "")
    return "\n".join([head] + ([f"Stopped: {stop}."] if stop else []) + list(tiles) + [observation])


def plan_text(result: dict) -> str:
    if result.get("custom"):
        return custom_plan_text(result)
    if not result.get("ok"):
        return f"rules.py did not run: {result.get('error', 'unknown error')}"
    if result.get("no_goal"):
        return "rules.py has no won(board) yet, so there is no goal to search for."
    if result.get("found"):
        plan = result["plan"]
        if not plan:
            return "won() is already True on the current board, but the level has not ended: the goal guess is wrong."
        return (f"Plan found ({len(plan)} actions, {result['explored']:,} boards searched):\n{' '.join(plan)}\n"
                "It follows your rules, which may be wrong. Play it with the do tool.")
    if result.get("exhausted"):
        reached = result["explored"]
        lines = [f"No plan: your rules reach {reached:,} board{'s' if reached != 1 else ''} from here and none satisfies "
                 f"won(). The search has no depth limit (it stops only at {PLAN_STATES:,} boards or {PLAN_SECONDS} s). "
                 "This is about your rules, not the level."]
    else:
        stop = (f"the search stopped at {PLAN_STATES:,} boards" if "boards" in (result.get("limit") or "")
                else f"the search stopped after {PLAN_SECONDS} s, at {result['explored']:,} boards")
        lines = [f"No plan of {result.get('complete_depth', 0)} actions or fewer under your rules ({stop}); longer plans "
                 "were not searched."]
    nones = result.get("nones") or {}
    if nones:
        lines.append("In the search step returned None for " + ", ".join(f"{a} ({n:,} times)" for a, n in nones.items())
                     + "; the planner cannot pass a None.")
    if result.get("errors"):
        lines.append("error: " + "; ".join(result["errors"]))
    return "\n".join(lines)


def parent_moves(parent: Path, max_steps: int) -> list[dict]:
    """The moves of the run to continue; ValueError if it has none, won the game or leaves no new moves."""
    path = parent / "transitions.jsonl"
    if not path.is_file():
        raise ValueError(f"{parent} has no moves to continue from")
    history = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not history:
        raise ValueError(f"{parent} has no moves to continue from")
    if history[-1]["after"]["state"] == "WIN":
        raise ValueError(f"{parent} already won the game")
    if len(history) >= max_steps:
        raise ValueError(f"--max-steps {max_steps} leaves no new moves after the parent's {len(history)}")
    return history


class PlannerServer(GameServer):
    # Set by run.py in auto-check mode: check this level's moves apart from the earlier ones, and play lists.
    per_level_check = False
    play_tool = False

    def __init__(self, env, workspace: Path, output_dir: Path, max_steps: int, *args,
                 continue_from: Path | None = None, **kwargs) -> None:
        # A parent that cannot be continued is refused before the baseline's server sets anything up.
        history = parent_moves(Path(continue_from), max_steps) if continue_from is not None else None
        super().__init__(env, workspace, output_dir, max_steps, *args, **kwargs)
        self.script.write_text(GAME_CLI, encoding="utf-8")  # the baseline's game.py, plus check and plan
        self.moves: list[dict] = []
        self.calls = {"check": 0, "plan": 0}
        self.log = self.output / "planner_calls.jsonl"
        if history is not None:
            try:
                self._continue(Path(continue_from), history)
            except Exception:
                shutil.rmtree(self.home, ignore_errors=True)  # the game script's folder; nothing will serve it
                raise

    def _continue(self, parent: Path, history: list[dict]) -> None:
        """Go on with the game of a finished run: its moves are replayed, counted and kept on record (also for
        check), with ``max_steps`` as the new total. Unlike the baseline's continuation, the parent may have
        used up its own budget. Its planner_calls.jsonl goes on, and the call counts with it."""
        self.frame = restore_game(self.env, self.frame, history)
        self.actions = [item["action"] for item in history]
        carry_over(parent, self.output, history)
        self.moves = [{"i": item["action_index"], "action": item["action"], "before": item["before"]["grid"],
                       "after": item["after"]["grid"],
                       "level_up": item["after"]["levels_completed"] > item["before"]["levels_completed"]}
                      for item in history]
        if (parent / "planner_calls.jsonl").is_file():  # the record goes on in the same file
            shutil.copyfile(parent / "planner_calls.jsonl", self.log)
            for line in self.log.read_text(encoding="utf-8").splitlines():
                try:
                    command = json.loads(line).get("command")
                except ValueError:  # a line cut short when the parent stopped
                    continue
                if command:
                    self.calls[command] = self.calls.get(command, 0) + 1
        self._save_picture()

    def _act(self, name: str, call) -> tuple[bool, str]:
        before, level = last_grid(self.frame.frame), self.frame.levels_completed
        ok, text = super()._act(name, call)
        self.moves.append({"i": len(self.actions), "action": name, "before": before, "after": last_grid(self.frame.frame),
                           "level_up": self.frame.levels_completed > level})
        return ok, text

    def level_moves(self) -> tuple[list[dict], list[dict]]:
        """(this level's moves, the earlier levels' moves): split after the last move that completed a level."""
        ends = [index for index, move in enumerate(self.moves) if move["level_up"]]
        cut = ends[-1] + 1 if ends else 0
        return self.moves[cut:], self.moves[:cut]

    def play(self, text: str) -> tuple[bool, str]:
        """Play a list of actions with do, one by one. With a rules.py, stop before a move it has no rule for
        and after the first move whose board is not the one it predicts; always stop when a level ends. RESET
        is played as do plays it; with a rules.py, the moves after it are predicted from the board it gives."""
        names = text.replace(",", " ").upper().split()
        if not names:
            return False, "play needs a list of actions, e.g. ACTION1 ACTION1 ACTION4"
        if self.finished or self.closed:
            return False, f"The game session is over ({self.reason}). No more actions."
        path = self.workspace / RULES
        code = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
        played, stop, observation, tiles = [], "", "", []
        predicted, start, note = [], 0, ""  # rules.py's boards for the moves from ``start`` to the next RESET
        for index, name in enumerate(names):
            number = len(self.actions) + 1  # the move's number in the run, as the checks count moves
            if code is not None and name != "RESET" and (index == 0 or names[index - 1] == "RESET"):
                end = names.index("RESET", index) if "RESET" in names[index:] else len(names)
                result = rules.predict(code, last_grid(self.frame.frame), names[index:end])
                if not result.get("ok") and not played:
                    return False, f"rules.py did not run, so nothing was played: {result.get('error', 'unknown error')}"
                if not result.get("ok"):
                    stop = f"rules.py did not run, so move {number} ({name}) was not played: {result.get('error')}"
                    break
                predicted, start = result["boards"], index
                note = f" ({result['error']})" if result.get("error") else ""
            if code is not None and name != "RESET" and index - start >= len(predicted):
                stop = f"rules.py has no rule for move {number} ({name}){note}; it was not played"
                break
            level = self.frame.levels_completed
            ok, observation = self.handle("do", name)
            if not ok:
                stop = f"move {number} ({name}) was refused: {observation.splitlines()[0].rstrip('.')}"
                break
            played.append(name)
            tiles += [(number, name, line) for line in observation.splitlines() if line.startswith(NEW_TILES)]
            if self.frame.levels_completed > level:
                stop = "" if index == len(names) - 1 else "the level ended"
                break
            if self.finished:
                stop = "" if index == len(names) - 1 else "the game is over"
                break
            if code is not None and name != "RESET":
                expected, real = predicted[index - start], last_grid(self.frame.frame)
                if real != expected and not (rules.same(code, [(expected, real)]).get("same") or [False])[0]:
                    stop = (f"after move {number} ({name}) the board is not what rules.py predicts: "
                            f"{cells(expected, real)}")
                    break
        self.calls["play"] = self.calls.get("play", 0) + 1
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"command": "play", "moves_used": len(self.actions), "asked": len(names),
                                     "played": len(played), "stop": stop, "checked": code is not None}) + "\n")
        observation = observation or self._status()
        # The observation shown is the last one: the new tile numbers of the moves before it are listed above it.
        earlier = list(dict.fromkeys(f"after move {number} ({name}): {line}" for number, name, line in tiles
                                     if line not in observation))
        return True, play_text(played, len(names), stop, observation, earlier)

    def handle(self, command: str, action: str) -> tuple[bool, str]:
        if command == "play":
            return self.play(action) if self.play_tool else (False, "There is no play command in this run.")
        if command not in ("check", "plan"):
            return super().handle(command, action)
        self.files.capture(len(self.actions), f"after {len(self.actions)} moves")
        if self.finished or self.closed:
            return False, f"The game session is over ({self.reason})."
        path = self.workspace / RULES
        if not path.is_file():
            return True, f"There is no {RULES} in your folder yet. Write one with step(board, action) and won(board)."
        code = path.read_text(encoding="utf-8", errors="replace")
        current, earlier = self.level_moves()
        if command == "check" and self.per_level_check and earlier:
            before = rules.check(code, earlier, seconds=CHECK_SECONDS)
            result = rules.check(code, current, seconds=CHECK_SECONDS) if current else before
            text = level_check_text(result if current else None, current, before, earlier)
        elif command == "check":
            result = rules.check(code, self.moves, seconds=CHECK_SECONDS)
            text = check_text(result, self.moves)
        else:
            actions = [a.name for a in (self.frame.available_actions or []) if a.name != "RESET"]
            own = self.workspace / PLAN
            plan_code = own.read_text(encoding="utf-8", errors="replace") if own.is_file() else None
            board = last_grid(self.frame.frame)
            start = current[0]["before"] if current else board  # where a RESET in plan.py's plan goes back to
            result = rules.plan(code, board, actions, PLAN_STATES, PLAN_SECONDS, plan_code, reset_board=start)
            text = plan_text(result)
            if self.play_tool:
                text = text.replace("Play it with the do tool.", "Play it with the play tool (the whole list in one call).")
        self.calls[command] += 1
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"command": command, "moves_used": len(self.actions), "rules_sha": rules.digest(code),
                                     "ok": result.get("ok"), "found": result.get("found"),
                                     "plan_length": len(result.get("plan") or []) if result.get("found") else None,
                                     "explored": result.get("explored"), "custom": bool(result.get("custom")),
                                     "text": text}) + "\n")
        return True, text

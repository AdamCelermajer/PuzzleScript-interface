"""The game server of the planner harness: the agentic baseline's GameServer plus check and plan.

``PlannerServer`` is a subclass of harnesses/agentic/agentic.py ``GameServer`` (that file is not
changed). ``do`` is answered exactly as the baseline answers it. On top:

- every move is kept (board before, action, board after, whether it completed a level);
- ``check`` runs the agent's rules.py on all of them; ``plan`` searches with it from the current board.
  Both use rules_worker.py (this folder): the rule file runs in a separate ``python -I`` process with a
  time limit, an empty environment and a best-effort sandbox (see that file).
- ``continue_from``: the moves of a finished planner run are replayed and counted, and its
  planner_calls.jsonl goes on (``_continue``).
- each check and plan call is logged in planner_calls.jsonl. Check and plan cost no action.

Nothing here knows any game.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from harnesses.agentic.agentic import GameServer
from harnesses.agentic.continuation import carry_over, restore_game
from harnesses.planner import rules
from game.grid import last_grid

RULES = "rules.py"
PLAN_STATES = 100_000
PLAN_SECONDS = 10
CHECK_SECONDS = 20

GAME_CLI = r'''"""The game. Usage: python game.py do ACTION | python game.py check | python game.py plan"""
import json, sys, time, uuid
from pathlib import Path

WAIT = 900  # seconds without an answer before giving up
command = sys.argv[1] if len(sys.argv) > 1 else ""
if command not in ("do", "check", "plan") or len(sys.argv) != (3 if command == "do" else 2):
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


def plan_text(result: dict) -> str:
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

    def handle(self, command: str, action: str) -> tuple[bool, str]:
        if command not in ("check", "plan"):
            return super().handle(command, action)
        self.files.capture(len(self.actions), f"after {len(self.actions)} moves")
        if self.finished or self.closed:
            return False, f"The game session is over ({self.reason})."
        path = self.workspace / RULES
        if not path.is_file():
            return True, f"There is no {RULES} in your folder yet. Write one with step(board, action) and won(board)."
        code = path.read_text(encoding="utf-8", errors="replace")
        if command == "check":
            result = rules.check(code, self.moves, seconds=CHECK_SECONDS)
            text = check_text(result, self.moves)
        else:
            actions = [a.name for a in (self.frame.available_actions or []) if a.name != "RESET"]
            result = rules.plan(code, last_grid(self.frame.frame), actions, PLAN_STATES, PLAN_SECONDS)
            text = plan_text(result)
        self.calls[command] += 1
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"command": command, "moves_used": len(self.actions), "rules_sha": rules.digest(code),
                                     "ok": result.get("ok"), "found": result.get("found"),
                                     "plan_length": len(result.get("plan") or []) if result.get("found") else None,
                                     "explored": result.get("explored"), "text": text}) + "\n")
        return True, text

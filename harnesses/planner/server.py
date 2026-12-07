"""The game server of planner: the agentic baseline's GameServer plus check and plan.

``do`` is answered exactly as the baseline answers it (harnesses/agentic/agentic.py, not changed). On top:
- every move is kept (board before, action, board after, whether it completed a level);
- ``check`` runs the player's rules.py on all of them, ``plan`` searches with it from the current board. Both run
  rules.py in a process of its own with a time limit and a best-effort sandbox (rules.py, rules_worker.py);
- each check and plan call is logged in planner_calls.jsonl. Neither costs an action.
The answers name the model's tools as prompt.py does (do_tool, planner_tool); the game script's commands stay
do, check and plan.
Nothing here knows any game.
"""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.agentic.agentic import GAME_CLI as BASE_CLI, GameServer
from harnesses.agentic.continuation import load_moves
from harnesses.planner import rules
from game.grid import last_grid

RULES = "rules.py"
PLAN_STATES = 100_000
PLAN_SECONDS = 10
CHECK_SECONDS = 20

# The baseline's game script, with two more commands (they take no argument).
GAME_CLI = (BASE_CLI
            .replace('"""The game. Usage: python game.py do ACTION"""',
                     '"""The game. Usage: python game.py do ACTION | python game.py check | python game.py plan"""')
            .replace('sys.argv[1] != "do"', 'sys.argv[1] not in ("do", "check", "plan")'))
assert GAME_CLI.count('("do", "check", "plan")') == 1 and GAME_CLI.count("game.py plan") == 1


def cells(predicted: list, actual: list, limit: int = 6) -> str:
    """Where a predicted board differs from what happened, as (r,c) predicted->actual."""
    if len(predicted) != len(actual) or any(len(a) != len(b) for a, b in zip(predicted, actual)):
        return "a board of another size"
    diff = [f"({r},{c}) {p}->{a}" for r, (rp, ra) in enumerate(zip(predicted, actual))
            for c, (p, a) in enumerate(zip(rp, ra)) if p != a]
    if not diff:
        return "the same board"
    more = f" and {len(diff) - limit} more" if len(diff) > limit else ""
    return "predicted vs real: " + ", ".join(diff[:limit]) + more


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
        lines.append(f"rules.py predicts none of the {len(moves)} moves yet "
                     "(step returned None, or the move was RESET).")
    elif not wrong and not errors:
        lines.append(f"rules.py predicts all {checked} moves it has a rule for correctly. "
                     "That does not prove it right.")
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
            lines.append("  also wrong: moves " + " ".join(str(i) for i in more[:15])
                         + (" ..." if len(more) > 15 else ""))
        if errors:
            lines.append(f"rules.py raised an error on {errors} move{'s' if errors != 1 else ''}. Earliest:")
        for item in result["errors"][:2]:
            lines.append(f"  move {item['i']} {item['action']}: error {item['error']}")
    if result.get("none_count"):
        lines.append(f"No rule (step returned None) for {result['none_count']} moves: "
                     + " ".join(str(i) for i in result["none_moves"])
                     + (" ..." if result["none_count"] > len(result["none_moves"]) else ""))
    if not result["won_defined"]:
        lines.append("rules.py has no won(board) yet, so planner_tool has no goal to search for.")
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
                "It follows your rules, which may be wrong. Play it with do_tool.")
    if result.get("exhausted"):
        reached = result["explored"]
        boards = f"{reached:,} board{'s' if reached != 1 else ''}"
        lines = [f"No plan: your rules reach {boards} from here and none satisfies won(). The search has no "
                 f"depth limit (it stops only at {PLAN_STATES:,} boards or {PLAN_SECONDS} s). "
                 "This is about your rules, not the level."]
    else:
        stop = (f"the search stopped at {PLAN_STATES:,} boards" if "boards" in (result.get("limit") or "")
                else f"the search stopped after {PLAN_SECONDS} s, at {result['explored']:,} boards")
        lines = [f"No plan of {result.get('complete_depth', 0)} actions or fewer under your rules ({stop}); "
                 "longer plans were not searched."]
    nones = result.get("nones") or {}
    if nones:
        lines.append("In the search step returned None for " + ", ".join(f"{a} ({n:,} times)" for a, n in nones.items())
                     + "; the planner cannot pass a None.")
    if result.get("errors"):
        lines.append("error: " + "; ".join(result["errors"]))
    return "\n".join(lines)


class PlannerServer(GameServer):
    def __init__(self, env, workspace: Path, output_dir: Path, max_steps: int, max_wall_seconds: float = 0,
                 stop_after_levels: int = 0, hide_budget: bool = False, parent: Path | None = None) -> None:
        super().__init__(env, workspace, output_dir, max_steps, max_wall_seconds, stop_after_levels, hide_budget, parent)
        self.script.write_text(GAME_CLI, encoding="utf-8")  # the baseline's game.py, plus check and plan
        # check_tool tests every move so far, a resumed run's earlier moves too (transitions.jsonl holds them all)
        self.moves: list[dict] = [
            {"i": row["action_index"], "action": row["action"], "before": row["before"]["grid"],
             "after": row["after"]["grid"], "level_up": row["after"]["levels_completed"] > row["before"]["levels_completed"]}
            for row in (load_moves(parent, max_steps) if parent is not None else [])]
        self.calls = {"check": 0, "plan": 0}
        self.log = self.output / "planner_calls.jsonl"

    def _act(self, name: str, call) -> tuple[bool, str]:
        before, level = last_grid(self.frame.frame), self.frame.levels_completed
        ok, text = super()._act(name, call)
        self.moves.append({"i": len(self.actions), "action": name, "before": before,
                           "after": last_grid(self.frame.frame), "level_up": self.frame.levels_completed > level})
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
            stream.write(json.dumps({"command": command, "moves_used": len(self.actions),
                                     "rules_sha": rules.digest(code), "ok": result.get("ok"),
                                     "found": result.get("found"),
                                     "plan_length": len(result.get("plan") or []) if result.get("found") else None,
                                     "explored": result.get("explored"), "text": text}) + "\n")
        return True, text

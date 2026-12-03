"""The game server of planner_lean: the agentic baseline's GameServer plus check, plan and play.

``do`` is answered as the baseline answers it. On top:
- every move is kept, and history/level-N.txt in the player's folder holds each level's start board and its moves;
- ``check`` runs rules.py's step() on this level's moves (in detail) and the earlier levels' (one line);
- ``plan`` runs plan(board) from plan.py and follows its actions with step(); the folder starts with plan.py and
  search.py (``PLAN_PY``, ``SEARCH_PY``);
- ``play`` plays the last plan ``plan`` returned, once, stopping early at a board rules.py predicted wrong or at a
  level end. A list of moves comes only from plan: ``play`` takes none.
The player's files run as ordinary Python in its folder, each call in a process of its own with a time limit
(runner.py). Calls are logged in planner_calls.jsonl. Nothing here knows any game.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from agents.base import CREDENTIAL_ENV
from harnesses.agentic.agentic import GAME_CLI as BASE_CLI, GameServer
from harnesses.planner_lean.prompt import NEW_TILES, PLAN_PY, SEARCH_PY
from game.grid import last_grid

RUNNER = Path(__file__).with_name("runner.py")
SECONDS = {"predict": 10, "check": 30, "plan": 30}

# The baseline's game script, with three more commands (they take no argument).
GAME_CLI = (BASE_CLI
            .replace('"""The game. Usage: python game.py do ACTION"""',
                     '"""The game. Usage: python game.py do ACTION | python game.py play|check|plan"""')
            .replace('sys.argv[1] != "do"', 'sys.argv[1] not in ("do", "play", "check", "plan")'))
assert GAME_CLI.count("play|check|plan") == 1 and GAME_CLI.count('"play", "check", "plan"') == 1


def rows(board: list) -> str:
    return "\n".join(" ".join(str(cell) for cell in row) for row in board)


def changes(before: list, after: list) -> str:
    """The cells that differ, as (r,c) before->after; "no change" when none does."""
    if len(before) != len(after) or any(len(a) != len(b) for a, b in zip(before, after)):
        return "a board of another size"
    diff = [f"({r},{c}) {b}->{a}" for r, (rb, ra) in enumerate(zip(before, after))
            for c, (b, a) in enumerate(zip(rb, ra)) if b != a]
    return ", ".join(diff) if diff else "no change"


def history_text(level: int, moves: list[dict]) -> str:
    lines = [f"Level {level}. Start board:", rows(moves[0]["before"]), "",
             "Moves (number, action: the cells that changed, (row,col) before->after):"]
    lines += [f"{m['i']} {m['action']}: " + ("level completed" if m["level_up"] else changes(m["before"], m["after"]))
              for m in moves]
    if moves[-1]["level_up"]:  # the game shows the next level at once: keep the board the winning move started from
        last = moves[-1]
        lines += ["", f"The board before move {last['i']}, the move that completed the level:", rows(last["before"])]
    return "\n".join(lines) + "\n"


def check_text(result: dict, moves: list[dict]) -> str:
    """This level's check, in detail."""
    if not result.get("ok"):
        return f"rules.py did not run: {result.get('error', 'unknown error')}"
    by_number = {move["i"]: move for move in moves}
    wrong, none, errors = result["wrong"], result["none"], result["errors"]
    lines = [f"This level's {len(moves)} moves: rules.py predicts {result['right']} right, {len(wrong)} wrong, and has "
             f"no rule for {len(none)}."]
    for item in wrong[:3]:
        move = by_number[item["i"]]
        diff = changes(item["predicted"], move["after"])
        lines.append(f"  move {move['i']} {move['action']}: predicted -> real: {diff}")
    if wrong[3:]:
        lines.append("  also wrong: moves " + " ".join(str(item["i"]) for item in wrong[3:18]))
    for item in errors[:2]:
        lines.append(f"  move {item['i']} {item['action']}: error {item['error']}")
    if none:
        lines.append("  no rule: moves " + " ".join(map(str, none[:15])) + ". Put your guesses for these into step(), "
                     "also unconfirmed ones: this check shows which are wrong.")
    return "\n".join(lines)


def earlier_text(result: dict, moves: list[dict]) -> str:
    """The earlier levels' check, in one line."""
    head = f"Earlier levels (moves {moves[0]['i']}-{moves[-1]['i']}): "
    if not result.get("ok"):
        return head + f"rules.py did not run: {result.get('error', 'unknown error')}"
    return head + f"rules.py predicts {result['right']} right, {len(result['wrong'])} wrong."


def plan_text(result: dict) -> str:
    """What plan(board) in plan.py gave, followed through rules.py."""
    printed = (result.get("printed") or "").strip()
    tail = [f"plan.py printed:\n{printed}"] if printed else []
    if not result.get("ok"):
        return "\n".join([f"plan.py did not run: {result.get('error', 'unknown error')}"] + tail)
    plan = result["plan"]
    if plan is None:
        return "\n".join(["plan(board) returned None: no plan."] + tail)
    lines = [f"plan(board) returned {len(plan)} action{'s' if len(plan) != 1 else ''}: {' '.join(plan)}"]
    if result["stop"]:
        lines.append(f"rules.py cannot follow it: {result['stop']}.")
    where = "Where rules.py stops:" if result["stop"] else "Where it ends under rules.py:"
    lines.append(f"{where}\n{rows(result['final'])}")
    if not result["stop"]:
        lines.append("It follows your rules, which may be wrong. Play it with play.")
    return "\n".join(lines + tail)


class LeanServer(GameServer):
    def __init__(self, env, workspace: Path, output_dir: Path, max_steps: int, *args, **kwargs) -> None:
        super().__init__(env, workspace, output_dir, max_steps, *args, **kwargs)
        self.script.write_text(GAME_CLI, encoding="utf-8")
        self.moves: list[dict] = []
        self.calls = {"check": 0, "plan": 0, "play": 0}
        self.log = self.output / "planner_calls.jsonl"
        self.ready: tuple[list[str], list] | None = None  # the last plan rules.py follows, and the board it starts on
        self.prediction: str | None = None  # whether rules.py predicted the last move (_act)
        actions = [action.name for action in (self.frame.available_actions or []) if action.name != "RESET"]
        for name, text in (("plan.py", PLAN_PY), ("search.py", SEARCH_PY.replace("__ACTIONS__", repr(actions)))):
            if not (self.workspace / name).exists():
                (self.workspace / name).write_text(text, encoding="utf-8")

    def run(self, task: str, **job) -> dict:
        """runner.py's answer for ``task``, run in the player's folder in a process of its own."""
        env = {key: value for key, value in os.environ.items()
               if key not in CREDENTIAL_ENV and not key.endswith("_KEY_FILE")}
        try:
            done = subprocess.run([sys.executable, "-B", str(RUNNER), task], input=json.dumps(job).encode("utf-8"),
                                  cwd=self.workspace, env=env, capture_output=True, timeout=SECONDS[task])
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"it did not finish within {SECONDS[task]} s"}
        try:
            return json.loads(done.stdout.decode("utf-8", errors="replace").rsplit("\n", 1)[-1])
        except ValueError:
            tail = done.stderr.decode("utf-8", errors="replace").strip().splitlines()[-1:] or ["no output"]
            return {"ok": False, "error": tail[0][:300]}

    def _act(self, name: str, call) -> tuple[bool, str]:
        """The baseline's move, recorded in history/, with a line saying whether rules.py predicted it
        (``self.prediction``: "right", "wrong", "none", or None when there was nothing to compare)."""
        before, level = last_grid(self.frame.frame), self.frame.levels_completed
        has_rules = (self.workspace / "rules.py").is_file() and name != "RESET"
        guess = self.run("predict", board=before, action=name) if has_rules else None
        ok, text = super()._act(name, call)
        after, level_up = last_grid(self.frame.frame), self.frame.levels_completed > level
        self.moves.append({"i": len(self.actions), "action": name, "before": before, "after": after,
                           "level": level + 1, "level_up": level_up})
        moves = [move for move in self.moves if move["level"] == level + 1]
        (self.workspace / "history").mkdir(exist_ok=True)
        history = self.workspace / "history" / f"level-{level + 1}.txt"
        history.write_text(history_text(level + 1, moves), encoding="utf-8")
        self.prediction = None
        if guess is None or level_up:  # (after a level end the board is the next level's)
            return ok, text
        if not guess.get("ok"):
            self.prediction, line = "none", f"rules.py: did not run: {guess.get('error')}"
        elif guess["board"] is None:
            self.prediction, line = "none", "rules.py: no rule for this move."
        elif guess["board"] == after:
            self.prediction, line = "right", "rules.py: predicted right."
        else:
            diff = changes(guess["board"], after)
            self.prediction, line = "wrong", f"rules.py: predicted wrong, predicted -> real: {diff}"
        return ok, f"{text}\n{line}"

    def _log(self, command: str, **fields) -> None:
        self.calls[command] += 1
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"command": command, "moves_used": len(self.actions), **fields}) + "\n")

    def level_moves(self) -> tuple[list[dict], list[dict]]:
        """(this level's moves, the earlier levels' moves)."""
        ends = [index for index, move in enumerate(self.moves) if move["level_up"]]
        cut = ends[-1] + 1 if ends else 0
        return self.moves[cut:], self.moves[:cut]

    def check(self) -> str:
        if not (self.workspace / "rules.py").is_file():
            return "There is no rules.py in your folder yet."
        current, earlier = self.level_moves()
        text = check_text(self.run("check", moves=current), current) if current else "No move on this level yet."
        if earlier:
            text += "\n" + earlier_text(self.run("check", moves=earlier), earlier)
        self._log("check", text=text)
        return text

    def plan(self) -> str:
        board, current = last_grid(self.frame.frame), self.level_moves()[0]
        result = self.run("plan", board=board, level_start=current[0]["before"] if current else board)
        text = plan_text(result)
        found = result.get("ok") and result.get("plan") is not None and not result.get("stop")
        self.ready = (result["plan"], board) if found else None
        self._log("plan", found=bool(found), plan_length=len(result.get("plan") or []), text=text)
        return text

    def play(self) -> tuple[bool, str]:
        """Play the last plan, once, move by move: stop after the first board rules.py predicted wrong, or when a
        level ends or the game is over."""
        if self.ready is None:
            return False, "There is no plan to play: write target() in plan.py and call plan."
        names, board = self.ready
        if last_grid(self.frame.frame) != board:
            return False, "The board has changed since the last plan: call plan again."
        self.ready = None
        played, stop, observation = [], "", ""
        new_tiles = []  # the new-tile lines of the moves before the last one, whose observation is shown
        for name in names:
            number, level = len(self.actions) + 1, self.frame.levels_completed
            ok, observation = self.handle("do", name)  # _act sets self.prediction
            if not ok:
                stop = f"move {number} ({name}) was refused: {observation.splitlines()[0]}"
                break
            played.append(name)
            if self.frame.levels_completed > level or self.finished:
                stop = "" if len(played) == len(names) else "the level ended"
                break
            if self.prediction in ("wrong", "none"):
                stop = f"move {number} ({name}) was not what rules.py predicted"
                break
            new_tiles += [f"after move {number}: {line}" for line in observation.splitlines()
                          if line.startswith(NEW_TILES)]
        self._log("play", asked=len(names), played=len(played), stop=stop)
        lines = [f"Played {len(played)} of the plan's {len(names)} moves" + (f": {' '.join(played)}" if played else "")]
        if stop:
            lines.append(f"Stopped: {stop}. Fix rules.py if needed, then plan again.")
        return True, "\n".join(lines + new_tiles + [observation or self._status()])

    def handle(self, command: str, action: str) -> tuple[bool, str]:
        if command not in ("check", "plan", "play"):
            return super().handle(command, action)
        if self.finished or self.closed:
            return False, f"The game session is over ({self.reason})."
        self.files.capture(len(self.actions), f"after {len(self.actions)} moves")
        if command == "play":
            return self.play()
        return True, self.check() if command == "check" else self.plan()

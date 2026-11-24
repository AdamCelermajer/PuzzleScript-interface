"""The game server of lean_oc: the agentic baseline's GameServer, plus the solver addition and the 15k rule.

``LeanOCServer`` is a subclass of frameworks/baseline/agentic.py ``GameServer`` (that file is not
changed). It records and answers moves exactly as the baseline does. On top:

- ``solver`` on (the addition under test; off = D1-plain): after every move it writes the current board
  to ``board.json`` and this level's moves (with the boards before and after) to ``moves.json`` in the
  agent's folder. At the start of each new level and after each surprising move (a move that changed
  nothing, or a board and action seen before that now gave another result) it runs the agent's own
  ``solve.py``, if the agent has written one, and adds its output to that move's observation. The
  harness runs the script; the agent only writes it (the audit: 64% of hand search came after the
  model had a search script it did not re-run, or fed a retyped board).
- The 15k rule (``FailState``): once a reply has thought more than the limit, the game is over
  (``reason`` ``thinking_over_15k``), every later move is refused and every later model call is refused
  by the recorder, so nothing of that reply is played. The fail files are written as in the lean
  framework (frameworks/lean/fail.py).

Nothing here knows any game.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from frameworks.baseline.agentic import GameServer
from frameworks.lean import fail as fail_files
from game.grid import last_grid
from harnesses.base import CREDENTIAL_ENV

SOLVER = "solve.py"
SOLVER_SECONDS = 60
SOLVER_OUTPUT = 3_000  # characters of the script's output shown (its end)
SOLVER_NOTE = (
    "\n\nYour folder also holds board.json (the current board, level and moves used) and moves.json (every move "
    "of this level, with the board before and after it); the harness rewrites both after every move. If you write a "
    "script that analyses the board or searches for a plan, save it as solve.py in your folder: the harness runs it "
    "for you (python solve.py, from your folder) at the start of every new level and after every surprising move (a "
    "move that changed nothing, or that gave a different result from the same board and action before), and shows "
    "its output after that move's observation.")


class FailState:
    """Shared by the game server and every model session of a run: has a reply passed the limit?"""

    def __init__(self, limit: int, output: Path) -> None:
        self.limit, self.output = limit, output
        self.fail: dict[str, Any] | None = None
        self.recorders: list = []

    @property
    def reason(self) -> str:
        return f"thinking_over_{self.limit // 1000}k" if self.limit % 1000 == 0 else "thinking_over_limit"

    def stop(self, record: dict[str, Any]) -> None:
        """Called by a StreamWatch (harnesses/lean.py) when a reply passes the limit."""
        if self.fail is not None:
            return
        for recorder in self.recorders:
            recorder.blocked = f"the run ended: a reply thought more than {self.limit:,} tokens"
        system, message = _request_text(record.get("body"))
        folder = self.output / "fail"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "prompt.md").write_text(f"# System prompt\n\n```\n{system}\n```\n\n# Last message of the "
                                          f"conversation\n\n```\n{message}\n```\n", encoding="utf-8")
        (folder / "thinking.txt").write_text(record.get("thinking") or "", encoding="utf-8")
        (folder / "why.md").write_text(fail_files.why(system, message, record.get("thinking") or "", record, self.limit),
                                       encoding="utf-8")
        self.fail = {"kind": record.get("kind"), "thinking_tokens": record.get("thinking_tokens"),
                     "estimated": bool(record.get("estimated")), "thinking_chars": record.get("thinking_chars"),
                     "thinking_chunks": record.get("thinking_chunks"), "generation": record.get("generation"),
                     "limit": self.limit, "files": ["fail/prompt.md", "fail/thinking.txt", "fail/why.md"]}


def _request_text(body: bytes | None) -> tuple[str, str]:
    """The system prompt and the last message of a chat-completions request, as text."""
    try:
        messages = json.loads(body or b"{}").get("messages") or []
    except ValueError:
        return "", ""

    def text(message: dict) -> str:
        content = message.get("content")
        if isinstance(content, list):
            return "\n".join(str(part.get("text", "[image]")) for part in content if isinstance(part, dict))
        return str(content or "")

    system = "\n".join(text(m) for m in messages if m.get("role") == "system")
    last = next((text(m) for m in reversed(messages) if m.get("role") != "system"), "")
    return system, last


class LeanOCServer(GameServer):
    def __init__(self, *args, solver: bool = False, state: FailState | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.solver, self.state = solver, state
        self.level_moves: list[dict] = []
        self.results: dict = {}  # (board, action) -> board after, for "another result than before"
        self.solver_log = self.output / "solver_runs.jsonl"
        if self.solver:
            self._write_files()

    # -- the 15k rule ---------------------------------------------------------------------------
    @property
    def finished(self) -> bool:
        return bool(self.state and self.state.fail) or super().finished

    @property
    def reason(self) -> str:
        if self.state and self.state.fail:
            return self.state.reason
        return super().reason

    # -- the solver addition -------------------------------------------------------------------
    def _act(self, name: str, call) -> tuple[bool, str]:
        before, level = last_grid(self.frame.frame), self.frame.levels_completed
        ok, text = super()._act(name, call)
        if not self.solver or self.level_target_reached:
            return ok, text
        after = last_grid(self.frame.frame)
        level_up = self.frame.levels_completed > level
        key = (json.dumps(before), name)
        another = key in self.results and self.results[key] != json.dumps(after)
        self.results.setdefault(key, json.dumps(after))
        if level_up:
            self.level_moves = []
            self.results = {}
        else:
            self.level_moves.append({"move": len(self.actions), "action": name, "before": before, "after": after,
                                     "nothing_changed": before == after})
        self._write_files()
        reason = ("a new level" if level_up else
                  "the move changed nothing" if name != "RESET" and before == after else
                  "the same board and action gave another result before" if another and name != "RESET" else "")
        if reason and (self.workspace / SOLVER).is_file():
            text += self._run_solver(reason)
        return ok, text

    def _write_files(self) -> None:
        frame = self.frame
        board = {"board": last_grid(frame.frame), "level": frame.levels_completed + 1, "levels": frame.win_levels,
                 "moves_used": len(self.actions), "moves_left": self.max_steps - len(self.actions)}
        (self.workspace / "board.json").write_text(json.dumps(board), encoding="utf-8")
        (self.workspace / "moves.json").write_text(json.dumps(self.level_moves), encoding="utf-8")

    def _run_solver(self, reason: str) -> str:
        env = {key: value for key, value in os.environ.items() if key not in CREDENTIAL_ENV and not key.endswith("_KEY_FILE")}
        started = time.monotonic()
        try:
            done = subprocess.run([sys.executable, SOLVER], cwd=self.workspace, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=SOLVER_SECONDS)
            output, code = done.stdout.decode("utf-8", errors="replace"), done.returncode
        except subprocess.TimeoutExpired as exc:
            output, code = (exc.stdout or b"").decode("utf-8", errors="replace") + f"\n[stopped after {SOLVER_SECONDS} s]", None
        shown = output.strip()
        if len(shown) > SOLVER_OUTPUT:
            shown = "[...]\n" + shown[-SOLVER_OUTPUT:]
        with self.solver_log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"move": len(self.actions), "reason": reason, "exit_code": code,
                                     "seconds": round(time.monotonic() - started, 2), "output": shown[:500]}) + "\n")
        status = "" if code == 0 else f", exit code {code}"
        return (f"\n\n[The harness ran your solve.py on the current board.json ({reason}{status}). It follows your "
                f"rules, which may be wrong; a failed search can mean a wrong rule. Output:]\n{shown or '(no output)'}")

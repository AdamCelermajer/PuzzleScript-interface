"""What the planner harness adds to the baseline prompt: one paragraph and two tools.

Everything else the player is told is harnesses/agentic/prompt.py, word for word (that file is not
changed): the same system prompt, the same ``do`` tool, the same observations.

Auto-check mode (``module(auto_check=True)``, chosen by run.py for an agent with the ``after_tool``
capability, e.g. lean-loop): there is no ``check`` tool. The session's ``after_tool`` hook hashes
rules.py after every tool call and, when it has changed, runs ``python <game script> check`` (the
check tool's own path, so it is counted and logged in planner_calls.jsonl) and appends the result
to that tool call's output. The paragraph says so; ``plan`` is unchanged.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import types
from pathlib import Path

from agents.base import CREDENTIAL_ENV
from harnesses.agentic import prompt as baseline_prompt

PLANNER_NOTE = (
    "\n\nYou also have two tools that use a rule file, rules.py, which you write in your folder:\n"
    "    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet\n"
    "    def won(board): True if the board completes the level\n"
    "check tests rules.py on every move so far. plan uses it to find the actions from the current board to a board "
    "where won() is True; play them with the do tool.\n"
    "Do not search for moves in your head: use plan. If it finds no plan, fix rules.py and try again.")
# The same note for an agent without tools: the commands are run with the game script.
PLANNER_NOTE_SCRIPT = (PLANNER_NOTE.replace("You also have two tools", "You also have two commands")
                       .replace("check tests", "python {script} check tests")
                       .replace("plan uses", "python {script} plan uses")
                       .replace("with the do tool", "with python {script} do ACTION"))
# The same note when rules.py is checked automatically (no check tool).
PLANNER_NOTE_AUTO = (
    "\n\nYou also have a tool that uses a rule file, rules.py, which you write in your folder:\n"
    "    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet\n"
    "    def won(board): True if the board completes the level\n"
    "rules.py is checked automatically on every move so far each time it changes; the result is shown under the "
    "tool call that changed it. plan uses it to find the actions from the current board to a board where won() is "
    "True; play them with the do tool.\n"
    "Do not search for moves in your head: use plan. If it finds no plan, fix rules.py and try again.")
AUTO_CHECK_HEAD = "[rules.py changed \u2014 automatic check]\n"
AUTO_CHECK_SECONDS = 120
TOOLS = [
    {"name": "check", "description": "Test rules.py on every move so far: which moves it predicts wrong, which it has "
                                     "no rule for, and whether won() holds where it should. Costs no action.",
     "command": ["python", "{script}", "check"]},
    {"name": "plan", "description": "Search with rules.py from the current board for the actions that reach a board "
                                    "won() accepts. Returns the plan, or why there is none. Costs no action.",
     "command": ["python", "{script}", "plan"]},
]


def system_prompt(driver: str, tools: bool, script: str = "", auto_check: bool = False) -> str:
    note = (PLANNER_NOTE_AUTO if auto_check else PLANNER_NOTE) if tools else PLANNER_NOTE_SCRIPT.format(script=script)
    return baseline_prompt.system_prompt(driver, tools, script) + note


def game_tools(driver: str, session, script: str, auto_check: bool = False) -> list[dict]:
    tools = baseline_prompt.game_tools(driver, session, script)
    if not tools:
        return []
    extra = [tool for tool in TOOLS if not (auto_check and tool["name"] == "check")]
    if auto_check:
        session.after_tool = auto_check_hook(session, script)
    return tools + [{**tool, "command": [part.format(script=script) for part in tool["command"]]} for tool in extra]


def auto_check_hook(session, script: str):
    """after_tool hook: when rules.py in the session's folder has changed since the last look, run the check."""
    seen = {"sha": None}

    def hook(name: str, arguments: dict, output: str) -> str | None:
        path = Path(session.workspace) / "rules.py"  # read now: the folder is set when the session starts
        try:
            sha = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        except OSError:
            return None
        changed, seen["sha"] = sha is not None and sha != seen["sha"], sha
        if not changed:
            return None
        # As the check tool runs: without any credential variable.
        env = {key: value for key, value in os.environ.items() if key not in CREDENTIAL_ENV and not key.endswith("_KEY_FILE")}
        try:
            done = subprocess.run(["python", script, "check"], cwd=session.workspace, env=env, capture_output=True,
                                  stdin=subprocess.DEVNULL, timeout=AUTO_CHECK_SECONDS)
            text = (done.stdout.decode("utf-8", errors="replace") + done.stderr.decode("utf-8", errors="replace")).strip()
        except (OSError, subprocess.SubprocessError) as exc:
            text = f"the check did not run: {type(exc).__name__}: {exc}"
        return AUTO_CHECK_HEAD + text

    return hook


def module(auto_check: bool = False) -> types.SimpleNamespace:
    """harnesses/agentic/prompt.py with the system prompt and the tools above swapped in."""
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    if auto_check:
        shim.system_prompt = lambda driver, tools, script="": system_prompt(driver, tools, script, auto_check=True)
        shim.game_tools = lambda driver, session, script: game_tools(driver, session, script, auto_check=True)
    else:
        shim.system_prompt, shim.game_tools = system_prompt, game_tools
    return shim

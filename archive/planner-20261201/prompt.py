"""What the planner harness adds to the baseline prompt: one paragraph and two tools, ``check`` and ``plan``.
Everything else the player is told is harnesses/agentic/prompt.py, word for word (that file is not changed):
the same system prompt, the same ``do`` tool, the same observations.
"""
from __future__ import annotations

import types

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
TOOLS = [
    {"name": "check", "description": "Test rules.py on every move so far: which moves it predicts wrong, which it has "
                                     "no rule for, and whether won() holds where it should. Costs no action.",
     "command": ["python", "{script}", "check"]},
    {"name": "plan", "description": "Search with rules.py from the current board for the actions that reach a board "
                                    "won() accepts. Returns the plan, or why there is none. Costs no action.",
     "command": ["python", "{script}", "plan"]},
]


def system_prompt(driver: str, tools: bool, script: str = "") -> str:
    note = PLANNER_NOTE if tools else PLANNER_NOTE_SCRIPT.format(script=script)
    return baseline_prompt.system_prompt(driver, tools, script) + note


def game_tools(driver: str, session, script: str) -> list[dict]:
    tools = baseline_prompt.game_tools(driver, session, script)
    if not tools:
        return []
    return tools + [{**tool, "command": [part.format(script=script) for part in tool["command"]]} for tool in TOOLS]


def module() -> types.SimpleNamespace:
    """harnesses/agentic/prompt.py with the system prompt and the tools above swapped in."""
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    shim.system_prompt, shim.game_tools = system_prompt, game_tools
    return shim

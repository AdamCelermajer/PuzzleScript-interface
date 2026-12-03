"""What planner tells the player: the 26 Nov 2026 planner prompt (OpenCode, check and plan on the player's own
rules.py) with the tools renamed (do_tool, check_tool, planner_tool), the planner_tool description saying how to
play its actions, and a stricter last paragraph.

Everything else is the agentic baseline (harnesses/agentic/prompt.py): the first paragraphs of the system prompt,
the observations, the first message and the final report. No hook after tool calls and no summary at a new level:
rules.py is checked when the player calls check_tool, and a full context is left to the agent (OpenCode's own
compaction).
"""
from __future__ import annotations

import types

from harnesses.agentic import prompt as baseline_prompt

RULE_FILE = (
    "You also have two tools that use a rule file, rules.py, which you write in your folder:\n"
    "    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet\n"
    "    def won(board): True if the board completes the level\n"
    "check_tool tests rules.py on every move so far. planner_tool uses rules.py to find the actions from the current "
    "board to a board where won() is True; play them with do_tool.\n")
RULES_OF_PLAY = (
    "Never search for moves in your thinking: don't trace paths, try move sequences or check a route step by step. "
    "Every sequence of moves you play comes from planner_tool. When you don't know what a move does, write your "
    "guess into step() in rules.py and call planner_tool. When planner_tool finds nothing, or its actions don't "
    "work, fix rules.py and call planner_tool again instead of working the moves out yourself. Play planner_tool's "
    "actions with do_tool exactly as given, without checking them in your head. The only moves you choose yourself "
    "are single moves to test a rule.")
SYSTEM_PROMPT = baseline_prompt.SYSTEM_PROMPT + "Play with do_tool.\n\n" + RULE_FILE + RULES_OF_PLAY

TOOLS = [
    {**baseline_prompt.TOOLS["agent"][0], "name": "do_tool"},
    {"name": "check_tool", "description": "Test rules.py on every move so far: which moves it predicts wrong, which it "
                                          "has no rule for, and whether won() holds where it should. Costs no action.",
     "command": ["python", "{script}", "check"]},
    {"name": "planner_tool", "description": "Search with rules.py from the current board for the actions that reach a "
                                            "board won() accepts. Returns the actions to play with do_tool, in order, "
                                            "or why there are none. Costs no action.",
     "command": ["python", "{script}", "plan"]},
]


def game_tools(driver: str, session, script: str) -> list[dict]:
    return [{**tool, "command": [part.format(script=script) for part in tool["command"]]} for tool in TOOLS]


def module() -> types.SimpleNamespace:
    """harnesses/agentic/prompt.py with the system prompt and the tools above swapped in."""
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    shim.system_prompt = lambda driver, tools, script="": SYSTEM_PROMPT
    shim.game_tools = game_tools
    return shim

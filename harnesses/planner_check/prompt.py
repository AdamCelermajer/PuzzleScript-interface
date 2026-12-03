"""What planner_check tells the player, in three setups (``SETUPS``):

- ``hook`` and ``tool``: the 26 Nov 2026 planner prompt with the tools renamed (do_tool, planner_tool, check_tool)
  and a stricter last paragraph; they differ only in how rules.py is checked. ``hook``: no check tool, after every
  tool call that changed rules.py the check runs and its result is added under that call (planner_loop's
  ``check_hook``); ``tool``: check_tool, called by the player when it wants. No summary at a new level: a full
  context is left to the agent (OpenCode's own compaction).
- ``nov26-summary``: the 26 Nov prompt and tools word for word (do, plan, check; from that run's recorded request),
  plus planner_loop's summary at each new level (``LEVEL_SUMMARY``, facts and guesses; do refused meanwhile).

Everything else is the agentic baseline (harnesses/agentic/prompt.py): the first paragraphs of the system prompt,
the observations, the first message and the final report.
"""
from __future__ import annotations

import types

from harnesses.agentic import prompt as baseline_prompt
from harnesses.planner_loop.prompt import PLAN_TOOL, check_hook, summary_hook

SETUPS = ("hook", "tool", "nov26-summary")
# The 26 Nov run's paragraph after "Play with the do tool.", word for word.
NOV26 = (
    "\n\nYou also have two tools that use a rule file, rules.py, which you write in your folder:\n"
    "    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet\n"
    "    def won(board): True if the board completes the level\n"
    "check tests rules.py on every move so far. plan uses it to find the actions from the current board to a board "
    "where won() is True; play them with the do tool.\n"
    "Do not search for moves in your head: use plan. If it finds no plan, fix rules.py and try again.")
CHECK_DESCRIPTION = ("Test rules.py on every move so far: which moves it predicts wrong, which it has no rule for, and "
                     "whether won() holds where it should. Costs no action.")  # the 26 Nov text
RULE_FILE = (
    "    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet\n"
    "    def won(board): True if the board completes the level\n")
TOOLS_LINE = {
    "hook": "You also have planner_tool, which uses a rule file, rules.py, that you write in your folder:\n",
    "tool": "You also have two tools that use a rule file, rules.py, which you write in your folder:\n",
}
CHECK_LINE = {
    "hook": "Each time rules.py changes, it is checked against every move so far; the result is shown under the tool "
            "call that changed it. ",
    "tool": "check_tool tests rules.py on every move so far. ",
}
PLANNER_LINE = ("planner_tool uses rules.py to find the actions from the current board to a board where won() is True; "
                "play them with do_tool.\n")
RULES_OF_PLAY = (
    "Never search for moves in your thinking: don't trace paths, try move sequences or check a route step by step. "
    "Every sequence of moves you play comes from planner_tool. When you don't know what a move does, write your "
    "guess into step() in rules.py and call planner_tool. When planner_tool finds nothing, or its actions don't "
    "work, fix rules.py and call planner_tool again instead of working the moves out yourself. Play planner_tool's "
    "actions with do_tool exactly as given, without checking them in your head. The only moves you choose yourself "
    "are single moves to test a rule.")


def system_prompt(setup: str) -> str:
    if setup == "nov26-summary":
        return baseline_prompt.system_prompt("agent", True) + NOV26
    return (baseline_prompt.SYSTEM_PROMPT + "Play with do_tool.\n\n" + TOOLS_LINE[setup] + RULE_FILE
            + CHECK_LINE[setup] + PLANNER_LINE + RULES_OF_PLAY)


DO_TOOL = {**baseline_prompt.TOOLS["agent"][0], "name": "do_tool"}
PLANNER_TOOL = {"name": "planner_tool", "description": "Search with rules.py from the current board for the actions "
                                                       "that reach a board won() accepts. Returns the actions, or why "
                                                       "there are none. Costs no action.",
                "command": ["python", "{script}", "plan"]}
CHECK_TOOL = {"name": "check_tool", "description": CHECK_DESCRIPTION, "command": ["python", "{script}", "check"]}
NOV26_TOOLS = [baseline_prompt.TOOLS["agent"][0], PLAN_TOOL,
               {"name": "check", "description": CHECK_DESCRIPTION, "command": ["python", "{script}", "check"]}]
# The game server's answers name the tools; with the new names here (planner_loop's server is not changed).
RENAMED = (("Play it with the do tool.", "Play it with do_tool."),
           ("so plan has no goal to search for", "so planner_tool has no goal to search for"))


def renamed(text: str, setup: str = "hook") -> str:
    if setup == "nov26-summary":  # the old names
        return text
    for old, new in RENAMED:
        text = text.replace(old, new)
    return text


def game_tools(check: str, session, script: str) -> list[dict]:
    if check == "nov26-summary":
        tools = NOV26_TOOLS
        session.after_tool = summary_hook(session)
    else:
        tools = [DO_TOOL, PLANNER_TOOL] + ([CHECK_TOOL] if check == "tool" else [])
    if check == "hook":
        session.after_tool = check_hook(session, script)
    return [{**tool, "command": [part.format(script=script) for part in tool["command"]]} for tool in tools]


def module(check: str) -> types.SimpleNamespace:
    """harnesses/agentic/prompt.py with the system prompt and the tools above swapped in."""
    if check not in SETUPS:
        raise ValueError(f"setup must be one of {', '.join(SETUPS)}, not {check!r}")
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    shim.system_prompt = lambda driver, tools, script="": system_prompt(check)
    shim.game_tools = lambda driver, session, script: game_tools(check, session, script)
    return shim

"""What planner tells the player: the 26 Nov 2026 planner (OpenCode, check and plan on the player's own rules.py)
with the tools renamed (do_tool, check_tool, planner_tool), the planner_tool description saying how to play its
actions, and the system prompt rewritten on 3 Dec 2026: learning the rules is the job, then the tools, rules.py and
a four-step way of playing (in the code since 7 Dec).

Everything else is the agentic baseline (harnesses/agentic/prompt.py): the first paragraphs of the system prompt,
the observations, the first message and the final report. No hook after tool calls and no summary at a new level:
rules.py is checked when the player calls check_tool, and a full context is left to the agent (OpenCode's own
compaction).
"""
from __future__ import annotations

import types

from harnesses.agentic import prompt as baseline_prompt

# After the baseline's paragraphs: the prompt approved on 3 Dec 2026. Until 7 Dec the code had the 26 Nov rule-file
# paragraph and a stricter version of its last line ("Never search for moves in your thinking: ...").
RULE_LEARNING = (
    "Your main job is to learn the game's rules: make rules.py predict every move. planner_tool turns correct rules "
    "into solutions, so you don't need to solve levels yourself.\n\n"
    "Tools:\n"
    "- do_tool: plays one action. Costs one action.\n"
    "- check_tool: runs rules.py on every move so far and shows which moves it predicts wrong. Free.\n"
    "- planner_tool: uses rules.py to find the actions from the current board to a board where won() is True. "
    "Free.\n\n"
    "rules.py is your model of the game, in your folder. A board is the grid, as a list of rows of numbers.\n"
    "    def step(board, action): the board after the action, or None if you don't know yet\n"
    "    def won(board): True if the board completes the level (your guess of the goal)\n\n"
    "How to play:\n"
    "1. If you don't know what an action does, play it once with do_tool and write what happened into step().\n"
    "2. After every change to rules.py, call check_tool and fix what it reports.\n"
    "3. To reach the goal, call planner_tool and play its actions with do_tool, in order.\n"
    "4. If planner_tool finds nothing, or a move does not do what rules.py predicted, fix rules.py (step or won) "
    "and go back to 2.\n\n"
    "Don't work out routes in your thinking: finding routes is planner_tool's job.")
SYSTEM_PROMPT = baseline_prompt.SYSTEM_PROMPT + RULE_LEARNING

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

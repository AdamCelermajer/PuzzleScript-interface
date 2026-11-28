"""What the model is told: the system prompt (fixed for a run) and the state (rebuilt every call).

There is no conversation: every call is the system prompt plus one message holding the whole
state (rule file, notes, board, the harness's reports, the previous reply without its thinking).
Only the parts of the tools that are switched on are described and shown. Nothing here names a
game, an object or a rule.

``rules`` sets what the rule file is. ``optional`` (the default since 24 Nov): the model keeps prose
notes and may write rules.py whenever it wants; the checker, the planner and the stop at a wrong
prediction work only once a loadable rules.py with won() exists, and no prompt line asks for one.
``required``: the Stage 1 setup, where the prompt asks for a rule file and the tools are always shown.
"""
from __future__ import annotations

from dataclasses import dataclass

INTRO = """You are playing an unknown grid puzzle game. Complete as many levels as you can within your move budget.

Each message shows the game status, the current board and reports from the harness. The board is a grid of numbers, one number per kind of tile you can see; the numbers mean nothing by themselves. A cell is written (r,c): row r from the top, column c from the left, both from 0.{picture} The actions listed in the status (ACTION1, ACTION2, ...) are opaque: learn what they do by trying them. RESET restarts the current level. Every action, RESET included, costs one move.

Your job is the part only you can do: guess the rules of the game and the goal of a level, and decide what to try. The harness does the bookkeeping{search} for you:
- It plays the moves you give, in order, and stops early when a level ends{surprise}.
{tool_lines}
{memory}"""

TOOL_LINES = {
    "changes": "- After every move it says what changed: which tile moved where, every other changed cell as (r,c) old->new, \"nothing changed\", or \"same board as before move N\".",
    "checker": "- It replays your rule file on every recorded move and lists the moves it predicts wrong, earliest first.",
    "planner": "- It searches with your rules from the current board for moves to a board your won() accepts, and shows the plan before you start thinking. It tries every sequence of moves, shortest first, until it has seen {states:,} boards or {seconds:g} seconds. Do not search for moves in your head: if there is no plan, fix or extend the rules and let the planner search again.",
    "untried": "- It lists actions you have never tried on this level or with the tiles now on screen.",
}

RULES = """

Rule file (rules.py), plain Python:
    def step(board, action):
        # return the board after `action` as a new list of rows, or None if you have no rule for it yet
    def won(board):
        # return True if this board completes the level (your guess of the goal)
board[r][c] is an int. Do not change the board you are given. Optional: {actions}view(board) (returns the board as it should be compared with what happened, e.g. with tiles you consider irrelevant replaced). Helpers you can use without import: copy(board), find(board, *ids) -> [(r, c), ...], count(board, *ids), inside(board, r, c).
Try the actions first. Write step() once you have seen what they do; return None for what you have no rule for yet (a None never stops a sequence of moves). Add won() when you have evidence for a goal, and leave it out until then. A move is cheap: test a guess by playing it instead of proving it. Write rules.py once, in your answer, not in your thinking.
Rules that fit every move so far can still be wrong.{no_plan}"""

REPLY = """

Reply format: think, then write one or more of these blocks.
<act>ACTION1 ACTION1 ACTION4*3</act> moves to play now, in order (ACTION4*3 = three times). To learn what actions do, try several in one reply; the harness reports what each one did.{plan_act}
<rules>...the whole of rules.py...</rules> replaces your rule file{rules_effect}.
<notes>...</notes> replaces your notes: confirmed facts, your goal guess, open questions, what to test next. Keep them short.{query}
Play at least one move in most replies."""

# rules = "optional": the same game description, notes first, the rule file offered, not asked for.
JOB_OPTIONAL = """Your job is the part only you can do: work out the rules of the game and the goal of a level, and decide what to try. The harness does the bookkeeping for you:
- It plays the moves you give, in order, and stops early when a level ends.
{tool_lines}
{memory}"""
RULE_TOOL_OPTIONAL = ("- If you write a rule file (rules.py, below) with step() and won(), it also {uses}.")
RULES_OPTIONAL = """

Rule file (optional), rules.py, plain Python:
    def step(board, action):
        # return the board after `action` as a new list of rows, or None if you have no rule for it yet
    def won(board):
        # return True if this board completes the level (your guess of the goal)
board[r][c] is an int. Do not change the board you are given. Optional: {actions}view(board) (returns the board as it should be compared with what happened, e.g. with tiles you consider irrelevant replaced). Helpers you can use without import: copy(board), find(board, *ids) -> [(r, c), ...], count(board, *ids), inside(board, r, c).
Rules that fit every move so far can still be wrong.{no_plan}"""
REPLY_OPTIONAL = """

Reply format: think, then write one or more of these blocks.
<act>ACTION1 ACTION1 ACTION4*3</act> moves to play now, in order (ACTION4*3 = three times). To learn what actions do, try several in one reply; the harness reports what each one did.{plan_act}
<notes>...</notes> replaces your notes: what you have learned about the rules, your goal guess, open questions, what to test next. Keep them short.
<rules>...the whole of rules.py...</rules> (optional) installs or replaces your rule file.{query}
A move is cheap: test a guess by playing it instead of proving it.
Play at least one move in most replies."""

PICTURE = " A picture of the current board is attached to each message; it shows the same cells as the grid."
QUERY = "\n<query>move 12 | moves 10-20 | action ACTION3 | tile 5</query> looks up the move log; the answer is shown next time."


@dataclass
class Tools:
    """Switches: each tool can be turned off on its own for an experiment."""
    changes: bool = True      # change report as event lines (off: only the actions are listed)
    checker: bool = True      # rule checker over every recorded move, run automatically
    planner: bool = True      # breadth-first planner with the model's rules, run automatically
    player: bool = True       # a move sequence stops at the first move the rules predicted wrong
    untried: bool = True      # untried-action report
    movelog: bool = True      # <query> blocks
    autoplay: bool = False    # play a found plan without asking the model first
    plan_states: int = 100_000
    plan_seconds: float = 10
    recent: int = 1           # earlier replies (text only, no thinking) shown again
    picture: bool = True      # the board picture (frame.png) with every call, as the old runs could see it
    keep_thinking: int = 0    # earlier replies whose thinking is shown again (0: old thinking is dropped)
    rules: str = "optional"   # "optional": prose notes first, rules.py if the model wants; "required": Stage 1


def memory(keep_thinking: int, rules: str = "required") -> str:
    kept = ("Your thinking is not kept between messages." if not keep_thinking else
            "Only the thinking of your last reply is kept." if keep_thinking == 1 else
            f"Only the thinking of your last {keep_thinking} replies is kept.")
    if rules == "optional":
        return kept + " Your notes and the harness's reports are your memory, and they are shown to you every time."
    return kept + " Your rule file, your notes and the harness's reports are your memory, and they are shown to you every time."


def system_prompt_optional(tools: Tools) -> str:
    """rules = "optional": notes are the memory; the rule file and the tools that use it are offered."""
    uses = []
    if tools.checker:
        uses.append("replays it on every recorded move and lists the moves it predicts wrong")
    if tools.planner:
        uses.append(f"searches with it from the current board for moves to a board won() accepts (every sequence of "
                    f"moves, shortest first, up to {tools.plan_states:,} boards or {tools.plan_seconds:g} seconds)")
    if tools.player:
        uses.append("stops a sequence of moves at the first move it predicted wrong")
    lines = [TOOL_LINES[name] for name in ("changes", "untried") if getattr(tools, name)]
    if uses:
        lines.append(RULE_TOOL_OPTIONAL.format(uses=", ".join(uses[:-1]) + (", and " if len(uses) > 1 else "") + uses[-1]))
    intro = INTRO.split("Your job is the part only you can do")[0]
    text = intro.format(picture=PICTURE if tools.picture else "") + JOB_OPTIONAL.format(
        tool_lines="\n".join(lines), memory=memory(tools.keep_thinking, "optional"))
    text += RULES_OPTIONAL.format(actions="ACTIONS = [...] (the actions the planner may use; default: all except RESET) and "
                                  if tools.planner else "",
                                  no_plan=' "No plan" means your rules allow no plan from this board, not that the level '
                                          'cannot be done.' if tools.planner else "")
    text += REPLY_OPTIONAL.format(plan_act=" When the planner has found a plan, <act>PLAN</act> plays it." if tools.planner else "",
                                  query=QUERY if tools.movelog else "")
    return text


def system_prompt(tools: Tools) -> str:
    if tools.rules == "optional":
        return system_prompt_optional(tools)
    lines = [TOOL_LINES[name].format(states=tools.plan_states, seconds=tools.plan_seconds)
             for name in ("changes", "checker", "planner", "untried") if getattr(tools, name)]
    text = INTRO.format(search=" and the search" if tools.planner else "",
                        surprise=", or at the first move whose result your rules did not predict" if tools.player else "",
                        tool_lines="\n".join(lines), memory=memory(tools.keep_thinking),
                        picture=PICTURE if tools.picture else "")
    text += RULES.format(actions="ACTIONS = [...] (the actions the planner may use; default: all except RESET) and "
                         if tools.planner else "", no_plan=' "No plan" means your rules allow no plan from this board, not that the level '
                                 'cannot be done.' if tools.planner else "")
    effects = [name for name, on in (("checked on every move", tools.checker), ("the planner runs again", tools.planner)) if on]
    text += REPLY.format(plan_act=" <act>PLAN</act> plays the planner's plan." if tools.planner else "",
                         rules_effect=(" (" + " and ".join(effects) + " right away, so <rules>...</rules><act>PLAN</act> "
                                       "works in one reply)" if tools.planner else
                                       " (" + " and ".join(effects) + ")" if effects else ""),
                         query=QUERY if tools.movelog else "")
    return text


def section(title: str, body: str) -> str:
    return f"# {title}\n{body.rstrip()}"

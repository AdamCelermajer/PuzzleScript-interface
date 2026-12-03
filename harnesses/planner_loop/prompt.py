"""What planner_loop tells the player: the planner run of 29 Nov 2026 on lean-loop (4/4 Modality levels).

On top of the agentic baseline (harnesses/agentic/prompt.py, unchanged):
- the system prompt gets two paragraphs, the picture (``PICTURE_NOTE``) and the rule file (``NOTE``);
- every observation gets the picture's real size and tile size just before the grid;
- the tools are the baseline's ``do`` plus ``plan`` (no check tool);
- two after-tool hooks: when rules.py has changed, the check runs (``python game.py check``) and its result is
  added under that tool call; when a ``do`` completes a level and the game goes on, the agent is asked for a
  summary (``LEVEL_SUMMARY``), which then replaces its history, followed by the next level's board.
The texts are those of the 29 Nov run, word for word (its recorded requests), except the level summary instruction
(``LEVEL_SUMMARY``, changed on 1 and 2 Dec 2026) and the last lines of ``NOTE`` (2 Dec 2026: was "Do not search for
moves in your head: use plan. If it finds no plan, fix rules.py and try again.").
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import types
from pathlib import Path

from agents.base import CREDENTIAL_ENV
from game.grid import last_grid
from harnesses.agentic import prompt as baseline_prompt

PICTURE_NOTE = (
    "\n\nThe picture: frame.png is redrawn after every action and shows the same board as the grid, tile for tile: "
    "grid cell (row r, column c) is the square tile at row r, column c of the picture. Each observation gives the "
    "picture's size and the size of one tile in pixels. Each number in the grid stands for one tile's picture, "
    "which can show several things on one tile, such as the player standing on a floor.")
NOTE = (
    "\n\nKeep your hypotheses about the game's rules in a rule file, rules.py, in your folder:\n"
    "    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet\n"
    "    def won(board): True if the board completes the level (your guess of the goal)\n"
    "Write rules.py from your first moves and update it whenever you learn or suspect something new: every "
    "hypothesis about what an action does goes into step(), every guess of the goal into won(), not only into "
    "notes.\n"
    "Each time rules.py changes, it is checked automatically against every move so far: the result (which moves "
    "it predicts wrong, which it has no rule for, whether won() fits) is shown under the tool call that changed it. "
    "Use it to test your hypotheses.\n"
    "plan uses rules.py to find the actions from the current board to a board where won() is True; play them with "
    "the do tool.\n"
    "Never plan moves in your thinking. Don't trace paths, try move sequences or check a route step by step. Every "
    "route you play comes from plan. When you don't know what a move does, write your guess into step() in rules.py "
    "and call plan. When plan finds no plan, or its plan doesn't work, fix rules.py and call plan again; don't work "
    "the moves out yourself. Play plan's actions with do as given, without checking them in your head. The only "
    "moves you choose yourself are single moves to test a rule.")
PLAN_TOOL = {"name": "plan", "description": "Search with rules.py from the current board for the actions that reach a "
                                            "board won() accepts. Returns the plan, or why there is none. Costs no "
                                            "action.",
             "command": ["python", "{script}", "plan"]}
CHECK_HEAD = "[rules.py changed — automatic check]\n"
CHECK_SECONDS = 120
# The one change from the 29 Nov run: that summary ended with a list of open questions ("identify tile 9:
# hypotheses (a), (b), (c)...") and "update rules.py ... before using plan()", and the next turn reasoned 37k tokens
# about them without a tool call. Was: "Write what you know about the game's rules and goal that will still hold on
# the next level, and what is in your folder; leave out this level's details. No planning and no move search."
LEVEL_SUMMARY = (
    "Level completed. Your conversation so far is about to be replaced by your own summary. Write what you know "
    "about the game that will still hold on the next level: each rule marked as verified, with the moves that showed "
    "it, or as a guess, and the goal as you understand it. Write facts and guesses only: no plan for the next level, "
    "no list of questions to work out, no move search. First bring the files in your folder up to date with your "
    "tools (do is not available here); then reply with the summary as text. On the next level, a guess of the goal "
    "goes into won() and plan tests it.")
# The 29 Nov text, word for word from that run's recorded request: ``--summary old`` (the control).
LEVEL_SUMMARY_OLD = (
    "Level completed. Your conversation so far is about to be replaced by your own summary. Write what you know "
    "about the game's rules and goal that will still hold on the next level, and what is in your folder; leave out "
    "this level's details. No planning and no move search.")
SUMMARIES = {"facts": LEVEL_SUMMARY, "old": LEVEL_SUMMARY_OLD}
LEVEL_SUMMARY_THEN = "The game goes on. Current observation (the next level):\n"
LEVEL_COMPLETED = re.compile(r"LEVEL COMPLETED \((\d+)/(\d+)\)")


def picture_line(frame) -> str:
    """The picture's real size and its tile size, e.g. "picture: frame.png, 700×420 px = 5×3 tiles of 140×140 px"."""
    picture = getattr(frame, "rendered_frame", None)
    width, height = getattr(picture, "width", None), getattr(picture, "height", None)
    if not width or not height:
        return ""
    grid = last_grid(frame.frame)
    rows, columns = len(grid), len(grid[0]) if grid else 0
    if rows and columns and width % columns == 0 and height % rows == 0 and width // columns == height // rows:
        tile = width // columns
        return f"picture: frame.png, {width}×{height} px = {columns}×{rows} tiles of {tile}×{tile} px"
    return f"picture: frame.png, {width}×{height} px"


def with_picture(text: str, frame) -> str:
    """``text`` with the picture line just before its grid."""
    line = picture_line(frame)
    if not line or "\ngrid:\n" not in text:
        return text
    head, tail = text.split("\ngrid:\n", 1)
    return f"{head}\n{line}\ngrid:\n{tail}"


def check_hook(session, script: str):
    """After every tool call: when rules.py has changed since the last look, run the check and return its result.
    The first look is when the session starts, so a rules.py already there (a continued run) is not a change."""
    seen = {"sha": None}

    def sha() -> str | None:
        path = Path(session.workspace) / "rules.py"
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

    start = session.start

    def start_then_look(*args, **kwargs):
        started = start(*args, **kwargs)
        seen["sha"] = sha()
        return started

    session.start = start_then_look

    def hook(name: str, arguments: dict, output: str) -> str | None:
        now = sha()
        changed, seen["sha"] = now is not None and now != seen["sha"], now
        if not changed:
            return None
        env = {key: value for key, value in os.environ.items()
               if key not in CREDENTIAL_ENV and not key.endswith("_KEY_FILE")}
        try:
            done = subprocess.run(["python", script, "check"], cwd=session.workspace, env=env, capture_output=True,
                                  stdin=subprocess.DEVNULL, timeout=CHECK_SECONDS)
            text = (done.stdout + done.stderr).decode("utf-8", errors="replace").strip()
        except (OSError, subprocess.SubprocessError) as exc:
            text = f"the check did not run: {type(exc).__name__}: {exc}"
        return CHECK_HEAD + text

    return hook


def summary_hook(session):
    """After every do: when it completed a level and the game goes on, ask for a summary before the next call;
    the newest do observation (the next level's board) follows it."""
    last = {"observation": ""}

    def hook(name: str, arguments: dict, output: str) -> None:
        if name != "do":
            return None
        last["observation"] = output
        done = LEVEL_COMPLETED.search(output)
        if done and int(done[1]) < int(done[2]) and "game is over" not in output:
            session.request_summary(LEVEL_SUMMARY, lambda: LEVEL_SUMMARY_THEN + last["observation"])
        return None

    return hook


def game_tools(driver: str, session, script: str) -> list[dict]:
    hooks = [check_hook(session, script), summary_hook(session)]
    session.after_tool = lambda *call: "\n\n".join(text for text in (hook(*call) for hook in hooks) if text) or None
    plan = {**PLAN_TOOL, "command": [part.format(script=script) for part in PLAN_TOOL["command"]]}
    return baseline_prompt.game_tools(driver, session, script) + [plan]


def module() -> types.SimpleNamespace:
    """harnesses/agentic/prompt.py with the system prompt, the tools and the observations above swapped in."""
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    shim.system_prompt = lambda driver, tools, script="": (baseline_prompt.system_prompt(driver, tools, script)
                                                           + PICTURE_NOTE + NOTE)
    shim.game_tools = game_tools
    shim.first_message = lambda max_steps, start_level, frame: with_picture(
        baseline_prompt.first_message(max_steps, start_level, frame), frame)
    shim.observation = lambda frame, *args, **kwargs: with_picture(baseline_prompt.observation(frame, *args, **kwargs),
                                                                   frame)
    return shim

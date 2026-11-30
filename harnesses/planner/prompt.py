"""What the planner harness adds to the baseline prompt.

Default mode (``module()``): one paragraph and two tools, ``check`` and ``plan``; everything else the player
is told is harnesses/agentic/prompt.py, word for word (that file is not changed): the same system prompt,
the same ``do`` tool, the same observations.

Auto-check mode (``module(auto_check=True)``, chosen by run.py for an agent with the ``after_tool``
capability, e.g. lean-loop): the tools are do, ``plan`` and ``play`` (a list of actions in one call), no
``check``. The session's ``after_tool`` hook hashes rules.py after every tool call and, when it has changed
since the session started or since the last look, runs ``python <game script> check`` (the check
command's own path, so it is counted and logged in planner_calls.jsonl) and appends the result to that tool
call's output. The paragraph says so and describes plan.py, the model's own search. Auto-check mode also
explains the picture (``PICTURE_NOTE``), puts its real size and tile size in every observation
(``picture_line``) and names a tile number new to the run under the grid (``new_tiles``; a continued run
is seeded with the parent's numbers through the module's ``seed_tiles``).

Level summary (auto-check mode, agent with the ``context_summary`` capability, e.g. lean-loop): when a
``do`` completes a level and the game goes on, the hook asks the agent to summarize its history before
its next call (``LEVEL_SUMMARY_PROMPT``); the history is replaced by that summary followed by the newest
``do`` observation, i.e. the next level's board. The folder (rules.py, notes) stays as it is.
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
    "the play tool, the whole list in one call: it stops early where rules.py has no rule, at the first board "
    "rules.py predicts wrong, or when a level ends.\n"
    "You can also write your own search in plan.py, in your folder: def plan(board) returns a list of actions (or "
    "None). When plan.py exists, the plan tool runs it instead of the built-in search, with everything in "
    "rules.py at hand plus search(board, goal, heuristic=None): the built-in search from board to a board where "
    "goal(board) is True (your goal, e.g. a step towards won()), trying lowest moves-so-far + heuristic(board) first; "
    "it returns the actions or None. Each search() call stops at 100,000 boards, all of them share 10 s, and "
    "plan.py is stopped after 20 s. The plan tool "
    "then plays your actions through rules.py and shows the board where they end and whether won() holds there; "
    "what plan.py prints is shown. Delete plan.py to use the built-in search again.\n"
    "rules.py and plan.py may import only math, itertools, functools, collections, heapq, re, random, copy, "
    "operator, string, dataclasses, typing, statistics, bisect, enum, fractions, decimal, json and time (the clock); "
    "they cannot use files, processes or the network.\n"
    "Do not search for moves in your head: use plan. If it finds no plan, fix rules.py and try again.")
# Auto-check mode also explains the picture: a paragraph in the system prompt and a line with its real size
# in every observation (``picture_line``), placed just before the grid.
PICTURE_NOTE = (
    "\n\nThe picture: frame.png is redrawn after every action and shows the same board as the grid, tile for tile: "
    "grid cell (row r, column c) is the square tile at row r, column c of the picture. Each observation gives the "
    "picture's size and the size of one tile in pixels. Each number in the grid stands for one tile's picture, "
    "which can show several things on one tile, such as the player standing on a floor.")
AUTO_CHECK_HEAD = "[rules.py changed \u2014 automatic check]\n"
AUTO_CHECK_SECONDS = 120
# Asked at a new level; the history is then replaced by the reply plus the next level's observation.
LEVEL_SUMMARY_PROMPT = (
    "Level completed. Your conversation so far is about to be replaced by your own summary. Write what you know "
    "about the game's rules and goal that will still hold on the next level, and what is in your folder; leave out "
    "this level's details. No planning and no move search.")
LEVEL_SUMMARY_THEN = "The game goes on. Current observation (the next level):\n"
LEVEL_COMPLETED = re.compile(r"LEVEL COMPLETED \((\d+)/(\d+)\)")
NEW_TILES = "new tile number"  # how the line naming tile numbers new to the run starts (``new_tiles``)
# Auto-check mode only: a list of actions in one call (PlannerServer.play).
PLAY_TOOL = {"name": "play", "description": "Play a list of actions in one call, e.g. ACTION1 ACTION1 ACTION4 (RESET "
                                            "too). Stops early where rules.py has no rule, at the first board rules.py "
                                            "predicts wrong, or when a level ends. Returns what was played and the "
                                            "new observation. Costs one action per move played.",
             "argument": "actions", "argument_description": "the actions, separated by spaces",
             "command": ["python", "{script}", "play"]}
TOOLS = [
    {"name": "check", "description": "Test rules.py on every move so far: which moves it predicts wrong, which it has "
                                     "no rule for, and whether won() holds where it should. Costs no action.",
     "command": ["python", "{script}", "check"]},
    {"name": "plan", "description": "Search with rules.py from the current board for the actions that reach a board "
                                    "won() accepts. Returns the plan, or why there is none. Costs no action.",
     "command": ["python", "{script}", "plan"]},
]


def system_prompt(driver: str, tools: bool, script: str = "", auto_check: bool = False) -> str:
    note = (PICTURE_NOTE + PLANNER_NOTE_AUTO if auto_check else PLANNER_NOTE) if tools else PLANNER_NOTE_SCRIPT.format(script=script)
    return baseline_prompt.system_prompt(driver, tools, script) + note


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


def game_tools(driver: str, session, script: str, auto_check: bool = False) -> list[dict]:
    tools = baseline_prompt.game_tools(driver, session, script)
    if not tools:
        return []
    extra = [tool for tool in TOOLS if not (auto_check and tool["name"] == "check")] + ([PLAY_TOOL] if auto_check else [])
    if auto_check:
        hooks = [auto_check_hook(session, script)]
        if level_summary(session):
            hooks.append(level_summary_hook(session))
        session.after_tool = chain(hooks)
    return tools + [{**tool, "command": [part.format(script=script) for part in tool["command"]]} for tool in extra]


def level_summary(session) -> bool:
    """The history is summarized at every new level when the agent can summarize on request."""
    return "context_summary" in getattr(session, "capabilities", frozenset())


def chain(hooks: list):
    """One after_tool hook running ``hooks`` in order; their texts are joined by a blank line."""
    def hook(name: str, arguments: dict, output: str) -> str | None:
        texts = [text for text in (each(name, arguments, output) for each in hooks) if text]
        return "\n\n".join(texts) or None

    return hook


def level_summary_hook(session):
    """after_tool hook: when a do completes a level and the game goes on, ask for a summary before the next
    call; the newest do observation (the next level's board, or later moves on it) follows the summary."""
    last = {"observation": ""}

    def hook(name: str, arguments: dict, output: str) -> None:
        if name not in ("do", "play"):
            return None
        last["observation"] = output
        done = LEVEL_COMPLETED.search(output)
        if done and int(done[1]) < int(done[2]) and "game is over" not in output:
            session.request_summary(LEVEL_SUMMARY_PROMPT, lambda: LEVEL_SUMMARY_THEN + last["observation"])
        return None

    return hook


def rules_sha(session) -> str | None:
    path = Path(session.workspace) / "rules.py"
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def auto_check_hook(session, script: str):
    """after_tool hook: when rules.py in the session's folder has changed since the last look, run the check.
    The first look is when the session starts (its folder is set then): a rules.py already there (a continued
    run, a new session) is not reported as changed."""
    seen = {"sha": None}
    start = getattr(session, "start", None)
    if callable(start):
        def start_then_look(*args, **kwargs):
            started = start(*args, **kwargs)
            try:
                seen["sha"] = rules_sha(session)
            except OSError:
                pass
            return started

        session.start = start_then_look

    def hook(name: str, arguments: dict, output: str) -> str | None:
        try:
            sha = rules_sha(session)  # read now: the folder is set when the session starts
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


def new_tiles(seen: set, frame) -> str:
    """A line naming the tile numbers on this board never seen before in the run (and adds them to ``seen``)."""
    grid = last_grid(frame.frame)
    places: dict[int, list[str]] = {}
    for r, row in enumerate(grid):
        for c, value in enumerate(row):
            if value not in seen:
                places.setdefault(value, []).append(f"({r},{c})")
    seen.update(places)
    if not places:
        return ""
    return NEW_TILES + ("s" if len(places) > 1 else "") + ", never seen before: " + "; ".join(
        f"{value} at {' '.join(cells[:4])}" + (f" and {len(cells) - 4} more" if len(cells) > 4 else "")
        for value, cells in sorted(places.items()))


def with_new_tiles(text: str, seen: set, frame) -> str:
    line = new_tiles(seen, frame)
    return f"{text}\n{line}" if line else text


def module(auto_check: bool = False) -> types.SimpleNamespace:
    """harnesses/agentic/prompt.py with the system prompt and the tools above swapped in."""
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    if auto_check:
        shim.system_prompt = lambda driver, tools, script="": system_prompt(driver, tools, script, auto_check=True)
        shim.game_tools = lambda driver, session, script: game_tools(driver, session, script, auto_check=True)
        seen: set = set()  # tile numbers shown so far: a number new to the run is named under the grid

        def first_message(max_steps, start_level, frame):
            new_tiles(seen, frame)  # the first board: every number is new, none is named
            return with_picture(baseline_prompt.first_message(max_steps, start_level, frame), frame)

        def observation(frame, *args, **kwargs):
            if not seen:
                new_tiles(seen, frame)
            return with_new_tiles(with_picture(baseline_prompt.observation(frame, *args, **kwargs), frame), seen, frame)

        def seed_tiles(grids) -> None:
            """Count the numbers on these boards (a continued run: the parent's) as seen."""
            seen.update(value for grid in grids for row in grid for value in row)

        shim.observation, shim.first_message, shim.seed_tiles = observation, first_message, seed_tiles
    else:
        shim.system_prompt, shim.game_tools = system_prompt, game_tools
    return shim

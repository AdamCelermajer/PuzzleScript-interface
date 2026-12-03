"""What planner_lean tells the player, on top of the agentic baseline (harnesses/agentic/prompt.py, unchanged).

- The system prompt gets two paragraphs: the picture (``PICTURE_NOTE``) and the rule file, the check, the
  history, plan and play (``NOTE``).
- Every observation gets the picture's real size before the grid and a line naming tile numbers new to the
  run under it.
- The tools are the baseline's ``do`` plus ``plan`` and ``play``.
- Two after-tool hooks: when rules.py has changed, the check runs (``python game.py check``) and its result
  is added under that tool call; when a move completes a level and the game goes on, the agent is asked for a
  summary (``LEVEL_SUMMARY``), which then replaces its history. A summary because the context is full is
  asked with ``CONTEXT_SUMMARY``.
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
    "\n\nYou are an experimenter learning an unknown game: you write down what you believe as code, test it against "
    "what happened, and let the search find the moves. Your job is to pass each level this way.\n"
    "Your folder holds ordinary Python files that import each other as usual, and you can run them yourself:\n"
    "- rules.py: def step(board, action) returns the board after the action (a new list of rows). A move that "
    "changes nothing returns the board unchanged.\n"
    "- plan.py: def target(board) is True on the boards you want to reach, and plan(board) returns the actions to "
    "get there. It starts with search() from search.py.\n"
    "- search.py: the search plan.py uses. Read it; change it if you need another search.\n"
    "- history/level-N.txt: each level's start board and every move on it with the cells it changed. The game "
    "writes it.\n"
    "Tools: do plays one move, and its result says whether rules.py predicted it. plan runs plan(board) and shows "
    "where its moves lead under rules.py. play plays the last plan, and stops at the first move rules.py predicted "
    "wrong. Each time rules.py changes, it is checked against every move so far.\n"
    "How to work:\n"
    "1. Play a few moves with do to see what they do.\n"
    "2. Write what you think they do into step(), guesses too. Fix the moves the checks show wrong; change only "
    "those, and never empty the file.\n"
    "3. Put your best guess of where to go into target(), even when you are not sure, and call plan.\n"
    "4. play the plan. When play stops, fix rules.py and plan again.\n"
    "do is for single moves, to see what they do; to get anywhere, use plan and play. Do not search for moves in "
    "your head.")
# The player's folder starts with these two files (server.py); search.py gets the game's actions.
PLAN_PY = '''from rules import step
from search import search


def target(board):
    return False  # True on the boards you want to reach


def plan(board):
    return search(board, step, target)
'''
SEARCH_PY = '''"""search(board, step, target): the shortest list of actions from board to a board where
target(board) is True, following step(board, action). Breadth-first; it gives up after LIMIT boards.
When it finds nothing it prints why."""
from collections import deque

ACTIONS = __ACTIONS__  # this game's actions
LIMIT = 100_000


def search(board, step, target, actions=ACTIONS, limit=LIMIT):
    if target(board):
        return []
    seen = {str(board)}
    queue = deque([(board, [])])
    no_rule = {}  # action -> how often step() returned None for it
    while queue:
        current, path = queue.popleft()
        for action in actions:
            after = step([list(row) for row in current], action)
            if after is None:
                no_rule[action] = no_rule.get(action, 0) + 1
                continue
            if str(after) in seen:
                continue
            if target(after):
                return path + [action]
            if len(seen) >= limit:
                print(f"search: gave up after {limit:,} boards")
                return None
            seen.add(str(after))
            queue.append((after, path + [action]))
    print(f"search: step() reaches {len(seen):,} boards from here and target() is True on none of them"
          + (f"; step() returned None for {no_rule}" if no_rule else ""))
    return None
'''
LEVEL_SUMMARY = (
    "Level completed. Your conversation so far is about to be replaced by your own summary. Write what you know "
    "about the game that will still hold on the next level. Mark each rule as verified, naming the moves that show "
    "it (history/ in your folder has every move), or as a guess. history/ shows the board before the move that "
    "completed the level: say what that move did that ended it, as your guess for target() on the next level. Then "
    "say which files in your folder are out of date. No planning and no move search.")
CONTEXT_SUMMARY = (
    "Your context is full. Write a short summary for yourself to continue from: what you know about the game, each "
    "rule marked as verified, naming the moves that show it (history/ in your folder has every move), or as a "
    "guess; the current state; what you were trying; and which files in your folder are out of date. No planning "
    "and no move search.")
LEVEL_SUMMARY_THEN = "The game goes on. Current observation (the next level):\n"
LEVEL_COMPLETED = re.compile(r"LEVEL COMPLETED \((\d+)/(\d+)\)")
CHECK_HEAD = "[rules.py changed — check]\n"
CHECK_SECONDS = 120
NEW_TILES = "new tile number"
TOOLS = [
    {"name": "plan", "description": "Run plan(board) from plan.py and show where its actions lead under rules.py. "
                                    "Costs no action.",
     "command": ["python", "{script}", "plan"]},
    {"name": "play", "description": "Play the last plan plan returned, move by move. Costs one action per move "
                                    "played.",
     "command": ["python", "{script}", "play"]},
]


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
    line = picture_line(frame)
    if not line or "\ngrid:\n" not in text:
        return text
    head, tail = text.split("\ngrid:\n", 1)
    return f"{head}\n{line}\ngrid:\n{tail}"


def new_tiles(seen: set, frame) -> str:
    """A line naming the tile numbers on this board never seen before in the run (and adds them to ``seen``)."""
    places: dict[int, list[str]] = {}
    for r, row in enumerate(last_grid(frame.frame)):
        for c, value in enumerate(row):
            if value not in seen:
                places.setdefault(value, []).append(f"({r},{c})")
    seen.update(places)
    if not places:
        return ""
    return NEW_TILES + ("s" if len(places) > 1 else "") + ", never seen before: " + "; ".join(
        f"{value} at {' '.join(cells[:4])}" + (f" and {len(cells) - 4} more" if len(cells) > 4 else "")
        for value, cells in sorted(places.items()))


def check_hook(session, script: str):
    """After every tool call: if rules.py changed since the last look, run the check and return its result.
    The folder starts without a rules.py, so the first rules.py written is a change."""
    seen = {"sha": None}

    def hook(name: str, arguments: dict, output: str) -> str | None:
        path = Path(session.workspace) / "rules.py"
        now = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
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
    """After every do or play: when a level was completed and the game goes on, ask for a summary before the next
    call; the newest observation (the next level's board) follows it."""
    last = {"observation": ""}

    def hook(name: str, arguments: dict, output: str) -> None:
        if name not in ("do", "play"):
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
    session.summary_prompt = CONTEXT_SUMMARY
    return baseline_prompt.game_tools(driver, session, script) + [
        {**tool, "command": [part.format(script=script) for part in tool["command"]]} for tool in TOOLS]


def module() -> types.SimpleNamespace:
    """harnesses/agentic/prompt.py with the system prompt, tools and observations above swapped in."""
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    seen: set = set()  # tile numbers shown so far

    def first_message(max_steps, start_level, frame):
        new_tiles(seen, frame)  # the first board: every number is new, none is named
        return with_picture(baseline_prompt.first_message(max_steps, start_level, frame), frame)

    def observation(frame, *args, **kwargs):
        text = with_picture(baseline_prompt.observation(frame, *args, **kwargs), frame)
        line = new_tiles(seen, frame)
        return f"{text}\n{line}" if line else text

    shim.system_prompt = lambda driver, tools, script="": (baseline_prompt.system_prompt(driver, tools, script)
                                                           + PICTURE_NOTE + NOTE)
    shim.game_tools, shim.first_message, shim.observation = game_tools, first_message, observation
    return shim

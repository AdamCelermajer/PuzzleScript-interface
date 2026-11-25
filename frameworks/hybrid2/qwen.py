"""The two narrow questions the hybrid2 controller asks Qwen, and the code that checks the answers.

- **Same object** (perception): which tile numbers on the board show the same object in different
  pictures (facing, shading, standing on something). Code refits with each group merged and keeps it
  only if more recorded moves are explained or predicted right and none that was explained is lost.
- **Goal** (closed choice): code lists the goals of the goal language it can make for this board and
  that the recorded boards have not ruled out; Qwen picks up to 3 letters, most likely first. Its picks
  only reorder the list: every goal code would try is still tried, so Qwen on is a superset of Qwen off.

Each prompt is built by code from the world model; nothing here knows any game.
"""
from __future__ import annotations

import json
import re
from typing import Any

from frameworks.hybrid2 import goals as goal_language
from frameworks.hybrid2.model import AGENT, Model

SYSTEM = ("You help a program that plays a grid puzzle game it does not know. The program has found out by "
          "experiment how things move. You answer one question about the game with a short JSON object, in "
          "the format asked, and nothing else.")


def render(board: list[list[int]]) -> str:
    width = max(2, max(len(str(x)) for row in board for x in row))
    head = "c   " + " ".join(f"{c:>{width}}" for c in range(len(board[0])))
    rows = [f"r{r:<2} " + " ".join(f"{x:>{width}}" for x in row) for r, row in enumerate(board)]
    return "\n".join([head] + rows)


def legend_lines(model: Model, board: list[list[int]]) -> list[str]:
    """What the program found out, in plain words, from the model alone."""
    lines = []
    kinds: dict[str, list[int]] = {}
    for tile, mover in sorted(model.mover_of.items()):
        kinds.setdefault(mover, []).append(tile)

    def pictures(mover: str) -> str:
        shown = sorted(((g, t) for (m, g), t in model.show.items() if m == mover), key=lambda gt: str(gt[0]))
        return ", ".join(f"{t} on floor {g}" for g, t in shown)

    agent = kinds.get(AGENT, [])
    if agent:
        lines.append(f"- The player (moved by the arrow actions): tile{'s' if len(agent) > 1 else ''} "
                     f"{', '.join(map(str, agent))}" + (" (one object in several pictures)" if len(agent) > 1 else ""))
    for mover, tiles in sorted(kinds.items()):
        if mover == AGENT:
            continue
        lines.append(f"- Things that moved when the player moved: tiles {', '.join(map(str, tiles))} (one kind of thing"
                     + (f"; {pictures(mover)})" if pictures(mover) else ")"))
    if model.floors:
        lines.append(f"- Floor tiles (the player or things stood on them): {', '.join(map(str, sorted(model.floors)))}")
    on_board = {x for row in board for x in row}
    known = set(model.mover_of) | set(model.floors) | {t for group in model.animated for t in group}
    other = sorted(on_board - known)
    if other:
        lines.append(f"- Tiles not walked on or moved yet (unknown; not necessarily walls): {', '.join(map(str, other))}")
    for group in model.animated:
        lines.append(f"- Tiles {', '.join(map(str, group))} are one tile that changes picture by itself")
    if model.repeat:
        lines.append("- A move slides on until something blocks it")
    return lines


LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWX"


def goal_prompt(model: Model, board: list[list[int]], level: int, levels: int, moves: int, confirmed: list[str],
                options: list[str]) -> str:
    parts = [f"Level {level} of {levels}. The board as tile numbers (row 0 is the top row; the picture shows the "
             f"same board, one number per cell):", render(board), "", f"What the program found out ({moves} moves so far):"]
    parts += legend_lines(model, board)
    if confirmed:
        parts.append("- Earlier levels ended when: " + "; ".join(confirmed))
    parts += ["", "Conditions the program can check (none of them has been true yet on a board where the level went on):"]
    parts += [f"{LETTERS[i]}: {text}" for i, text in enumerate(options)]
    parts += ["", "Question: which of these conditions most likely ends this level? Judge from the picture what "
              "the objects are. Pick 1 to 3 letters, most likely first. Answer with JSON only:", '{"pick": ["B", "A"]}']
    return "\n".join(parts)


def goal_text(goal: goal_language.Goal) -> str:
    """A goal in plain words for the prompt."""
    things = " or ".join(map(str, goal.things))
    places = " or ".join(map(str, goal.places))
    return {"all_on": f"every {things} stands on a {places}", "all_covered": f"every {places} has a {things} on it",
            "some_on": f"a {things} stands on a {places}", "none_left": f"no {things} is left on the board"}[goal.kind]


def parse_pick(text: str, n: int) -> tuple[list[int], str]:
    data = json_object(text)
    if not isinstance(data, dict) or not isinstance(data.get("pick"), list):
        return [], "no JSON object with a pick list"
    out: list[int] = []
    for item in data["pick"][:3]:
        letter = str(item).strip().upper()[:1]
        index = LETTERS.find(letter) if letter else -1
        if 0 <= index < n and index not in out:
            out.append(index)
    return out, "" if out else "no letter of the list"


def same_prompt(model: Model, board: list[list[int]], level: int, levels: int) -> str:
    parts = [f"Level {level} of {levels}. The board as tile numbers (row 0 is the top row; the picture shows the "
             f"same board, one number per cell):", render(board), "", "What the program found out:"]
    parts += legend_lines(model, board)
    parts += ["", "In this game one object can show as different tile numbers: the player facing another way, a "
              "box on another floor, a floor cell shaded by the wall or object above it, an object drawn with a "
              "border that depends on its neighbours.",
              "Question: which tile numbers on this board show the same object? Give groups of 2 or more tile "
              "numbers (at most 4 groups); an empty list if none. Answer with JSON only:",
              '{"same": [[3, 9], [4, 8, 10]]}']
    return "\n".join(parts)


def parse_same(text: str, board_tiles: set[int]) -> tuple[list[list[int]], str]:
    data = json_object(text)
    if not isinstance(data, dict) or not isinstance(data.get("same"), list):
        return [], "no JSON object with a same list"
    out: list[list[int]] = []
    for group in data["same"][:4]:
        if not isinstance(group, list):
            continue
        try:
            tiles = sorted({int(t) for t in group})
        except (TypeError, ValueError):
            continue
        if len(tiles) >= 2 and all(t in board_tiles for t in tiles):
            out.append(tiles)
    return out, ""


def json_object(text: str) -> Any:
    """The first JSON object in a reply (fenced or bare); None if there is none."""
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = [fenced.group(1)] if fenced else []
    start = text.find("{")
    if start >= 0:
        depth = 0
        for index in range(start, len(text)):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start:index + 1])
                    break
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    return None


def parse_goals(text: str) -> tuple[list[goal_language.Goal], str]:
    data = json_object(text)
    if not isinstance(data, dict) or not isinstance(data.get("goals"), list):
        return [], "no JSON object with a goals list"
    out = [goal for goal in (goal_language.parse(item) for item in data["goals"][:3]) if goal is not None]
    return out, "" if out else "no goal fits the schema"

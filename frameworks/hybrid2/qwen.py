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
    known = set(model.mover_of) | set(model.floors)
    other = sorted(on_board - known)
    if other:
        lines.append(f"- Tiles not walked on or moved yet (unknown; not necessarily walls): {', '.join(map(str, other))}")
    return lines


LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWX"


def goal_prompt(model: Model, board: list[list[int]], level: int, levels: int, moves: int, confirmed: list[str],
                options: list[str]) -> str:
    parts = board_lines(board, level, levels) + ["", f"What the program found out ({moves} moves so far):"]
    parts += legend_lines(model, board)
    if confirmed:
        parts.append("- Earlier levels ended when: " + "; ".join(confirmed))
    parts += ["", "Conditions the program can check (none of them has been true yet on a board where the level went on):"]
    parts += [f"{LETTERS[i]}: {text}" for i, text in enumerate(options)]
    parts += ["", "Question: which of these conditions most likely ends this level? Judge from the picture what "
              "the objects are. Pick 1 to 3 letters, most likely first. Answer with JSON only:", '{"pick": [letters]}']
    return "\n".join(parts)


def board_lines(board: list[list[int]], level: int, levels: int) -> list[str]:
    return [f"Level {level} of {levels}. The board as tile numbers (row 0 is the top row):", render(board),
            "The picture shows the same board as the game draws it. It has no numbers: cell (row r, column c) of the "
            "picture is cell (r, c) of the numbers."]


def goal_json(goal: goal_language.Goal) -> dict:
    return {"type": goal.kind, "things": list(goal.things), "places": list(goal.places)}


FEATURE_WORDS = {"g0": "the player stands on floor", "m1": "1 ahead is", "g1": "floor 1 ahead is", "m2": "2 ahead is",
                 "g2": "floor 2 ahead is", "m3": "3 ahead is", "g3": "floor 3 ahead is", "mb": "1 behind is",
                 "gb": "floor 1 behind is", "mb2": "2 behind is", "gb2": "floor 2 behind is", "act": "the action is"}


def rule_words(model: Model, rule: dict) -> str:
    """One learned rule in plain words (offset 0 is the player's cell, 1 the next cell in the move's
    direction, -1 the cell behind)."""
    kinds: dict[str, list[int]] = {}
    for tile, mover in model.mover_of.items():
        kinds.setdefault(mover, []).append(tile)

    def value(v) -> str:
        if v == "-":
            return "nothing"
        if v == AGENT:
            return "the player"
        if isinstance(v, str) and v in kinds:
            return "a thing " + "/".join(map(str, sorted(kinds[v])))
        return str(v)

    def where(k: int) -> str:
        return "the player's cell" if k == 0 else (f"{k} ahead" if k > 0 else f"{-k} behind")

    when = ", ".join(f"{FEATURE_WORDS.get(f, f)} {value(v)}" for f, v in rule["when"].items())
    then = rule["then"]
    def who(k: int) -> str:
        return "the player" if k == 0 else f"the thing at {where(k)}"

    parts = [f"{who(a)} moves to {where(b)}" if b is not None else f"{who(a)} vanishes" for a, b in then["moves"]]
    parts += [f"the floor at {where(int(k))} becomes {g}" for k, g in then["floors"].items()]
    return f"When {when}: " + ("; ".join(parts) if parts else "nothing changes (blocked)")


def state_prompt(model: Model, board: list[list[int]], level: int, levels: int, moves: int, confirmed: list[dict],
                 options: list[dict]) -> str:
    """The one open question: what ends this level, as goals of the goal language."""
    parts = board_lines(board, level, levels) + ["", f"What the program found out ({moves} moves so far):"]
    parts += legend_lines(model, board)
    rules = sorted(model.rules(), key=lambda r: -r.get("seen", 0))[:12]
    if rules:
        parts += ["", "Rules it learned (the player moves one cell; 1 ahead is the next cell in the move's direction):"]
        parts += [f"- {rule_words(model, r)}" for r in rules]
    if confirmed:
        parts += ["", "Earlier levels ended when these held: " + json.dumps(confirmed)]
    if options:
        parts += ["", "The program's own guesses for this level, in its order (none was true yet on a board where the "
                  "level went on): " + json.dumps(options)]
    parts += ["", "Question: what ends this level? Give 1 to 3 goals, most likely first, using any tile numbers on the "
              "board. Answer with JSON only:",
              '{"goals": [{"type": "all_on", "things": [tile numbers], "places": [tile numbers]}]}',
              "Types: all_on: every thing (a tile in things) stands on a place (a tile in places); all_covered: every "
              "place has a thing on it; some_on: at least one thing stands on a place; none_left: no thing is left "
              "(places empty)."]
    return "\n".join(parts)


def parse_goals(text: str, board_tiles: set[int]) -> tuple[list[goal_language.Goal], str]:
    """At most 3 goals of the grammar over ``board_tiles`` (the board's tiles and the tiles the model knows
    under them); the reason when there is none."""
    data = json_object(text)
    if not isinstance(data, dict) or not isinstance(data.get("goals"), list):
        return [], "no JSON object with a goals list"
    out = []
    for item in data["goals"][:3]:
        if not isinstance(item, dict) or item.get("type") not in goal_language.KINDS:
            continue
        try:
            things = tuple(sorted({int(x) for x in item.get("things") or []}))
            places = tuple(sorted({int(x) for x in item.get("places") or []}))
        except (TypeError, ValueError):
            continue
        if not things or not set(things) <= board_tiles or not set(places) <= board_tiles:
            continue
        if item["type"] == "none_left":
            places = ()
        elif not places:
            continue
        out.append(goal_language.Goal(item["type"], things, places))
    return out, "" if out else "no goal fits the grammar and the board"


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

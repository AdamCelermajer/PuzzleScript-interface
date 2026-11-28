"""The two small questions the hybrid controller asks Qwen, and the code that checks the answers.

- **Goal**: which condition ends the level, as 1-3 candidates in the goal language (goals.py), with the
  picture. Code drops a candidate that does not fit the schema or that the recorded boards rule out.
- **Surprise**: some recorded moves are not explained by the rule language; Qwen proposes 1-3
  hypotheses (two tiles are one thing; or a rule in the rule language). Code refits with each and keeps
  it only if more recorded moves are explained and none that was explained is lost.

Each prompt is built by code from the world model; nothing here knows any game.
"""
from __future__ import annotations

import json
import re
from typing import Any

from frameworks.hybrid import goals as goal_language
from frameworks.hybrid.model import AGENT, EDGE, FEATURES, NOTHING, Model, effect_from_json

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
        lines.append(f"- You (the player, moved by the arrow actions): tile{'s' if len(agent) > 1 else ''} "
                     f"{', '.join(map(str, agent))}" + (f" (one object; its picture depends on the floor under it: "
                                                        f"{pictures(AGENT)})" if len(agent) > 1 else ""))
    for mover, tiles in sorted(kinds.items()):
        if mover == AGENT:
            continue
        lines.append(f"- Things the player can push: tiles {', '.join(map(str, tiles))} (one kind of thing; "
                     f"{pictures(mover)})")
    if model.floors:
        lines.append(f"- Floor tiles (things stand on them; a floor never moves): {', '.join(map(str, sorted(model.floors)))}")
    on_board = {x for row in board for x in row}
    known = set(model.mover_of) | set(model.floors) | {t for group in model.animated for t in group}
    other = sorted(on_board - known)
    if other:
        lines.append(f"- Tiles never seen to move or be walked on: {', '.join(map(str, other))}")
    for group in model.animated:
        lines.append(f"- Tiles {', '.join(map(str, group))} are one tile that changes picture by itself")
    if model.repeat:
        lines.append("- A move slides on until something blocks it")
    return lines


def goal_prompt(model: Model, board: list[list[int]], level: int, levels: int, moves: int,
                confirmed: list[str], ruled_out: list[str], no_plan: list[str]) -> str:
    parts = [f"Level {level} of {levels}. The board (tile numbers; row 0 is the top row; the picture shows the same "
             f"board):", render(board), "", f"What the program found out ({moves} moves so far):"]
    parts += legend_lines(model, board)
    if confirmed:
        parts.append("- Earlier levels ended when: " + "; ".join(confirmed))
    if ruled_out:
        parts.append("- Ruled out (true on a board where the level went on): " + "; ".join(ruled_out[-8:]))
    if no_plan:
        parts.append("- No way found to make these true on this level: " + "; ".join(no_plan[-6:]))
    parts += ["", "Question: which condition ends the level? Give 1 to 3 candidates, most likely first. Answer with "
              "JSON only:",
              '{"goals": [{"type": "all_on", "things": [tile numbers], "places": [tile numbers]}]}',
              "Types:",
              "- all_on: every thing (a tile in \"things\") stands on a place (a tile in \"places\")",
              "- all_covered: every place has a thing on it",
              "- some_on: at least one thing stands on a place",
              "- none_left: no thing is left (leave \"places\" empty)"]
    return "\n".join(parts)


def surprise_prompt(model: Model, cases: list[dict]) -> str:
    parts = ["These recorded moves did something the program's rules cannot express:"]
    for case in cases[:2]:
        parts += ["", f"Move {case['i']}, {case['action']} ({case['why']}). Before:", render(case["before"]),
                  "After:", render(case["after"]),
                  "Changed cells: " + ", ".join(f"({r},{c}) {b}->{a}" for r, c, b, a in case["changed"][:12])]
    parts += ["", "What the program found out:"] + legend_lines(model, cases[0]["after"])
    parts += ["", "The program's rules: a move changes only cells on the line from the player in the move's direction "
              "(offset 0 is the player's cell, 1 the next cell, and so on). A rule says what some cells on that line "
              "hold (\"when\": a thing tile and/or a floor tile per offset) and what happens (\"then\": movers that "
              "advance from one offset to another, [from, null] for one that vanishes, and floors that change).",
              "", "Question: give 1 to 3 hypotheses that would explain these moves. Answer with JSON only:",
              '{"hypotheses": [{"type": "same_tile", "tiles": [a, b]}, {"type": "rule", "action": "ACTION1", '
              '"when": {"0": {"floor": 1}, "1": {"thing": 3, "floor": 1}}, "then": {"moves": [[0, 1], [1, 2]], '
              '"floors": {}}}]}',
              "- same_tile: tiles a and b are one thing in two pictures (the program then treats them as equal)",
              "- rule: a rule as above (offsets are counted from the player along the action's direction)"]
    return "\n".join(parts)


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


def rule_from_json(model: Model, item: dict) -> dict | None:
    """A Qwen rule as the model's extra rule ({when: {feature: value}, effect}); None if it does not fit."""
    try:
        when: dict[str, Any] = {}
        for offset, cell in (item.get("when") or {}).items():
            k = int(offset)
            if not 0 <= k <= 3 or not isinstance(cell, dict):
                return None
            if "floor" in cell and cell["floor"] is not None:
                when[f"g{k}"] = EDGE if cell["floor"] == "edge" else model.v(int(cell["floor"]))
            if k and "thing" in cell:
                thing = cell["thing"]
                when[f"m{k}"] = NOTHING if thing in (None, "none", "-") else (model.kind(int(thing)) or NOTHING)
        if item.get("action"):
            when["act"] = str(item["action"])
        if not when or any(name not in FEATURES for name in when):
            return None
        effect = effect_from_json(item.get("then") or {})
        return {"when": when, "effect": effect, "source": "qwen"}
    except (TypeError, ValueError):
        return None


def parse_hypotheses(model: Model, text: str) -> tuple[list[dict], str]:
    data = json_object(text)
    if not isinstance(data, dict) or not isinstance(data.get("hypotheses"), list):
        return [], "no JSON object with a hypotheses list"
    out = []
    for item in data["hypotheses"][:3]:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "same_tile":
            try:
                tiles = sorted({int(t) for t in item.get("tiles") or []})
            except (TypeError, ValueError):
                continue
            if len(tiles) >= 2:
                out.append({"type": "same_tile", "tiles": tiles})
        elif item.get("type") == "rule":
            rule = rule_from_json(model, item)
            if rule is not None:
                out.append({"type": "rule", "rule": rule, "raw": item})
    return out, "" if out else "no hypothesis fits the schema"

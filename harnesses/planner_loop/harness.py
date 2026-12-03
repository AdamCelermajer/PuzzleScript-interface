"""planner_loop: the agent-driven baseline on lean-loop plus the player's own rules.py, as it ran on 29 Nov 2026
(4/4 Modality levels): do and plan, rules.py checked automatically after every change, a summary at each new
level, the picture's size in every observation."""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.agentic.harness import level_argv
from harnesses.base import Harness, Option

# Runs this harness can continue: its own, and the planner runs of 29 Nov it reproduces (lean-loop in the old
# planner harness, archived since).
CONTINUES = ("planner_loop", "planner")


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    return ["harnesses.planner_loop.run", "--agent", spec["agent"], "--model", spec["model"],
            "--effort", spec["effort"], "--game-id", spec["game_id"], "--backend-url", spec["backend_url"],
            "--provider", spec["provider"], "--max-steps", str(options["max_steps"]),
            "--max-wall-seconds", str(spec["max_wall_seconds"]), "--output-dir", str(results),
            "--summary", options.get("summary", "facts")] + level_argv(options) + (
                ["--continue-from", str(parent)] if spec.get("continued_from") else [])


def check(options: dict) -> None:
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")


def check_restart(spec: dict, parent: Path) -> None:
    """``--continue-from`` extends a finished run of the same game from the same start level; ``--max-steps`` is
    the new total."""
    config = parent / "run_config.json"
    parent_config = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    if parent_config.get("framework") not in CONTINUES:
        raise ValueError(f"{parent} is not a planner_loop or planner run (no such run_config.json)")
    if not (parent / "result.json").is_file():
        raise ValueError(f"{parent} has not finished (no result.json)")
    if not (parent / "transitions.jsonl").is_file():
        raise ValueError(f"{parent} has no moves to continue from")
    moves = sum(1 for line in (parent / "transitions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip())
    if spec["options"]["max_steps"] <= moves:
        raise ValueError(f"--max-steps {spec['options']['max_steps']} leaves no new moves after the parent's {moves}")
    if spec["game_id"] != parent_config.get("game_id"):
        raise ValueError(f"{parent} played another game")
    start, parent_start = spec["options"].get("start_level", 1), parent_config.get("start_level") or 1
    if start != parent_start:
        raise ValueError(f"{parent} started at level {parent_start}, not {start}: use --start-level {parent_start}")


PLANNER_LOOP = Harness(
    id="planner_loop",
    label="planner loop",
    description="The planner, as on 29 Nov: do and plan on the player's rules.py, checked after every change, a "
                "summary at each new level. On lean-loop or OpenCode.",
    options=(
        Option("max_steps", "int", 800, "game actions", minimum=1, maximum=10_000),
        Option("stop_after_levels", "int", 0, "end the game once this many levels are completed (0 = play on)",
               minimum=0, maximum=100),
        Option("start_level", "int", 1, "open the game at this level (1-based)", minimum=1, maximum=100),
        Option("one_level", "bool", False, "play only the start level"),
        Option("summary", "str", "facts", "what the summary at a new level asks for: facts and guesses only (facts), "
               "or the 29 Nov text (old)", choices=("facts", "old")),
    ),
    entry=entry,
    restart="continue",
    check_restart=check_restart,
    check=check,
)

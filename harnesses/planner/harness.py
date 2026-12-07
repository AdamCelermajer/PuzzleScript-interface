"""planner: the agent-driven baseline plus the player's own rules.py, as on 26 Nov 2026 (OpenCode): do_tool,
check_tool and planner_tool (a breadth-first search with rules.py), with the system prompt of 3 Dec (learning the
rules is the job; a four-step way of playing). No summary at a new level, no hook after tool calls. A stopped or
failed run can be resumed (agents.control resume)."""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.agentic.harness import level_argv
from harnesses.base import Harness, Option


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    return ["harnesses.planner.run", "--agent", spec["agent"], "--model", spec["model"],
            "--effort", spec["effort"], "--game-id", spec["game_id"], "--backend-url", spec["backend_url"],
            "--provider", spec["provider"], "--max-steps", str(options["max_steps"]),
            "--max-wall-seconds", str(spec["max_wall_seconds"]), "--output-dir", str(results)] + level_argv(options) \
        + (["--continue-from", str(parent)] if spec.get("continued_from") else [])


def check_restart(spec: dict, parent: Path) -> None:
    """A continued planner run goes on from its parent: the same game, files, move count and conversation
    (agents.control resume)."""
    config = parent / "run_config.json"
    if not config.is_file() or json.loads(config.read_text(encoding="utf-8")).get("framework") != "planner":
        raise ValueError(f"{parent} is not a planner run")


def check(options: dict) -> None:
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")


PLANNER = Harness(
    id="planner",
    label="planner",
    description="The planner of 26 Nov: do_tool, check_tool and planner_tool (breadth-first search) on the player's "
                "own rules.py; no summary at a new level.",
    options=(
        Option("max_steps", "int", 800, "game actions", minimum=1, maximum=10_000),
        Option("stop_after_levels", "int", 0, "end the game once this many levels are completed (0 = play on)",
               minimum=0, maximum=100),
        Option("start_level", "int", 1, "open the game at this level (1-based)", minimum=1, maximum=100),
        Option("one_level", "bool", False, "play only the start level"),
    ),
    entry=entry,
    check_restart=check_restart,
    check=check,
)

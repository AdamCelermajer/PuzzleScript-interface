"""planner_lean: the agent-driven baseline for lean-loop, with rules.py checked after every change, plan.py run by
plan, play for a list of moves, history/ of every level, and a summary at each new level (run.py)."""
from __future__ import annotations

from pathlib import Path

from harnesses.agentic.harness import level_argv
from harnesses.base import Harness, Option


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    return ["harnesses.planner_lean.run", "--agent", spec["agent"], "--model", spec["model"],
            "--effort", spec["effort"], "--game-id", spec["game_id"], "--backend-url", spec["backend_url"],
            "--provider", spec["provider"], "--max-steps", str(options["max_steps"]),
            "--max-wall-seconds", str(spec["max_wall_seconds"]), "--output-dir", str(results)] + level_argv(options)


def no_restart(spec: dict, parent: Path) -> None:
    raise ValueError("planner_lean runs cannot be continued")


PLANNER_LEAN = Harness(
    id="planner_lean",
    label="planner lean",
    description="For lean-loop: rules.py checked after every change, plan runs plan.py, play plays a move list, "
                "history/ of every level, a summary at each new level.",
    options=(
        Option("max_steps", "int", 800, "game actions", minimum=1, maximum=10_000),
        Option("stop_after_levels", "int", 0, "end the game once this many levels are completed (0 = play on)",
               minimum=0, maximum=100),
        Option("start_level", "int", 1, "open the game at this level (1-based)", minimum=1, maximum=100),
    ),
    entry=entry,
    check_restart=no_restart,
)

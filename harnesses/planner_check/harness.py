"""planner_check: the 26 Nov planner prompt with renamed tools (do_tool, planner_tool) and a stricter last
paragraph, rules.py checked automatically after every change (``setup=hook``) or by check_tool (``setup=tool``),
no summary at a new level; or the 26 Nov prompt and tools as they were plus a summary at each new level
(``setup=nov26-summary``)."""
from __future__ import annotations

from pathlib import Path

from harnesses.agentic.harness import level_argv
from harnesses.base import Harness, Option


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    return ["harnesses.planner_check.run", "--agent", spec["agent"], "--model", spec["model"],
            "--effort", spec["effort"], "--game-id", spec["game_id"], "--backend-url", spec["backend_url"],
            "--provider", spec["provider"], "--max-steps", str(options["max_steps"]),
            "--max-wall-seconds", str(spec["max_wall_seconds"]), "--output-dir", str(results),
            "--setup", options["setup"]] + level_argv(options)


def no_restart(spec: dict, parent: Path) -> None:
    raise ValueError("planner_check runs cannot be continued")


def check(options: dict) -> None:
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")


PLANNER_CHECK = Harness(
    id="planner_check",
    label="planner check",
    description="The 26 Nov planner prompt with do_tool and planner_tool, rules.py checked after every change "
                "(hook) or by check_tool (tool), no summary at a new level; or the 26 Nov prompt and tools plus a "
                "summary at each new level (nov26-summary).",
    options=(
        Option("setup", "str", "hook", "hook: renamed tools, rules.py checked after every change; tool: renamed "
               "tools and check_tool; nov26-summary: the 26 Nov prompt and tools plus a summary at each new level",
               choices=("hook", "tool", "nov26-summary")),
        Option("max_steps", "int", 800, "game actions", minimum=1, maximum=10_000),
        Option("stop_after_levels", "int", 0, "end the game once this many levels are completed (0 = play on)",
               minimum=0, maximum=100),
        Option("start_level", "int", 1, "open the game at this level (1-based)", minimum=1, maximum=100),
        Option("one_level", "bool", False, "play only the start level"),
    ),
    entry=entry,
    check_restart=no_restart,
    check=check,
)

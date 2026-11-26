"""oc_planner: the agentic OpenCode baseline with a planner tool, to compare against the plain baseline.

The same session, prompt, ``do`` tool and observations as ``baseline --driver agent``; the only
additions are one paragraph in the system prompt and two tools, ``check`` and ``plan``, which run the
agent's own rules.py (frameworks/oc_planner/server.py). Plans are played with ``do``, one action per
call, as in the baseline. No thinking limit and no cap.
"""
from __future__ import annotations

from pathlib import Path

from frameworks.base import Framework, Option
from frameworks.baseline.framework import level_argv


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    return ["frameworks.oc_planner.run", "--harness", spec["harness"], "--model", spec["model"],
            "--effort", spec["effort"], "--game-id", spec["game_id"], "--backend-url", spec["backend_url"],
            "--provider", spec["provider"], "--max-steps", str(options["max_steps"]),
            "--max-wall-seconds", str(spec["max_wall_seconds"]), "--output-dir", str(results)] + level_argv(options)


def check(options: dict) -> None:
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")


def check_restart(spec: dict, parent: Path) -> None:
    raise ValueError("oc_planner runs cannot be continued; start a new run")


def variant(options: dict) -> str:
    label = "oc_planner"
    start = options.get("start_level", 1)
    if options.get("one_level"):
        label += f" · level {start}"
    elif options.get("stop_after_levels"):
        label += f" · first {options['stop_after_levels']} levels" + (f" from {start}" if start > 1 else "")
    return label


OC_PLANNER = Framework(
    id="oc_planner",
    label="OpenCode + planner",
    description="The agentic OpenCode baseline plus two tools, check and plan, that test and search with the agent's own "
                "rules.py; plans are played with do, one action per call.",
    options=(
        Option("max_steps", "int", 800, "game actions", minimum=1, maximum=10_000),
        Option("stop_after_levels", "int", 0, "end the game once this many levels are completed (0 = play on)",
               minimum=0, maximum=100),
        Option("start_level", "int", 1, "open the game at this level (1-based)", minimum=1, maximum=100),
        Option("one_level", "bool", False, "play only the start level"),
    ),
    entry=entry,
    restart="continue",
    check_restart=check_restart,
    variant=variant,
    check=check,
)

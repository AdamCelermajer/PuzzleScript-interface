"""lean_oc: the agentic OpenCode baseline (Stage 1 run D1), built up one change at a time.

It reuses frameworks/baseline/agentic.py unchanged (run.py swaps three names for the length of a run).
The 15k-thinking rule is always on (Adam, 24 Nov). ``solver`` adds the first change: the harness keeps
the current board and the level's moves as files in the agent's folder, and runs the agent's own
solve.py at each new level and after each surprising move, showing its output in the next observation.
Details: docs/board/2026-11-24-lean-harness.md.
"""
from __future__ import annotations

from pathlib import Path

from frameworks.base import Framework, Option
from frameworks.baseline.framework import level_argv


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    argv = ["frameworks.lean_oc.run", "--harness", spec["harness"], "--model", spec["model"], "--effort", spec["effort"],
            "--game-id", spec["game_id"], "--backend-url", spec["backend_url"], "--provider", spec["provider"],
            "--max-steps", str(options["max_steps"]), "--max-wall-seconds", str(spec["max_wall_seconds"]),
            "--thinking-fail-limit", str(options["thinking_fail_limit"]), "--output-dir", str(results)]
    if options["solver"]:
        argv.append("--solver")
    return argv + level_argv(options)


def check(options: dict) -> None:
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")


def check_restart(spec: dict, parent: Path) -> None:
    raise ValueError("lean_oc runs cannot be continued; start a new run")


def variant(options: dict) -> str:
    label = "lean_oc · " + ("solver" if options.get("solver") else "plain")
    start = options.get("start_level", 1)
    if options.get("one_level"):
        label += f" · level {start}"
    elif options.get("stop_after_levels"):
        label += f" · first {options['stop_after_levels']} levels" + (f" from {start}" if start > 1 else "")
    return label


LEAN_OC = Framework(
    id="lean_oc",
    label="Lean OC",
    description="The agentic OpenCode baseline (the one that solved Modality level 1 on 24 Nov) with the 15k-thinking "
                "rule, built up one change at a time; solver = the harness keeps board.json and moves.json and runs the "
                "agent's own solve.py at each new level and after each surprise.",
    options=(
        Option("max_steps", "int", 800, "game actions", minimum=1, maximum=10_000),
        Option("solver", "bool", False, "board.json and moves.json in the agent's folder; the agent's solve.py run by the "
               "harness at each new level and after each surprising move, its output in the next observation"),
        Option("thinking_fail_limit", "int", 15_000, "a reply that thinks more than this many tokens ends the run as a "
               "FAIL (0 = off)", minimum=0, maximum=200_000),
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

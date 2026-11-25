"""Hybrid2: the general hybrid player. A deterministic controller plays and learns any moves+undo game;
Qwen answers two narrow, checked questions.

The controller follows the player by its cell, explores (in its world model, and in the game's own board
graph when the model has nothing new), fits a world model in a small general rule language and plans
with it (frameworks/hybrid2/model.py, planner.py). Qwen picks goals from code's candidate list and names
tiles that show the same object; code checks every answer, and Qwen's answers only add or reorder what
code tries. Runs only with the ``hybrid`` harness. Details: frameworks/hybrid2/README.md.
"""
from __future__ import annotations

from pathlib import Path

from frameworks.base import Framework, Option
from frameworks.baseline.framework import level_argv


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    if spec["harness"] != "hybrid":
        raise ValueError("The hybrid2 framework runs only with --harness hybrid")
    options = spec["options"]
    argv = ["frameworks.hybrid2.run", "--harness", spec["harness"], "--model", spec["model"], "--effort", spec["effort"],
            "--game-id", spec["game_id"], "--backend-url", spec["backend_url"], "--provider", spec["provider"],
            "--max-steps", str(options["max_steps"]), "--max-wall-seconds", str(spec["max_wall_seconds"]),
            "--thinking-cap", options["thinking_cap"], "--thinking-fail-limit", str(options["thinking_fail_limit"]),
            "--max-calls", str(options["max_calls"]), "--max-cost", str(options["max_cost"]),
            "--plan-states", str(options["plan_states"]),
            "--output-dir", str(results)]
    if options["temperature"]:
        argv += ["--temperature", options["temperature"]]
    if options["no_picture"]:
        argv.append("--no-picture")
    if options["no_qwen"]:
        argv.append("--no-qwen")
    if options["explore_only"]:
        argv.append("--explore-only")
    argv += ["--seed", str(options["seed"]), "--question", options["question"]]
    return argv + level_argv(options)


def check(options: dict) -> None:
    if options["temperature"]:
        try:
            float(options["temperature"])
        except ValueError:
            raise ValueError(f"--temperature must be a number, not {options['temperature']!r}") from None
    try:
        float(options["max_cost"])
    except ValueError:
        raise ValueError(f"--max-cost must be a number, not {options['max_cost']!r}") from None
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")


def check_restart(spec: dict, parent: Path) -> None:
    raise ValueError("Hybrid runs cannot be continued; start a new run")


def variant(options: dict) -> str:
    label = f"Hybrid2 · cap {options.get('thinking_cap', 'unlimited')}"
    if options.get("explore_only"):
        label += " · exploration only"
    elif options.get("no_qwen"):
        label += " · no Qwen"
    if options.get("no_picture"):
        label += " · no picture"
    start = options.get("start_level", 1)
    if options.get("one_level"):
        label += f" · level {start}"
    elif options.get("stop_after_levels"):
        label += f" · first {options['stop_after_levels']} levels" + (f" from {start}" if start > 1 else "")
    elif start > 1:
        label += f" · from level {start}"
    return label


HYBRID2 = Framework(
    id="hybrid2",
    label="Hybrid2 (general)",
    description="The general hybrid player: a deterministic controller follows the player, explores, learns rules in "
                "a small general rule language and plans; Qwen picks goals from code's candidates and names tiles "
                "that show the same object, and code checks every answer. Harness: hybrid.",
    options=(
        Option("max_steps", "int", 800, "game actions", minimum=1, maximum=10_000),
        Option("thinking_cap", "str", "unlimited", "thinking tokens per Qwen call: unlimited (no cap), 4k, 1k, or off",
               choices=("unlimited", "4k", "1k", "off")),
        Option("thinking_fail_limit", "int", 15_000, "a Qwen call that thinks more than this is logged as a FAIL and "
               "its answer dropped (the run goes on); 0 = off", minimum=0, maximum=200_000),
        Option("max_calls", "int", 40, "Qwen calls at most", minimum=0, maximum=1_000),
        Option("max_cost", "str", "0.7", "no Qwen call once the run has spent this many USD"),
        Option("no_picture", "bool", False, "do not send the board picture with Qwen calls"),
        Option("no_qwen", "bool", False, "never call Qwen: goals in code's order only (a control condition)"),
        Option("explore_only", "bool", False, "no goals and no Qwen: exploration alone (the blind-exploration control)"),
        Option("seed", "int", 0, "seed of the controller's random choices", minimum=0, maximum=1_000_000),
        Option("question", "str", "state", "Qwen's question: state the goal in the goal language (open), or pick "
               "letters from code's list (closed)", choices=("state", "pick")),
        Option("plan_states", "int", 50_000, "planner: states searched at most per search (no clock: the controller is deterministic)", minimum=100, maximum=5_000_000),
        Option("temperature", "str", "", "sampling temperature (empty: Qwen's recommended 1.0 with thinking)"),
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

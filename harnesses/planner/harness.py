"""planner: the agent-driven baseline (``agentic --driver agent``) plus tools that run the agent's own rules.py.

The same session, prompt, ``do`` tool and observations as the baseline, plus one paragraph in the system
prompt and (harnesses/planner/server.py):

- by default two tools, ``check`` (test rules.py on every move so far) and ``plan`` (search with it);
  plans are played with ``do``, one action per call;
- in auto-check mode (an agent that runs a hook after every tool call, lean-loop) no check tool: rules.py
  is checked automatically whenever it changes; the tools are ``do``, ``plan`` (the built-in search or the
  agent's own plan.py) and ``play`` (a list of actions in one call).

No thinking limit and no cap.
"""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.base import Harness, Option
from harnesses.agentic.harness import level_argv


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    return ["harnesses.planner.run", "--agent", spec["agent"], "--model", spec["model"],
            "--effort", spec["effort"], "--game-id", spec["game_id"], "--backend-url", spec["backend_url"],
            "--provider", spec["provider"], "--max-steps", str(options["max_steps"]),
            "--max-wall-seconds", str(spec["max_wall_seconds"]), "--output-dir", str(results)] + level_argv(options) + (
                ["--continue-from", str(parent)] if spec.get("continued_from") else [])


def check(options: dict) -> None:
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")


def check_restart(spec: dict, parent: Path) -> None:
    """``--continue-from`` extends a finished planner run of the same game from the same start level;
    ``--max-steps`` is the new total."""
    config = parent / "run_config.json"
    if not config.is_file() or json.loads(config.read_text(encoding="utf-8")).get("framework") != "planner":
        raise ValueError(f"{parent} is not a planner run (no planner run_config.json)")
    if not (parent / "result.json").is_file():
        raise ValueError(f"{parent} has not finished (no result.json)")
    if not (parent / "transitions.jsonl").is_file():
        raise ValueError(f"{parent} has no moves to continue from")
    moves = sum(1 for line in (parent / "transitions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip())
    if spec["options"]["max_steps"] <= moves:
        raise ValueError(f"--max-steps {spec['options']['max_steps']} leaves no new moves after the parent's {moves}")
    parent_config = json.loads(config.read_text(encoding="utf-8"))
    if spec["game_id"] != parent_config.get("game_id"):
        raise ValueError(f"{parent} played another game")
    start, parent_start = spec["options"].get("start_level", 1), parent_config.get("start_level") or 1
    if start != parent_start:
        raise ValueError(f"{parent} started at level {parent_start}, not {start}: use --start-level {parent_start}")


def variant(options: dict) -> str:
    label = "planner"
    start = options.get("start_level", 1)
    if options.get("one_level"):
        label += f" · level {start}"
    elif options.get("stop_after_levels"):
        label += f" · first {options['stop_after_levels']} levels" + (f" from {start}" if start > 1 else "")
    return label


PLANNER = Harness(
    id="planner",
    label="planner",
    description="The agent-driven baseline plus tools that test and search with the agent's own rules.py: check and "
                "plan (plans played with do), or, for an agent with an after-tool hook, automatic checks, plan and play.",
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

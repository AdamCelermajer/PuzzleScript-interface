"""AVO campaign: an optimizer agent evolves the strategy of a player agent, and each
candidate is scored by the levels its research session completes (harnesses/avo/research_score.py)."""
from __future__ import annotations

import json
from pathlib import Path

from harnesses.base import Harness, Option

WORLD_MODEL_MODES = ("final-only", "between-hypotheses")
# Recorded agent names of campaigns launched before the agents package existed.
LEGACY_AGENT = {"tools": "bare"}
SOLVER_ARCHIVED = "solver-score campaigns were archived on 2 Nov 2026; start a new research campaign"


def research_schedule(raw: str) -> list[int]:
    """'30,50,100' -> [30, 50, 100]: research moves per attempt, in order (empty = none)."""
    values = [part.strip() for part in str(raw or "").split(",") if part.strip()]
    try:
        schedule = [int(value) for value in values]
    except ValueError:
        raise ValueError("--research-moves-schedule must be comma-separated integers, e.g. 30,50,100") from None
    if any(value < 1 or value > 10_000 for value in schedule):
        raise ValueError("--research-moves-schedule values must be between 1 and 10000")
    return schedule


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    options = spec["options"]
    wall = str(spec["max_wall_seconds"])
    schedule = research_schedule(options.get("research_moves_schedule", ""))
    argv = ["harnesses.avo.evolve", "--profile", "puzzlescript",
            "--set", f"game_id={spec['game_id']}", "--set", f"backend_url={spec['backend_url']}",
            "--output-dir", str(results / "campaign"), "--agent", spec["agent"],
            "--player-model", spec["model"], "--player-effort", spec["effort"],
            "--optimizer-model", spec["optimizer_model"], "--optimizer-effort", spec["optimizer_effort"],
            "--world-model-mode", options["world_model_mode"],
            # A schedule sets one attempt per budget.
            "--max-evaluations", str(len(schedule) if schedule else options["max_evaluations"]),
            "--player-max-environment-steps", str(schedule[0] if schedule else options["research_moves"]),
            "--max-wall-seconds", wall, "--player-max-wall-seconds", wall,
            "--provider", spec["provider"]]
    if schedule:
        argv += ["--research-moves-schedule", ",".join(map(str, schedule))]
    if options.get("attempt_world_model"):
        argv.append("--attempt-world-model")
    if options.get("continue_levels"):
        argv.append("--continue-levels")
    if resume:
        argv.append("--resume-saved-campaign")
    return argv


MISSING = object()
# What a resumed campaign keeps, as (label, path in evolution_config.json, value when a campaign saved before
# the field existed lacks it; MISSING = not checked). The wall-time limits and the evaluation count may change.
RESUME_FIELDS = (
    ("agent", ("harness",), "codex"),
    ("provider", ("provider",), ""),
    ("game", ("profile_settings", "game_id"), MISSING),
    ("world-model condition", ("world_model_mode",), MISSING),
    ("research budget schedule", ("research_moves_schedule",), []),
    ("continue_levels", ("continue_levels",), False),
    ("attempt_world_model", ("attempt_world_model",), False),
    ("player model", ("player", "model"), MISSING),
    ("player effort", ("player", "effort"), MISSING),
    ("optimizer model", ("optimizer_model",), MISSING),
    ("optimizer effort", ("optimizer_effort",), MISSING),
)


def _field(config: dict, path: tuple[str, ...], default: object) -> object:
    value: object = config
    for key in path:
        if not isinstance(value, dict) or value.get(key) is None:
            return default
        value = value[key]
    return LEGACY_AGENT.get(value, value) if path == ("harness",) else value


def check_resume(saved: dict, requested: dict) -> None:
    """One comparison of a saved evolution_config.json with the requested one, shared by the launcher and
    evolve.py. A field absent from the request is not checked; solver-score campaigns cannot resume."""
    if saved.get("fitness") != "research":  # campaigns saved without a fitness were solver-scored
        raise ValueError(SOLVER_ARCHIVED)
    for label, path, default in RESUME_FIELDS:
        old, new = _field(saved, path, default), _field(requested, path, MISSING)
        if old is not MISSING and new is not MISSING and old != new:
            raise ValueError(f"Cannot change the {label} while resuming a campaign (saved: {old}, requested: {new})")


def requested_config(spec: dict) -> dict:
    """The run spec in evolution_config.json's shape, for check_resume."""
    options = spec.get("options") or {}
    config: dict = {"profile_settings": {"game_id": spec["game_id"]}} if "game_id" in spec else {}
    for name, key in (("harness", "agent"), ("provider", "provider"), ("optimizer_model", "optimizer_model"),
                      ("optimizer_effort", "optimizer_effort")):
        if key in spec:
            config[name] = spec[key]
    config["player"] = {key: spec[key] for key in ("model", "effort") if key in spec}
    if "world_model_mode" in options:
        config["world_model_mode"] = options["world_model_mode"]
    config["research_moves_schedule"] = research_schedule(options.get("research_moves_schedule", ""))
    config["continue_levels"] = bool(options.get("continue_levels", False))
    config["attempt_world_model"] = bool(options.get("attempt_world_model", False))
    return config


def used_wall_seconds(campaign: Path) -> float:
    """The campaign time already used, from wall_clock.json (0 for a campaign saved before it existed)."""
    try:
        return float(json.loads((campaign / "wall_clock.json").read_text(encoding="utf-8")).get("elapsed_seconds") or 0)
    except (OSError, ValueError, AttributeError):
        return 0.0


def wall_time_used_up(used: float, limit: float) -> str:
    """Why a campaign cannot resume with this wall-time limit ("" = it can): its clock carries over."""
    if limit > 0 and used >= limit:
        return (f"The campaign has used {used:.0f} s of its {limit:.0f} s wall time; the clock carries over a resume, "
                f"so resume with a larger --max-wall-seconds (or 0 for no limit)")
    return ""


def check_restart(spec: dict, output: Path) -> None:
    """A resumed campaign keeps its game, agents, models and conditions (check_resume) and needs wall time
    left (its clock carries over); solver-score ones stop."""
    saved_path = output / "campaign" / "evolution_config.json"
    if not saved_path.is_file() or not (output / "campaign" / "lineage.json").is_file():
        raise ValueError(f"--resume needs a saved campaign at {output / 'campaign'}")
    check_resume(json.loads(saved_path.read_text(encoding="utf-8")), requested_config(spec))
    reason = wall_time_used_up(used_wall_seconds(output / "campaign"), float(spec.get("max_wall_seconds") or 0))
    if reason:
        raise ValueError(reason)


def variant(options: dict) -> str:
    """Archived campaigns recorded solver_moves, and fitness=research unless they were solver-scored."""
    solver = options.get("fitness", "solver" if "solver_moves" in options else "research") == "solver"
    label = "AVO · solver score" if solver else "AVO · research score"
    return label + (" · continue levels" if options.get("continue_levels") else "")


AVO = Harness(
    id="avo",
    label="AVO",
    description="An optimizer agent evolves the player's strategy; each candidate is scored by the levels "
                "its research session completes.",
    options=(
        Option("max_evaluations", "int", 8, "candidate strategies evaluated", minimum=1, maximum=100),
        Option("research_moves", "int", 400, "game actions per research run", minimum=1, maximum=10_000),
        Option("world_model_mode", "str", "final-only", "when the optimizer writes its world-model report",
               choices=WORLD_MODEL_MODES),
        Option("research_moves_schedule", "str", "", "research moves per attempt, in order, e.g. 30,50,100,200,500; "
               "one attempt per value (overrides max_evaluations and research_moves); empty = the same budget "
               "every attempt"),
        Option("attempt_world_model", "bool", False, "the research player writes world_model.md at the end of "
               "every attempt; each attempt's copy is kept"),
        Option("continue_levels", "bool", False, "each research session starts at the level where the previous "
               "one stopped instead of level 1; the score is the farthest level reached"),
    ),
    entry=entry,
    optimizer=True,
    artifact="campaign",
    restart="resume",
    check_restart=check_restart,
    variant=variant,
)

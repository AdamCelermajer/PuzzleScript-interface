from __future__ import annotations

import json
import sys
import time
from argparse import ArgumentParser
from datetime import datetime
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from harnesses.avo.client.turns import AgentConfig, CliAgent
from harnesses.avo.core.framework import _jsonable
from harnesses.avo.core.profile import load_profile
from harnesses.avo.evolution.evaluator import CandidateEvaluator, PlayerEvaluationConfig
from harnesses.avo.evolution.gateway import EvolutionBudget, EvolutionGateway
from harnesses.avo.evolution.store import EvolutionStore
from harnesses.avo.evolution.tool_server import EvolutionFileToolServer
from harnesses.avo.run_once import PlayerRunSettings
from harnesses.avo.isolation import ISOLATION_VERSION, REPOSITORY, IsolationError, new_workspace
from agents.registry import AGENT_IDS


DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parents[2] / "output" / "avo" / "evolution"
OUTER_PROMPT = Path(__file__).resolve().parent / "prompts" / "outer_optimizer.txt"


def _record_infrastructure_failure(root: Path, exc: IsolationError) -> None:
    reason = str(exc)
    (root / "error.json").write_text(json.dumps({
        "status": "needs_assistance",
        "kind": "puzzlescript_backend_failure" if reason.startswith("PuzzleScript backend failure:") else "infrastructure_failure",
        "error": reason,
    }, indent=2), encoding="utf-8")


def _setting(raw: str) -> tuple[str, Any]:
    key, separator, value = raw.partition("=")
    if not separator or not key.strip():
        raise ValueError("--set requires KEY=VALUE")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    return key.strip(), parsed


def main() -> None:
    parser = ArgumentParser(description="Run outer AVO search over whole player runs")
    parser.add_argument("--profile", default="puzzlescript")
    parser.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--resume-saved-campaign", action="store_true",
                        help="Explicitly continue saved lineage using a fresh isolated optimizer session")
    parser.add_argument("--seed-strategy", default="")
    parser.add_argument("--player-base-prompt", default="")
    parser.add_argument("--player-model", default="gpt-5.3-codex-spark")
    parser.add_argument("--player-effort", default="high")
    parser.add_argument("--player-max-environment-steps", type=int, default=500)
    parser.add_argument("--player-max-wall-seconds", type=float, default=3600)
    parser.add_argument("--player-max-agent-turns", type=int, default=4)
    parser.add_argument("--optimizer-model", default="gpt-5.6-sol")
    parser.add_argument("--optimizer-effort", default="high")
    parser.add_argument("--optimizer-max-agent-turns", type=int, default=30)
    parser.add_argument("--max-evaluations", type=int, default=10)
    parser.add_argument("--max-wall-seconds", type=float, default=14_400,
                        help="wall time of the whole campaign (0 = none); each research session is capped at what "
                             "is left. The clock (wall_clock.json) carries over a resume, so a campaign that used "
                             "up its time resumes only with a larger value")
    parser.add_argument("--world-model-mode", choices=("off", "final-only", "between-hypotheses"), default=None)
    parser.add_argument("--research-moves-schedule", default="",
                        help="AVO3: research moves per attempt, in order (e.g. 30,50,100,200,500); "
                             "an attempt stopped by an infrastructure failure retries the same budget")
    parser.add_argument("--attempt-world-model", action="store_true",
                        help="AVO3: the research player writes world_model.md at the end of every attempt")
    parser.add_argument("--continue-levels", action="store_true",
                        help="each research session starts at the level where the previous one stopped "
                             "(harnesses/levels.py)")
    parser.add_argument("--agent", choices=AGENT_IDS, default="codex",
                        help="Agent (coding CLI) for both optimizer and player")
    parser.add_argument("--provider", default="", help="Pin one OpenRouter provider slug for all agents")
    args = parser.parse_args()
    from harnesses.avo.harness import check_resume, research_schedule, wall_time_used_up
    schedule = research_schedule(args.research_moves_schedule)
    if schedule:  # one attempt per budget; the first budget also sizes the defaults
        args.max_evaluations = len(schedule)
        args.player_max_environment_steps = schedule[0]

    overrides = dict(_setting(item) for item in args.set)
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
    root = Path(args.output_dir or DEFAULT_OUTPUT_ROOT / run_id).resolve()
    # A clean campaign must not inherit pre-fix notes/solvers or existing state.
    if not args.resume_saved_campaign and ((root / "lineage.json").exists() or (root / "evolution_config.json").exists()):
        raise IsolationError("Use a fresh output directory for an isolated campaign; automatic resume is disabled")
    try:
        loaded_for_metadata = load_profile(args.profile, overrides)
    except IsolationError as exc:
        root.mkdir(parents=True, exist_ok=True)
        _record_infrastructure_failure(root, exc)
        raise
    if args.resume_saved_campaign:
        saved = json.loads((root / "evolution_config.json").read_text(encoding="utf-8"))
        if args.world_model_mode is None:
            args.world_model_mode = saved.get("world_model_mode", "off")
        check_resume(saved, {
            "harness": args.agent, "provider": args.provider, "world_model_mode": args.world_model_mode,
            **({"profile_settings": {"game_id": overrides["game_id"]}} if "game_id" in overrides else {}),
            "research_moves_schedule": schedule, "continue_levels": args.continue_levels,
            "attempt_world_model": args.attempt_world_model,
            "player": {"model": args.player_model, "effort": args.player_effort},
            "optimizer_model": args.optimizer_model, "optimizer_effort": args.optimizer_effort,
        })
    elif args.world_model_mode is None:
        args.world_model_mode = "final-only"
    # The optimizer's workspace (its drafts) lives in the campaign, so a stopped campaign keeps it; a campaign
    # inside the repository (a native run) keeps it outside, away from the repository's AGENTS.md chain.
    optimizer_workspace = root / "outer"
    if optimizer_workspace.is_relative_to(REPOSITORY):
        optimizer_workspace = new_workspace()
    store = EvolutionStore.create(root, optimizer_workspace)
    orphans = store.set_aside_orphans()
    # A leftover copy is named .x_NNNN-<hex>.tmp; its draft would be drafts/x_NNNN.
    orphan_ids = {name.lstrip(".").split("-")[0].removesuffix(".tmp") for name in orphans}
    orphan_drafts = sorted(name for name in orphan_ids if (store.drafts_dir / name).is_dir())
    previous_report = optimizer_workspace / "world_model.md"
    if previous_report.is_file() and not previous_report.is_symlink():
        # This session must write its own report; the last one stays readable beside it.
        previous_report.replace(optimizer_workspace / "world_model.previous.md")
    initial_path = root / "initial_observation.json"
    if initial_path.is_file():
        initial_observation = json.loads(initial_path.read_text(encoding="utf-8"))
    else:
        configure_rendered_frames = getattr(
            loaded_for_metadata.implementation.environment,
            "set_rendered_frame_output_dir",
            None,
        )
        if callable(configure_rendered_frames):
            configure_rendered_frames(root / "initial_frames")
        try:
            initial_observation = _jsonable(
                loaded_for_metadata.implementation.environment.reset()
            )
        except IsolationError as exc:
            _record_infrastructure_failure(root, exc)
            raise
        initial_path.write_text(
            json.dumps(initial_observation, indent=2), encoding="utf-8"
        )
    if not store.candidates() and not (store.drafts_dir / "x_0001").exists():
        strategy = (
            Path(args.seed_strategy).read_text(encoding="utf-8")
            if args.seed_strategy
            else ""
        )
        store.prepare_seed_draft("x_0001", strategy)

    player_settings = PlayerRunSettings(
        model=args.player_model,
        effort=args.player_effort,
        base_prompt=args.player_base_prompt or PlayerRunSettings.base_prompt,
        max_environment_steps=args.player_max_environment_steps,
        max_wall_seconds=args.player_max_wall_seconds,
        max_agent_turns=args.player_max_agent_turns,
        agent=args.agent,
        provider=args.provider,
        final_world_model=args.attempt_world_model,
    )
    evaluator = CandidateEvaluator(
        PlayerEvaluationConfig(
            profile=args.profile,
            profile_settings=overrides,
            player=player_settings,
            level_progress=root / "level_progress.json" if args.continue_levels else None,
        )
    )
    gateway = EvolutionGateway(
        store,
        evaluator,
        mission=(
            f"Improve complete player-agent candidates for profile "
            f"{loaded_for_metadata.implementation.profile_id!r}.\n\n"
            f"Inner player's objective: {loaded_for_metadata.implementation.objective}\n\n"
            f"The fixed evaluator allows {args.max_evaluations} candidate evaluations."
        ),
        initial_observation=initial_observation,
        budget=EvolutionBudget(
            max_evaluations=args.max_evaluations,
            max_wall_seconds=args.max_wall_seconds,
        ),
        world_model_mode=args.world_model_mode,
        research_moves_schedule=tuple(schedule),
        clock_path=root / "wall_clock.json",
    )
    evaluator.wall_remaining = gateway.wall_seconds_remaining
    if args.resume_saved_campaign:
        used_up = wall_time_used_up(time.monotonic() - gateway.started_at, args.max_wall_seconds)
        if used_up:  # before any paid optimizer turn
            raise ValueError(used_up)
    if schedule:
        gateway.mission += (
            "\n\nEach evaluation's research session gets a larger move budget than the one before: "
            + ", ".join(f"attempt {i + 1}: {moves}" for i, moves in enumerate(schedule))
            + ". The status command shows the next attempt's budget; size each hypothesis to it. "
            + ("" if args.continue_levels else "Every attempt starts from a fresh reset at level 1.")
        )
    if args.continue_levels:
        gateway.mission += (
            "\n\nEach attempt's research session starts at the level where the previous attempt stopped, "
            "not at level 1; levels already passed are not replayed. "
            "The score is the farthest level reached."
        )
    if args.world_model_mode == "between-hypotheses":
        gateway.mission += (
            "\n\nBefore registering every hypothesis, including x_0001, write "
            "drafts/CANDIDATE_ID/seed/world_model.md with the current entity map, "
            "evidence-backed rules, provisional hypotheses, retracted claims, and open "
            "contradictions. Reconcile the parent's learned model against saved transitions. "
            "The inner session receives this as world_model.md in its workspace root and "
            "must update that same file after decisive experiments, reread it after "
            "compaction and before each new plan, and cite episode/history "
            "transition numbers. Make this memory protocol explicit in STRATEGY.md."
        )
    if orphans:
        gateway.mission += (
            "\n\nThese folders were registered when the previous session stopped but never entered the "
            "lineage; they were moved to orphans/: " + ", ".join(orphans) + "."
            + (" These drafts are still in drafts/ and can be registered again: " + ", ".join(orphan_drafts) + "."
               if orphan_drafts else "")
        )
    if args.resume_saved_campaign:
        unevaluated = [candidate.candidate_id for candidate in store.candidates()
                       if not store.evaluations(candidate.candidate_id)]
        if unevaluated:
            gateway.mission += (
                "\n\nThis campaign is continuing in a fresh isolated optimizer session. "
                "These registered candidates have no completed evaluation: "
                + ", ".join(unevaluated)
                + ". Inspect the population, then evaluate each pending candidate "
                "before forking or registering another one. Its interrupted research "
                "is retried from the saved immutable strategy and seed."
            )
    config = {
        "schema_version": 1,
        "isolation_version": ISOLATION_VERSION,
        "optimizer_workspace": str(optimizer_workspace),
        "profile_id": loaded_for_metadata.implementation.profile_id,
        "profile_manifest": str(loaded_for_metadata.manifest_path),
        "profile_manifest_hash": loaded_for_metadata.manifest_hash,
        "profile_prompt_hash": loaded_for_metadata.prompt_hash,
        "profile_settings": _jsonable(overrides),
        "objective": loaded_for_metadata.implementation.objective,
        "initial_observation": str(initial_path),
        "fitness": "research",
        "fitness_owner": "research session levels completed, fewer actions breaking ties",
        "player": _jsonable(player_settings),
        "harness": args.agent,
        "provider": args.provider,
        "optimizer_model": args.optimizer_model,
        "optimizer_effort": args.optimizer_effort,
        "optimizer_max_agent_turns": args.optimizer_max_agent_turns,
        "max_evaluations": args.max_evaluations,
        "max_wall_seconds": args.max_wall_seconds,
        "world_model_mode": args.world_model_mode,
        "research_moves_schedule": schedule,
        "attempt_world_model": args.attempt_world_model,
        "continue_levels": args.continue_levels,
    }
    (root / "evolution_config.json").write_text(
        json.dumps(config, indent=2),
        encoding="utf-8",
    )

    tool_server = EvolutionFileToolServer(gateway, optimizer_workspace)
    optimizer = CliAgent(
        AgentConfig(
            model=args.optimizer_model,
            effort=args.optimizer_effort,
            prompt_path=OUTER_PROMPT,
            task_instructions=gateway.mission,
            max_turns=args.optimizer_max_agent_turns,
            analysis_dir=root / "optimizer_analysis",
            session_role="outer_optimizer",
            session_metadata={
                "profile_id": loaded_for_metadata.implementation.profile_id,
                "run_kind": "evolution",
            },
            agent=args.agent,
            provider=args.provider,
        )
    )
    try:
        result = optimizer.run(
            gateway,
            optimizer_workspace,
            tool_server=tool_server,
        )
    except IsolationError as exc:
        _record_infrastructure_failure(root, exc)
        raise
    finally:
        gateway.save_clock()
    # Archive the outer's report separately from the immutable evaluated workspaces.
    report = optimizer_workspace / "world_model.md"
    report_present = report.is_file() and not report.is_symlink() and bool(report.read_text(encoding="utf-8").strip())
    if report_present:
        (root / "world_model.md").write_text(report.read_text(encoding="utf-8"), encoding="utf-8")
    report_record = {
        "mode": args.world_model_mode, "author": "outer_optimizer",
        "status": "available" if report_present else "missing",
        "final_call_requested": gateway._final_report_requested,
        "best_evaluation": store.population_summary()["best"],
    }
    (root / "world_model.json").write_text(json.dumps(_jsonable(report_record), indent=2), encoding="utf-8")
    summary = {
        "success": gateway.success and (args.world_model_mode == "off" or report_present),
        "research_success": gateway.success,
        "status": "completed" if args.world_model_mode == "off" or report_present else "failed",
        "finish_reason": result.finish_reason,
        "optimizer_turns": result.turns,
        "population": store.population_summary(),
        "optimizer_session_manifest": str(root / "optimizer_analysis" / "session.json"),
        "optimizer_events": str(root / "optimizer_analysis" / "agent_events.jsonl"),
        "output_dir": str(root),
        "world_model": report_record,
    }
    (root / "evolution_summary.json").write_text(
        json.dumps(_jsonable(summary), indent=2),
        encoding="utf-8",
    )
    print(json.dumps(_jsonable(summary), indent=2))
    if args.world_model_mode != "off" and not report_present:
        reason = "Required world_model.md was not saved after three final reporting attempts"
        (root / "error.json").write_text(json.dumps({"error": reason}, indent=2), encoding="utf-8")
        raise RuntimeError(reason)


if __name__ == "__main__":
    main()

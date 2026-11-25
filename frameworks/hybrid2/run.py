"""Entry of the hybrid framework: ``python -m frameworks.hybrid2.run --model M --game-id G --backend-url U ...``.

The game is the baseline's agent-driven game server (frameworks/baseline/agentic.py ``GameServer``),
called in-process: it owns the game session and the move budget and records every move in the
baseline shape (transitions.jsonl, frames/, result.json), so the workbench shows the run. The
controller (controller.py) plays; Qwen is called through the ``hybrid`` harness (harnesses/hybrid.py:
the lean harness's streamed calls, recorder, 15k limit and cap). At the end the run folder also holds
replies.jsonl, hybrid_log.jsonl, model.json (what was learned), goals.json and world_model.md.
"""
from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
from pathlib import Path

from frameworks import levels
from frameworks.baseline.agentic import GameServer
from frameworks.hybrid2.controller import Controller
from frameworks.lean import stats
from game.arcade_env import ArcadeEnv
from harnesses.lean import CAP_METHOD_CHOICES, CAPS, FAIL_LIMIT
from harnesses.registry import create_session


def world_model_text(controller: Controller) -> str:
    model = controller.model
    legend = model.legend()
    lines = ["# What the hybrid system learned", "", "## Objects", "",
             f"- Agent tiles: {legend['agent']}", f"- Movers: {legend['movers']}", f"- Floors: {legend['floors']}",
             f"- Pictures (mover on floor -> tile): {legend['pictures']}", f"- Animated (one tile): {legend['animated']}",
             f"- Directions: {legend['directions']}", f"- Moves repeat until blocked: {legend['repeat']}",
             f"- Undo actions: {legend['undo']}; actions that change nothing: {legend['nothing']}", "",
             "## Rules (window: g0 = agent's floor; mK/gK = mover/floor K cells ahead; moves are offsets)", ""]
    lines += [f"- when {rule['when']} then {rule['then']}" + (" (CONFLICT)" if rule.get("conflict") else "")
              for rule in model.rules()]
    lines += ["", "## Goals", ""] + [f"- {g.text()}: {g.status} ({g.source}{', call ' + str(g.call) if g.call else ''})"
                                     + (f" - {g.why}" if g.why else "") + (f"; completed levels {g.levels}" if g.levels else "")
                                     for g in controller.goals]
    unexplained = model.unexplained()
    lines += ["", f"## Moves the rule language does not explain ({len(unexplained)})", ""]
    lines += [f"- move {s['i']} {s['action']}: {s.get('why', '')}" for s in unexplained[:40]]
    return "\n".join(lines) + "\n"


def play(env, output: Path, *, model: str, effort: str, provider: str, max_steps: int, max_wall_seconds: float,
         thinking_cap: str = "unlimited", cap_method: str = "auto", thinking_fail_limit: int = FAIL_LIMIT,
         start_level: int = 1, stop_after_levels: int = 0, temperature: float | None = None,
         harness: str = "hybrid", max_calls: int = 40, max_cost: float = 0.7, picture: bool = True,
         use_qwen: bool = True, plan_states: int = 200_000, plan_seconds: float = 20.0, use_goals: bool = True,
         seed: int = 0) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="hybrid-player-"))
    server = GameServer(env, workspace, output, max_steps, max_wall_seconds,
                        levels.stop_target(start_level, stop_after_levels))
    session = create_session(harness)
    session.thinking_cap, session.cap_method, session.temperature = thinking_cap, cap_method, temperature
    session.driver = "hybrid"
    session.thinking_fail_limit = thinking_fail_limit
    session.deadline = server.deadline
    controller = None
    error, reason = "", "error"
    started = time.monotonic()
    try:
        from frameworks.hybrid2.qwen import SYSTEM
        session.start(workspace, SYSTEM, model, effort, "player", output, provider=provider)
        controller = Controller(server, session, workspace, output, max_calls=max_calls, max_cost=max_cost,
                                picture=picture, use_qwen=use_qwen, plan_states=plan_states, plan_seconds=plan_seconds,
                                use_goals=use_goals, seed=seed)
        reason = controller.run()
    except Exception as exc:  # recorded in result.json; the run's records stay
        import traceback
        error = f"{type(exc).__name__}: {exc}"
        (output / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    finally:
        server.closed = True
        session.close()
        server.release()
        if controller is not None:
            controller.refit()
            (workspace / "world_model.md").write_text(world_model_text(controller), encoding="utf-8")
            shutil.copyfile(workspace / "world_model.md", output / "world_model.md")
            (output / "model.json").write_text(json.dumps({"legend": controller.model.legend(),
                                                           "rules": controller.model.rules(),
                                                           "unexplained": controller.model.unexplained(),
                                                           "conflicts": controller.model.conflicts(),
                                                           "same_tiles": controller.same_tiles,
                                                           "extra_rules": [{**r, "effect": list(map(list, r["effect"]))} for r in controller.extra_rules]},
                                                          indent=1, default=str), encoding="utf-8")
            (output / "goals.json").write_text(json.dumps([g.as_json() for g in controller.goals], indent=1), encoding="utf-8")
        server.snapshots.final()
        server.files.capture(len(server.actions) + 1, f"at the end ({len(server.actions)} moves)")
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(server.home, ignore_errors=True)
    completed = server.frame.levels_completed - (start_level - 1)
    summary = stats.summarize(output / "replies.jsonl", moves=len(server.actions), levels=completed)
    rows = [json.loads(line) for line in (output / "replies.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()] if (output / "replies.jsonl").is_file() else []
    summary["fails_15k"] = [{"reply": r.get("reply"), "purpose": r.get("purpose"), "thinking_tokens": r.get("thinking_tokens")}
                            for r in rows if r.get("thinking_fail")]
    summary["by_purpose"] = {p: sum(1 for r in rows if r.get("purpose") == p) for p in sorted({r.get("purpose") for r in rows})}
    hybrid = {"calls": controller.calls if controller else 0, "cost_usd": round(controller.cost, 6) if controller else 0,
              "moves_by_kind": controller.counts if controller else {}, "moves_per_level": controller.level_moves if controller else {},
              "goals": [g.as_json() for g in controller.goals] if controller else [],
              "unexplained_moves": len(controller.model.unexplained()) if controller else None,
              "same_tiles": controller.same_tiles if controller else [],
              "extra_rules": len(controller.extra_rules) if controller else 0}
    result = {"status": "error" if error else "completed", "reason": reason, "error": error or None,
              "solved": server.solved, "actions": server.actions, "action_count": len(server.actions),
              "agent_turns": controller.calls if controller else 0,
              "final_state": getattr(server.frame.state, "value", str(server.frame.state)),
              "levels_completed": server.frame.levels_completed, "win_levels": server.frame.win_levels,
              "stop_after_levels": stop_after_levels or None, "wall_seconds": round(time.monotonic() - started, 1),
              "world_model": str(output / "world_model.md") if (output / "world_model.md").is_file() else None,
              "lean": summary, "hybrid": hybrid,
              **levels.result_fields(output / "transitions.jsonl", getattr(env, "game_id", ""), start_level,
                                     stop_after_levels)}
    (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (output / "thinking_stats.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--harness", default="hybrid")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--provider", default="")
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--max-wall-seconds", type=int, default=0)
    parser.add_argument("--thinking-cap", choices=tuple(CAPS), default="unlimited")
    parser.add_argument("--cap-method", choices=CAP_METHOD_CHOICES, default="auto")
    parser.add_argument("--thinking-fail-limit", type=int, default=FAIL_LIMIT,
                        help="a Qwen reply that thinks more than this is logged as a FAIL and dropped (0 = off)")
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--start-level", type=int, default=1)
    parser.add_argument("--stop-after-levels", type=int, default=0)
    parser.add_argument("--max-calls", type=int, default=40, help="Qwen calls at most in the run")
    parser.add_argument("--max-cost", type=float, default=0.7, help="no Qwen call once the run has spent this (USD)")
    parser.add_argument("--no-picture", action="store_true", help="do not send the board picture with Qwen calls")
    parser.add_argument("--no-qwen", action="store_true", help="never call Qwen (goals made by code only)")
    parser.add_argument("--explore-only", action="store_true",
                        help="no goals and no Qwen: exploration alone (the blind-exploration control)")
    parser.add_argument("--seed", type=int, default=0, help="seed of the controller's random choices")
    parser.add_argument("--plan-states", type=int, default=200_000)
    parser.add_argument("--plan-seconds", type=float, default=20)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.harness != "hybrid":
        raise SystemExit("error: the hybrid framework runs only with --harness hybrid")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    config = {"framework": "hybrid", "driver": "controller", "harness": args.harness, "provider": args.provider,
              "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id,
              "backend_url": args.backend_url, "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds,
              "thinking_cap": args.thinking_cap, "cap_method": args.cap_method,
              "thinking_fail_limit": args.thinking_fail_limit, "temperature": args.temperature,
              "start_level": args.start_level, "stop_after_levels": args.stop_after_levels or None,
              "max_calls": args.max_calls, "max_cost": args.max_cost, "picture": not args.no_picture,
              "qwen": not args.no_qwen and not args.explore_only, "explore_only": args.explore_only, "seed": args.seed,
              "plan_states": args.plan_states, "plan_seconds": args.plan_seconds}
    (output / "run_config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, model=args.model, effort=args.effort, provider=args.provider,
                      max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds, thinking_cap=args.thinking_cap,
                      cap_method=args.cap_method, thinking_fail_limit=args.thinking_fail_limit,
                      start_level=args.start_level, stop_after_levels=args.stop_after_levels,
                      temperature=args.temperature, max_calls=args.max_calls, max_cost=args.max_cost,
                      picture=not args.no_picture, use_qwen=not args.no_qwen and not args.explore_only,
                      plan_states=args.plan_states, plan_seconds=args.plan_seconds, use_goals=not args.explore_only,
                      seed=args.seed)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    lean, hybrid = result["lean"], result["hybrid"]
    print(f"levels_completed={result['levels_completed']} actions={result['action_count']} reason={result['reason']} "
          f"calls={hybrid['calls']} thinking_median={lean['thinking_tokens']['median']} "
          f"thinking_max={lean['thinking_tokens']['max']} fails_15k={len(lean['fails_15k'])} cost_usd={hybrid['cost_usd']}"
          + (f" error={result['error']}" if result["error"] else ""))


if __name__ == "__main__":
    main()

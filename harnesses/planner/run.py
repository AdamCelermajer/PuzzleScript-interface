"""Entry of planner: ``python -m harnesses.planner.run --agent opencode --model M --game-id G ...``.

It runs harnesses/agentic/agentic.py ``play()`` unchanged, with two of its names swapped for the run:
``GameServer`` -> server.py's ``PlannerServer`` (do, check, plan) and ``baseline_prompt`` -> prompt.py's module
(the rule-file paragraph, do_tool, check_tool, planner_tool).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from agents.registry import AGENT_IDS
from game.arcade_env import ArcadeEnv
from harnesses.agentic import agentic
from harnesses.agentic.continuation import check_parent_config, load_moves, recorded_parent
from harnesses.planner import prompt
from harnesses.planner.server import PlannerServer


def play(env, output: Path, **kwargs) -> dict:
    servers: list[PlannerServer] = []

    def server(*args, **kw):
        servers.append(PlannerServer(*args, **kw))
        return servers[-1]

    names = {"GameServer": server, "baseline_prompt": prompt.module()}
    saved = {name: getattr(agentic, name) for name in names}
    for name, value in names.items():
        setattr(agentic, name, value)
    try:
        result = agentic.play(env, output, **kwargs)
    finally:
        for name, value in saved.items():
            setattr(agentic, name, value)
    result["planner"] = dict(servers[-1].calls) if servers else {}
    (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--agent", choices=AGENT_IDS, default="opencode")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--provider", default="")
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--max-wall-seconds", type=int, default=0)
    parser.add_argument("--start-level", type=int, default=1)
    parser.add_argument("--stop-after-levels", type=int, default=0)
    parser.add_argument("--continue-from", type=Path, default=None,
                        help="A stopped or failed planner run: the same game, files, move count and conversation.")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    if args.continue_from:  # the same game, settings and agent; a parent that finished its game is refused
        try:
            check_parent_config(args.continue_from, output, {
                "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id,
                "start_level": args.start_level, "stop_after_levels": args.stop_after_levels,
                "provider": args.provider, "agent": args.agent, "driver": "agent"})
            load_moves(args.continue_from, args.max_steps)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"error: {exc}") from exc
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "framework": "planner", "driver": "agent", "harness": args.agent, "provider": args.provider,
        "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id, "backend_url": args.backend_url,
        "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds, "start_level": args.start_level,
        "stop_after_levels": args.stop_after_levels or None,
        "continuation_from": recorded_parent(output, args.continue_from) if args.continue_from else None,
        "restore_context": bool(args.continue_from)}, indent=2), encoding="utf-8")
    env = None
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, agent=args.agent, model=args.model, effort=args.effort, provider=args.provider,
                      max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds, harness_dir=None,
                      stop_after_levels=args.stop_after_levels, start_level=args.start_level,
                      parent=args.continue_from, restore_context=bool(args.continue_from))
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    finally:
        if hasattr(env, "close"):  # frees the game service's sessions
            env.close()
    print(f"levels_completed={result['levels_completed']} actions={result['action_count']} reason={result['reason']} "
          f"check={result['planner'].get('check', 0)} plan={result['planner'].get('plan', 0)}")
    if result.get("status") == "error":
        raise SystemExit(f"error: {result.get('error')}")


if __name__ == "__main__":
    main()

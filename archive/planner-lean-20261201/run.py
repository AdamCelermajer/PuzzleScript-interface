"""Entry of planner_lean: ``python -m harnesses.planner_lean.run --agent lean-loop --model M --game-id G ...``.

It runs harnesses/agentic/agentic.py ``play()`` unchanged, with these of its names swapped for the run:
``GameServer`` -> ``LeanServer`` (server.py), ``baseline_prompt`` -> prompt.py's module, the prompt that opens
each turn after the first (``NO_ACTION``) and the idle limit (``IDLE_TURNS``). It needs an agent that runs a hook
after every tool call and summarizes on request: lean-loop.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from harnesses.agentic import agentic
from harnesses.planner_lean import prompt
from harnesses.planner_lean.server import LeanServer
from game.arcade_env import ArcadeEnv
from agents.registry import AGENT_IDS, session_class

NEEDS = {"after_tool", "context_summary"}
# Opens every turn after the first: a turn ends with a reply without a tool call, often reasoning that ran out.
NO_ACTION = ("Your last turn ended (a reply without a tool call ends a turn). If you were working out moves or rules "
             "in your head, put them into rules.py or plan.py and use plan. The game is not finished: levels "
             "{levels}/{total}{left}. Keep playing.")
# Turns in a row without a game action before the run ends as idle (writing rules.py and planning are such turns).
IDLE_TURNS = 4


def play(env, output: Path, **kwargs) -> dict:
    servers: list[LeanServer] = []

    def server(*args, **kw):
        servers.append(LeanServer(*args, **kw))
        return servers[-1]

    names = {"GameServer": server, "baseline_prompt": prompt.module(), "CONTINUE_PROMPT": NO_ACTION,
             "IDLE_TURNS": IDLE_TURNS}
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
    parser.add_argument("--agent", choices=AGENT_IDS, default="lean-loop")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--provider", default="")
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--max-wall-seconds", type=int, default=0)
    parser.add_argument("--start-level", type=int, default=1)
    parser.add_argument("--stop-after-levels", type=int, default=0)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if not NEEDS <= session_class(args.agent).capabilities:
        raise SystemExit(f"error: planner_lean needs an agent with an after-tool hook and summaries (lean-loop), "
                         f"not {args.agent}")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "framework": "planner_lean", "driver": "agent", "harness": args.agent, "provider": args.provider,
        "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id, "backend_url": args.backend_url,
        "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds, "start_level": args.start_level,
        "stop_after_levels": args.stop_after_levels or None}, indent=2), encoding="utf-8")
    env = None
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, agent=args.agent, model=args.model, effort=args.effort, provider=args.provider,
                      max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds, harness_dir=None,
                      stop_after_levels=args.stop_after_levels, start_level=args.start_level)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    finally:
        if hasattr(env, "close"):
            env.close()
    print(f"levels_completed={result['levels_completed']} actions={result['action_count']} reason={result['reason']} "
          f"calls={result['planner']}")
    if result.get("status") == "error":
        raise SystemExit(f"error: {result.get('error')}")


if __name__ == "__main__":
    main()

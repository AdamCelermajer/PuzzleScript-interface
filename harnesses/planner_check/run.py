"""Entry of planner_check: ``python -m harnesses.planner_check.run --agent opencode --setup hook|tool|nov26-summary``.

It runs harnesses/agentic/agentic.py ``play()`` unchanged, with two of its names swapped for the run:
``GameServer`` -> planner_loop's ``PlannerServer`` (do, check, plan; its answers given the new tool names for
hook and tool) and ``baseline_prompt`` -> prompt.py's module for ``--setup``. ``hook`` needs an agent that runs a
hook after every tool call, ``nov26-summary`` also summaries on request (lean-loop, OpenCode).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from agents.registry import AGENT_IDS, session_class
from game.arcade_env import ArcadeEnv
from harnesses.agentic import agentic
from harnesses.planner_check import prompt
from harnesses.planner_loop.server import PlannerServer


NEEDS = {"hook": {"after_tool"}, "tool": set(), "nov26-summary": {"after_tool", "context_summary"}}


class Server(PlannerServer):
    setup = "hook"

    def handle(self, command: str, action: str) -> tuple[bool, str]:
        ok, text = super().handle(command, action)
        return ok, prompt.renamed(text, self.setup)


def play(env, output: Path, check: str, **kwargs) -> dict:
    servers: list[Server] = []

    def server(*args, **kw):
        kw.pop("parent", None)
        servers.append(Server(*args, **kw))
        servers[-1].setup = check
        return servers[-1]

    names = {"GameServer": server, "baseline_prompt": prompt.module(check)}
    saved = {name: getattr(agentic, name) for name in names}
    for name, value in names.items():
        setattr(agentic, name, value)
    try:
        result = agentic.play(env, output, **kwargs)
    finally:
        for name, value in saved.items():
            setattr(agentic, name, value)
    result["planner"] = dict(servers[-1].calls) if servers else {}
    result["setup"] = check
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
    parser.add_argument("--setup", choices=prompt.SETUPS, required=True,
                        help="hook: renamed tools, checked after every change to rules.py; tool: renamed tools and "
                             "check_tool; nov26-summary: the 26 Nov prompt and tools plus a summary at each new level")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if not NEEDS[args.setup] <= session_class(args.agent).capabilities:
        raise SystemExit(f"error: --setup {args.setup} needs an agent with "
                         f"{' and '.join(sorted(NEEDS[args.setup]))} (lean-loop, opencode), not {args.agent}")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "framework": "planner_check", "driver": "agent", "harness": args.agent, "provider": args.provider,
        "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id, "backend_url": args.backend_url,
        "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds, "start_level": args.start_level,
        "stop_after_levels": args.stop_after_levels or None, "setup": args.setup}, indent=2), encoding="utf-8")
    env = None
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, args.setup, agent=args.agent, model=args.model, effort=args.effort,
                      provider=args.provider, max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds,
                      harness_dir=None, stop_after_levels=args.stop_after_levels, start_level=args.start_level)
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

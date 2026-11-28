"""Entry of the planner harness: ``python -m harnesses.planner.run --agent opencode --model M --game-id G ...``.

It runs harnesses/agentic/agentic.py ``play()`` itself, unchanged, and swaps two of that module's names
for the length of the run (harnesses/agentic/ is not edited):

- ``GameServer`` -> ``PlannerServer`` (server.py): the baseline's server plus the check and plan commands;
- ``baseline_prompt`` -> the same prompt module with one paragraph added to the system prompt and the
  check and plan tools added beside do (prompt.py).

An agent with the ``after_tool`` capability (lean-loop) runs in auto-check mode: only do and plan are
offered, and rules.py is checked automatically whenever it changes (prompt.py). ``auto_check`` in
run_config.json and result.json says which mode a run used.

Everything else is the agentic baseline: the same session, turns, observations and records. No
thinking limit and no cap.
"""
from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path

from harnesses.agentic import agentic
from harnesses.planner import prompt as planner_prompt
from harnesses.planner.server import PlannerServer
from game.arcade_env import ArcadeEnv
from agents.registry import AGENT_IDS, session_class


@contextlib.contextmanager
def substituted(**names):
    saved = {name: getattr(agentic, name) for name in names}
    for name, value in names.items():
        setattr(agentic, name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(agentic, name, value)


def auto_check(agent: str) -> bool:
    """rules.py is checked automatically (no check tool) when the agent calls a hook after every tool call."""
    return "after_tool" in session_class(agent).capabilities


def play(env, output: Path, **kwargs) -> dict:
    servers: list[PlannerServer] = []
    automatic = auto_check(kwargs["agent"])

    def server(*args, **kw):
        servers.append(PlannerServer(*args, **kw))
        return servers[-1]

    with substituted(GameServer=server, baseline_prompt=planner_prompt.module(auto_check=automatic)):
        result = agentic.play(env, output, **kwargs)
    result["planner"] = dict(servers[-1].calls) if servers else {}
    result["auto_check"] = automatic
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
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "framework": "planner", "driver": "agent", "harness": args.agent, "provider": args.provider,
        "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id, "backend_url": args.backend_url,
        "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds, "start_level": args.start_level,
        "stop_after_levels": args.stop_after_levels or None, "auto_check": auto_check(args.agent)}, indent=2),
        encoding="utf-8")
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, agent=args.agent, model=args.model, effort=args.effort, provider=args.provider,
                      max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds, harness_dir=None,
                      stop_after_levels=args.stop_after_levels, start_level=args.start_level)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    print(f"levels_completed={result['levels_completed']} actions={result['action_count']} reason={result['reason']} "
          f"check={result['planner'].get('check', 0)} plan={result['planner'].get('plan', 0)}")


if __name__ == "__main__":
    main()

"""Entry of planner_loop: ``python -m harnesses.planner_loop.run --agent lean-loop --model M --game-id G ...``.

It runs harnesses/agentic/agentic.py ``play()`` unchanged, with two of its names swapped for the run:
``GameServer`` -> ``PlannerServer`` (server.py: do, check, plan) and ``baseline_prompt`` -> prompt.py's module (the
rule-file paragraph, the plan tool, the automatic check after every rules.py change, the level summary).
It needs an agent that runs a hook after every tool call and summarizes on request: lean-loop or OpenCode
(agents/opencode.py: a plugin hook and a summary turn); ``--continue-from`` also needs restoring (lean-loop).

``--continue-from PARENT`` extends a finished run: the parent's moves are replayed and counted (``--max-steps``
is the new total), its folder is restored, and the conversation goes on from where its last game turn left it.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from harnesses.agentic import agentic
from harnesses.agentic import prompt as baseline_prompt
from harnesses.planner_loop import prompt
from harnesses.planner_loop.server import PlannerServer
from game.arcade_env import ArcadeEnv
from agents.registry import AGENT_IDS, create_session as new_session, session_class

NEEDS = {"after_tool", "context_summary"}
NEEDS_TO_CONTINUE = NEEDS | {"restore_context"}
# The first message of a continued run (its folder is a new one, so paths in the restored conversation may name
# the parent's).
CONTINUE_PROMPT = ("The game goes on with more actions: levels {levels}/{total}{left}. Your folder is as you left it; "
                   "it is your current working folder now (use paths relative to it). Keep playing.\n\n{observation}")


def parent_context(parent: Path) -> list[dict] | None:
    """The parent's conversation as its last game turn left it: the messages of the first recorded request that
    carries the end-of-game report prompt, cut just before that prompt. None if there is none (the parent ended
    in an error)."""
    head = baseline_prompt.REPORT_PROMPT.split("{", 1)[0]
    calls = [path for path in (parent / "calls").glob("*.json") if path.stem.isdigit()]
    for path in sorted(calls, key=lambda path: int(path.stem)):
        messages = (json.loads(path.read_text(encoding="utf-8")).get("request") or {}).get("messages") or []
        for index, message in enumerate(messages):
            text = message.get("content")
            if message.get("role") == "user" and isinstance(text, str) and text.startswith(head):
                return messages[:index]
    return None


def play(env, output: Path, **kwargs) -> dict:
    servers: list[PlannerServer] = []
    parent = kwargs.get("parent")
    context = parent_context(Path(parent)) if parent is not None else None
    restored = {"messages": 0}

    def server(*args, **kw):
        args = list(args)
        if len(args) > 7:  # agentic.play passes the parent positionally; this server replays it itself
            kw["continue_from"], args[7] = args[7], None
        else:
            kw["continue_from"] = kw.pop("parent", None)
        servers.append(PlannerServer(*args, **kw))
        return servers[-1]

    def create_session(agent):
        session = new_session(agent)
        if context is None or restored["messages"]:
            return session
        start = session.start

        def start_then_restore(*args, **kw):  # the conversation goes on in the first session only
            started = start(*args, **kw)
            restored["messages"] = session.restore_conversation(context, Path(parent) / "calls")
            return started

        session.start = start_then_restore
        return session

    names = {"GameServer": server, "baseline_prompt": prompt.module()}
    if context is not None:
        names.update(create_session=create_session, RESTART_PROMPT=CONTINUE_PROMPT)
    saved = {name: getattr(agentic, name) for name in names}
    for name, value in names.items():
        setattr(agentic, name, value)
    try:
        result = agentic.play(env, output, **kwargs)
    finally:
        for name, value in saved.items():
            setattr(agentic, name, value)
    result["planner"] = dict(servers[-1].calls) if servers else {}
    if parent is not None:
        result["continued_from"] = str(parent)
        result["restored_messages"] = restored["messages"]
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
    parser.add_argument("--continue-from", type=Path, default=None, help="extend this finished run")
    parser.add_argument("--summary", choices=sorted(prompt.SUMMARIES), default="facts",
                        help="the summary at a new level: facts and guesses only, or the 29 Nov text (old)")
    args = parser.parse_args(argv)
    prompt.LEVEL_SUMMARY = prompt.SUMMARIES[args.summary]  # read by summary_hook when a level is completed
    needs = NEEDS_TO_CONTINUE if args.continue_from else NEEDS
    if not needs <= session_class(args.agent).capabilities:
        raise SystemExit(f"error: planner_loop needs an agent with an after-tool hook and summaries (lean-loop, "
                         f"opencode){' and restoring (lean-loop) to continue a run' if args.continue_from else ''}, "
                         f"not {args.agent}")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "framework": "planner_loop", "driver": "agent", "harness": args.agent, "provider": args.provider,
        "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id, "backend_url": args.backend_url,
        "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds, "start_level": args.start_level,
        "stop_after_levels": args.stop_after_levels or None, "summary": args.summary,
        "continued_from": str(args.continue_from) if args.continue_from else None}, indent=2), encoding="utf-8")
    env = None
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, agent=args.agent, model=args.model, effort=args.effort, provider=args.provider,
                      max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds, harness_dir=None,
                      stop_after_levels=args.stop_after_levels, start_level=args.start_level,
                      parent=args.continue_from)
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

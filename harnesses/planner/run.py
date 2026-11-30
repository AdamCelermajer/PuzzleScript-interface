"""Entry of the planner harness: ``python -m harnesses.planner.run --agent opencode --model M --game-id G ...``.

It runs harnesses/agentic/agentic.py ``play()`` itself, unchanged, and swaps some of that module's names
for the length of the run (``substituted``; harnesses/agentic/ is not edited):

- ``GameServer`` -> ``PlannerServer`` (server.py): the baseline's server plus the check, plan and play commands;
- ``baseline_prompt`` -> the same prompt module with one paragraph added to the system prompt and the
  planner's tools added beside do (prompt.py).

An agent with the ``after_tool`` capability (lean-loop) runs in auto-check mode: do, play and plan are
offered (no check tool), rules.py is checked automatically whenever it changes, this level's moves apart from
the earlier levels', a tile number new to the run is named under the grid, every turn after the first is
opened with ``NO_ACTION_PROMPT`` instead of the baseline's ``CONTINUE_PROMPT``, and the run ends as idle
only after ``IDLE_TURNS`` turns in a row without a game action (the baseline's is 2), since writing
rules.py and calling plan are turns without one (prompt.py, server.py). If it can also summarize on
request (``context_summary``), its history is summarized at every new level (prompt.py). ``auto_check`` and
``level_summary`` in run_config.json and result.json say which a run used.

``--continue-from PARENT`` extends a finished planner run: the parent's moves are replayed and counted
(``--max-steps`` is the new total), its folder is restored, and an agent with ``restore_context``
(lean-loop) goes on from the parent's conversation as it stood before the end-of-game report
(``parent_context``); any other agent starts a new session in the same folder. In auto-check mode the
tile numbers on the parent's boards count as seen.

Everything else is the agentic baseline: the same session, turns, observations and records. No
thinking limit and no cap.
"""
from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path

from harnesses.agentic import agentic
from harnesses.agentic import prompt as baseline_prompt
from harnesses.planner import prompt as planner_prompt
from harnesses.planner.server import PlannerServer
from game.arcade_env import ArcadeEnv
from agents.registry import AGENT_IDS, create_session as new_session, session_class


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


def level_summary(agent: str) -> bool:
    """The history is summarized at every new level (auto-check mode and an agent that summarizes on request)."""
    return auto_check(agent) and "context_summary" in session_class(agent).capabilities


# The first message of an extended run whose conversation goes on (true for a new session too). The folder is a new
# one, so paths in the restored conversation may name the parent's.
CONTINUE_PROMPT = ("The game goes on with more actions: levels {levels}/{total}{left}. Your folder is as you left it; "
                   "it is your current working folder now (use paths relative to it). Keep playing.\n\n{observation}")


# Auto-check mode: what opens every turn after the first (the baseline's CONTINUE_PROMPT says only the last
# sentence). A turn ends with a reply without a tool call, often reasoning that ran into the output limit.
NO_ACTION_PROMPT = ("Your last turn ended (a reply without a tool call ends a turn). If you were working out moves "
                    "or rules in your head, put them into rules.py (or plan.py) and use plan instead. "
                    "The game is not finished: levels {levels}/{total}{left}. Keep playing.")
# Auto-check mode: turns in a row without a game action before the run ends as idle (the baseline's is 2).
IDLE_TURNS = 4


def parent_context(parent: Path) -> list[dict] | None:
    """The parent's conversation as its last game turn left it: the messages of the first recorded request
    that carries the end-of-game report prompt, cut just before that prompt. None if there is none (the
    parent ended in an error)."""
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
    automatic = auto_check(kwargs["agent"])
    parent = kwargs.get("parent")
    restores = parent is not None and "restore_context" in session_class(kwargs["agent"]).capabilities
    context = parent_context(Path(parent)) if restores else None
    restored = {"messages": 0}
    shim = planner_prompt.module(auto_check=automatic)

    def server(*args, **kw):
        args = list(args)
        if len(args) > 7:  # agentic.play passes the parent positionally; the planner replays it itself
            kw["continue_from"], args[7] = args[7], None
        else:
            kw["continue_from"] = kw.pop("parent", None)
        servers.append(PlannerServer(*args, **kw))
        servers[-1].per_level_check = servers[-1].play_tool = automatic
        if automatic and kw["continue_from"] is not None:  # the parent's tile numbers are not new
            shim.seed_tiles(grid for move in servers[-1].moves for grid in (move["before"], move["after"]))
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

    names = {"GameServer": server, "baseline_prompt": shim}
    if automatic:
        names.update(CONTINUE_PROMPT=NO_ACTION_PROMPT, IDLE_TURNS=IDLE_TURNS)
    if context is not None:
        names.update(create_session=create_session, RESTART_PROMPT=CONTINUE_PROMPT)
    with substituted(**names):
        result = agentic.play(env, output, **kwargs)
    result["planner"] = dict(servers[-1].calls) if servers else {}
    result["auto_check"] = automatic
    result["level_summary"] = level_summary(kwargs["agent"])
    if parent is not None:
        result["continued_from"] = str(parent)
        result["restored_messages"] = restored["messages"]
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
    parser.add_argument("--continue-from", type=Path, default=None, help="extend this finished planner run")
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "framework": "planner", "driver": "agent", "harness": args.agent, "provider": args.provider,
        "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id, "backend_url": args.backend_url,
        "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds, "start_level": args.start_level,
        "stop_after_levels": args.stop_after_levels or None, "auto_check": auto_check(args.agent),
        "level_summary": level_summary(args.agent),
        "continued_from": str(args.continue_from) if args.continue_from else None}, indent=2),
        encoding="utf-8")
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

"""Entry of the lean framework: ``python -m frameworks.lean.run --model M --game-id G --backend-url U ...``.

The game is the baseline's agent-driven game server (frameworks/baseline/agentic.py ``GameServer``),
called in-process: it owns the game session and the move budget and records every move in the
baseline shape (transitions.jsonl, frames/, agent_files/, result.json), so the workbench shows the run.
The model's folder holds rules.py, notes.md and world_model.md (both together, snapshotted like the
baseline's). The model call is the ``lean`` harness (harnesses/lean.py); the loop is player.py.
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
from frameworks.lean import prompt, stats
from frameworks.lean.player import LeanPlayer
from game.arcade_env import ArcadeEnv
from harnesses.lean import CAP_METHOD_CHOICES, CAPS, FAIL_COUNTER, FAIL_COUNTERS, FAIL_LIMIT
from harnesses.registry import create_session

TOOL_SWITCHES = ("changes", "checker", "planner", "player", "untried", "movelog")


def play(env, output: Path, *, model: str, effort: str, provider: str, max_steps: int, max_wall_seconds: float,
         tools: prompt.Tools, thinking_cap: str, cap_method: str, max_replies: int, start_level: int = 1,
         stop_after_levels: int = 0, temperature: float | None = None, harness: str = "lean",
         thinking_fail_limit: int = FAIL_LIMIT, fail_counter: str = FAIL_COUNTER) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="lean-player-"))
    server = GameServer(env, workspace, output, max_steps, max_wall_seconds,
                        levels.stop_target(start_level, stop_after_levels))
    session = create_session(harness)
    session.thinking_cap, session.cap_method, session.temperature = thinking_cap, cap_method, temperature
    session.driver = "lean"
    session.thinking_fail_limit, session.fail_counter = thinking_fail_limit, fail_counter
    session.deadline = server.deadline  # the wall-clock limit holds inside a streamed call too
    player = None
    error, reason = "", "error"
    started = time.monotonic()
    try:
        session.start(workspace, prompt.system_prompt(tools), model, effort, "player", output, provider=provider)
        player = LeanPlayer(server, session, tools, workspace, output, max_replies=max_replies)
        reason = player.run()
    except Exception as exc:  # recorded in result.json; the run's records stay
        error = f"{type(exc).__name__}: {exc}"
    finally:
        server.closed = True
        session.close()
        server.release()
        for name in ("rules.py", "notes.md", "world_model.md"):
            if (workspace / name).is_file():
                shutil.copyfile(workspace / name, output / name)
        server.snapshots.final()
        server.files.capture(len(server.actions) + 1, f"at the end ({len(server.actions)} moves)")
        shutil.copytree(workspace, output / "workspace", dirs_exist_ok=True)
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(server.home, ignore_errors=True)
    completed = server.frame.levels_completed - (start_level - 1)
    summary = stats.summarize(output / "replies.jsonl", moves=len(server.actions), levels=completed)
    result = {"status": "error" if error else "completed", "reason": reason, "error": error or None,
              "solved": server.solved, "actions": server.actions, "action_count": len(server.actions),
              "agent_turns": player.replies if player else 0,
              "final_state": getattr(server.frame.state, "value", str(server.frame.state)),
              "levels_completed": server.frame.levels_completed, "win_levels": server.frame.win_levels,
              "stop_after_levels": stop_after_levels or None, "wall_seconds": round(time.monotonic() - started, 1),
              "world_model": str(output / "world_model.md") if (output / "world_model.md").is_file() else None,
              "fail": player.fail if player else None,
              "lean": summary,
              **levels.result_fields(output / "transitions.jsonl", getattr(env, "game_id", ""), start_level,
                                     stop_after_levels)}
    (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (output / "thinking_stats.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--harness", default="lean")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--provider", default="")
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--max-steps", type=int, default=200)
    parser.add_argument("--max-replies", type=int, default=0, help="0: as many as --max-steps")
    parser.add_argument("--max-wall-seconds", type=int, default=0)
    parser.add_argument("--thinking-cap", choices=tuple(CAPS), default="unlimited")
    parser.add_argument("--cap-method", choices=CAP_METHOD_CHOICES, default="auto")
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--start-level", type=int, default=1)
    parser.add_argument("--stop-after-levels", type=int, default=0)
    for name in TOOL_SWITCHES:
        parser.add_argument(f"--no-{name}", action="store_true", help=f"switch the {name} tool off")
    parser.add_argument("--autoplay", action="store_true", help="play a found plan without asking the model")
    parser.add_argument("--plan-states", type=int, default=100_000)
    parser.add_argument("--plan-seconds", type=float, default=10)
    parser.add_argument("--recent", type=int, default=1, help="earlier replies shown again (text, no thinking)")
    parser.add_argument("--keep-thinking", type=int, default=0, help="earlier replies whose thinking is shown again")
    parser.add_argument("--no-picture", action="store_true", help="do not send the board picture with each call")
    parser.add_argument("--rules", choices=("optional", "required"), default="optional",
                        help="optional: prose notes first, rules.py if the model wants it; required: the Stage 1 setup")
    parser.add_argument("--thinking-fail-limit", type=int, default=FAIL_LIMIT,
                        help="a reply that thinks more than this ends the run as a FAIL (0 = off)")
    parser.add_argument("--fail-counter", choices=FAIL_COUNTERS, default=FAIL_COUNTER,
                        help="how the thinking is counted while streaming, for the early cut")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.harness != "lean":
        raise SystemExit("error: the lean framework runs only with --harness lean")
    tools = prompt.Tools(**{name: not getattr(args, f"no_{name}") for name in TOOL_SWITCHES},
                         autoplay=args.autoplay, plan_states=args.plan_states, plan_seconds=args.plan_seconds,
                         recent=args.recent, keep_thinking=args.keep_thinking, picture=not args.no_picture,
                         rules=args.rules)
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    config = {"framework": "lean", "driver": "agent", "harness": args.harness, "provider": args.provider,
              "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id,
              "backend_url": args.backend_url, "max_steps": args.max_steps, "max_replies": args.max_replies or args.max_steps,
              "max_wall_seconds": args.max_wall_seconds, "thinking_cap": args.thinking_cap,
              "cap_method": args.cap_method, "thinking_fail_limit": args.thinking_fail_limit,
              "fail_counter": args.fail_counter, "temperature": args.temperature, "start_level": args.start_level,
              "stop_after_levels": args.stop_after_levels or None, "tools": vars(tools)}
    (output / "run_config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, model=args.model, effort=args.effort, provider=args.provider,
                      max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds, tools=tools,
                      thinking_cap=args.thinking_cap, cap_method=args.cap_method,
                      max_replies=args.max_replies or args.max_steps, start_level=args.start_level,
                      stop_after_levels=args.stop_after_levels, temperature=args.temperature,
                      thinking_fail_limit=args.thinking_fail_limit, fail_counter=args.fail_counter)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    lean = result["lean"]
    print(f"levels_completed={result['levels_completed']} actions={result['action_count']} reason={result['reason']} "
          f"replies={lean['replies']} thinking_median={lean['thinking_tokens']['median']} "
          f"thinking_max={lean['thinking_tokens']['max']} input={lean['input_tokens']} cost_usd={lean['cost_usd']}"
          + (f" error={result['error']}" if result["error"] else ""))


if __name__ == "__main__":
    main()

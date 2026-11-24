"""Entry of lean_oc: ``python -m frameworks.lean_oc.run --harness opencode --model M --game-id G ... [--solver]``.

lean_oc builds up from the agentic baseline that worked (Stage 1 run D1): it runs
frameworks/baseline/agentic.py ``play()`` itself, unchanged, and swaps three of that module's names
for the length of the run (frameworks/baseline/ is not edited):

- ``GameServer`` -> ``LeanOCServer`` (server.py): the baseline's server plus, with ``--solver``,
  board.json and moves.json in the agent's folder and the agent's own solve.py run by the harness at
  each new level and after each surprise; and the 15k rule's game over.
- ``baseline_prompt`` -> the same prompt module, with one paragraph about board.json, moves.json and
  solve.py added to the system prompt when ``--solver`` is on (nothing changes without it).
- ``create_session`` -> the same sessions, with a ``StreamWatch`` (harnesses/lean.py) on their call
  recorder: a reply that thinks more than ``--thinking-fail-limit`` tokens is cut (or held back before
  its answer) and the run ends as ``thinking_over_15k``.

Without ``--solver`` the run is D1 (the agentic baseline) with only the 15k rule added.
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import json
import types
from pathlib import Path

from frameworks.baseline import agentic
from frameworks.baseline import prompt as baseline_prompt
from frameworks.lean_oc.server import SOLVER_NOTE, FailState, LeanOCServer
from game.arcade_env import ArcadeEnv
from harnesses.lean import FAIL_LIMIT, StreamWatch
from harnesses.registry import HARNESS_IDS


def prompt_module(solver: bool):
    """The baseline prompt module, with the solver paragraph added to the system prompt when on."""
    shim = types.SimpleNamespace(**{name: getattr(baseline_prompt, name) for name in dir(baseline_prompt)
                                    if not name.startswith("__")})
    if solver:
        shim.system_prompt = lambda *args, **kwargs: baseline_prompt.system_prompt(*args, **kwargs) + SOLVER_NOTE
    return shim


def watched_sessions(state: FailState):
    """``create_session`` whose sessions get the 15k StreamWatch on their recorder once started."""
    original = agentic.create_session

    def create(harness: str):
        session = original(harness)
        start = session.start

        def start_with_watch(*args, **kwargs):
            started = start(*args, **kwargs)
            recorder = getattr(session, "recorder", None)
            if recorder is not None and state.limit:
                def watch(body: bytes | None):
                    try:
                        streamed = bool(json.loads(body or b"{}").get("stream"))
                    except ValueError:
                        streamed = False
                    return StreamWatch(state.limit, state.stop, body) if streamed else None
                recorder.watch = watch
                if state.fail:
                    recorder.blocked = "the run ended: a reply thought more than the limit"
                state.recorders.append(recorder)
            return started

        session.start = start_with_watch
        return session

    return create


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


def play(env, output: Path, *, solver: bool, thinking_fail_limit: int, **kwargs) -> dict:
    state = FailState(thinking_fail_limit, output)
    with substituted(GameServer=functools.partial(LeanOCServer, solver=solver, state=state),
                     baseline_prompt=prompt_module(solver), create_session=watched_sessions(state)):
        result = agentic.play(env, output, **kwargs)
    result["fail"] = state.fail
    result["lean_oc"] = {"solver": solver, "thinking_fail_limit": thinking_fail_limit,
                         "solver_runs": sum(1 for _ in (output / "solver_runs.jsonl").open(encoding="utf-8"))
                         if (output / "solver_runs.jsonl").is_file() else 0}
    (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--harness", choices=HARNESS_IDS, default="opencode")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--provider", default="")
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--max-steps", type=int, default=200)
    parser.add_argument("--max-wall-seconds", type=int, default=0)
    parser.add_argument("--start-level", type=int, default=1)
    parser.add_argument("--stop-after-levels", type=int, default=0)
    parser.add_argument("--solver", action="store_true", help="board.json, moves.json and the agent's solve.py run by the harness")
    parser.add_argument("--thinking-fail-limit", type=int, default=FAIL_LIMIT,
                        help="a reply that thinks more than this ends the run as a FAIL (0 = off)")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "framework": "lean_oc", "driver": "agent", "harness": args.harness, "provider": args.provider,
        "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id, "backend_url": args.backend_url,
        "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds, "start_level": args.start_level,
        "stop_after_levels": args.stop_after_levels or None, "solver": args.solver,
        "thinking_fail_limit": args.thinking_fail_limit}, indent=2), encoding="utf-8")
    try:
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, solver=args.solver, thinking_fail_limit=args.thinking_fail_limit,
                      harness=args.harness, model=args.model, effort=args.effort, provider=args.provider,
                      max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds, harness_dir=None,
                      stop_after_levels=args.stop_after_levels, start_level=args.start_level)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    print(f"levels_completed={result['levels_completed']} actions={result['action_count']} reason={result['reason']}"
          + (f" fail={result['fail']['thinking_tokens']}" if result.get("fail") else ""))


if __name__ == "__main__":
    main()

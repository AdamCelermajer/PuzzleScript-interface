"""Probe hybrid2's Qwen question on recorded development boards, before any paid run plays.

    uv run python scripts/hybrid2_probe.py --out output/hybrid2/probe --point RUN_DIR:MOVE ...

For each point (a free no-Qwen dev run and a move number) the model is fitted on the run's moves up to
there, the question is built as the controller builds it (``--question state``: qwen.state_prompt with
code's first 8 candidates; ``pick``: the closed pick), with the recorded picture of that board, and sent
once through the ``hybrid`` harness (Chutes only, no fallbacks). Thinking tokens, the answer and the
parsed goals are printed and saved (``probe.json``; the calls in ``calls/``), with the council's pass
criteria. A sealed test game is refused.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frameworks.hybrid2 import goals as goal_language  # noqa: E402
from frameworks.hybrid2 import qwen  # noqa: E402
from frameworks.hybrid2.model import Model, Move  # noqa: E402
from harnesses.registry import create_session  # noqa: E402

SPLIT = json.loads((Path(__file__).resolve().parents[1] / "frameworks/hybrid2/games.json").read_text(encoding="utf-8"))


def prompt_at(run: Path, upto: int, kind: str) -> tuple[str, Path | None, dict]:
    config = json.loads((run / "run_config.json").read_text(encoding="utf-8"))
    if config["game_id"] in SPLIT["sealed_test"] + SPLIT.get("sealed_test_2", []):
        raise SystemExit(f"refused: {config['game_id']} is a sealed test game")
    rows = [json.loads(line) for line in (run / "transitions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    moves = [Move.from_record(r) for r in rows[:upto]]
    model = Model.fit(moves)
    last = rows[upto - 1]
    board = last["after"]["grid"]
    level = int(last["after"].get("levels_completed") or 0)
    levels = int(last["after"].get("win_levels") or 0)
    picture = run / "frames" / f"{upto:03d}.png"
    state = model.current if model.current is not None and len(model.current) == len(board) * len(board[0]) \
        else model.initial(board)
    info = {"game": config["game_id"], "move": upto, "level": level + 1, "kind": kind}
    options = goal_language.candidates(model, state, set())
    info["options"] = [g.text() for g in options]
    info["tiles"] = sorted({x for row in board for x in row} | set(model.floors) | set(model.mover_of))
    if kind == "pick":
        text = qwen.goal_prompt(model, board, level + 1, levels, upto, [], [qwen.goal_text(g) for g in options[:len(qwen.LETTERS)]])
    else:
        text = qwen.state_prompt(model, board, level + 1, levels, upto, [], [qwen.goal_json(g) for g in options[:8]])
    return text, (picture if picture.is_file() else None), info


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--point", action="append", required=True, help="RUN_DIR:MOVE")
    parser.add_argument("--model", default="openrouter/qwen/qwen3.8-27b")
    parser.add_argument("--effort", default="xhigh")
    parser.add_argument("--provider", default="chutes")
    parser.add_argument("--question", choices=("state", "pick"), default="state")
    parser.add_argument("--dry-run", action="store_true", help="print the prompts, call nothing")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    points = [(Path(spec.rsplit(":", 1)[0]), int(spec.rsplit(":", 1)[1]), args.question) for spec in args.point]
    if args.dry_run:
        for run, upto, kind in points:
            text, picture, info = prompt_at(run, upto, kind)
            print(f"===== {info} picture={picture}\n{text}\n")
        return
    os.environ.setdefault("HARNESS_ALLOW_HOST", "1")
    workspace = Path(tempfile.mkdtemp(prefix="hybrid2-probe-"))
    session = create_session("hybrid")
    session.thinking_cap, session.cap_method, session.temperature = "unlimited", "auto", None
    session.driver, session.thinking_fail_limit = "hybrid", 15000
    session.start(workspace, qwen.SYSTEM, args.model, args.effort, "player", args.out, provider=args.provider)
    results = []
    try:
        for run, upto, kind in points:
            text, picture, info = prompt_at(run, upto, kind)
            pictures = []
            if picture is not None:
                shutil.copyfile(picture, workspace / "frame.png")
                pictures = [workspace / "frame.png"]
            session.system_prompt = qwen.SYSTEM
            result = session.turn(text, pictures)
            record = dict(session.replies[-1])
            if kind == "pick":
                picks, problem = qwen.parse_pick(result.text or "", min(len(info["options"]), len(qwen.LETTERS)))
                parsed = {"goals": [info["options"][i] for i in picks], "problem": problem}
            else:
                goals, problem = qwen.parse_goals(result.text or "", set(info["tiles"]))
                parsed = {"goals": [g.text() for g in goals], "problem": problem}
            row = {**info, "kind": kind, "thinking_tokens": record.get("thinking_tokens"), "fail": bool(record.get("thinking_fail")),
                   "cost_usd": record.get("cost_usd"), "answer": (result.text or "")[:600], "parsed": parsed}
            results.append(row)
            print(json.dumps(row))
    finally:
        session.close()
        (args.out / "probe.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
        shutil.rmtree(workspace, ignore_errors=True)
    thinking = sorted(int(r["thinking_tokens"] or 0) for r in results)
    over = sum(1 for r in results if r["fail"])
    valid = sum(1 for r in results if r["parsed"]["goals"])
    median = thinking[len(thinking) // 2] if thinking else 0
    passed = len(results) >= 10 and over <= 1 and median < 8000 and valid >= 8
    print(f"probe: {len(results)} replies, {over} over 15k, median thinking {median:,}, {valid} valid answers -> "
          f"{'PASS' if passed else 'FAIL'} (council: 10 boards, at most 1 over 15k, median under 8k, at least 8 valid)")


if __name__ == "__main__":
    main()

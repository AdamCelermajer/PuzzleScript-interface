"""Probe hybrid2's two Qwen questions on recorded development boards, before any paid run plays.

    uv run python scripts/hybrid2_probe.py --out output/hybrid2/probe --point RUN_DIR:MOVE[:goal|same] ...

For each point (a free no-Qwen dev run and a move number) the model is fitted on the run's moves up to
there, the question is built exactly as the controller builds it (qwen.goal_prompt with
goals.candidates, or qwen.same_prompt), with the recorded picture of that board, and sent once through
the ``hybrid`` harness (Chutes only, no fallbacks). Thinking tokens, the answer and the parsed result
are printed and saved (``probe.json``; the calls in ``calls/``). A sealed test game is refused.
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
    if config["game_id"] in SPLIT["sealed_test"]:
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
    info = {"game": config["game_id"], "move": upto, "level": level + 1}
    if kind == "goal":
        options = goal_language.candidates(model, state, set())[:len(qwen.LETTERS)]
        info["options"] = [g.text() for g in options]
        text = qwen.goal_prompt(model, board, level + 1, levels, upto, [], [qwen.goal_text(g) for g in options])
    else:
        text = qwen.same_prompt(model, board, level + 1, levels)
        info["tiles"] = sorted({x for row in board for x in row})
    return text, (picture if picture.is_file() else None), info


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--point", action="append", required=True, help="RUN_DIR:MOVE[:goal|same]")
    parser.add_argument("--model", default="openrouter/qwen/qwen3.8-27b")
    parser.add_argument("--effort", default="xhigh")
    parser.add_argument("--provider", default="chutes")
    parser.add_argument("--dry-run", action="store_true", help="print the prompts, call nothing")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    points = []
    for spec in args.point:
        parts = spec.rsplit(":", 2)
        run, upto, kind = Path(parts[0]), int(parts[1]), (parts[2] if len(parts) > 2 else "goal")
        points.append((run, upto, kind) if kind in ("goal", "same") else (Path(spec.rsplit(":", 1)[0]), int(spec.rsplit(":", 1)[1]), "goal"))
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
            if kind == "goal":
                parsed = qwen.parse_pick(result.text or "", len(info["options"]))
                parsed = {"pick": [info["options"][i] for i in parsed[0]], "problem": parsed[1]}
            else:
                parsed = dict(zip(("same", "problem"), qwen.parse_same(result.text or "", set(info["tiles"]))))
            row = {**info, "kind": kind, "thinking_tokens": record.get("thinking_tokens"), "fail": bool(record.get("thinking_fail")),
                   "cost_usd": record.get("cost_usd"), "answer": (result.text or "")[:600], "parsed": parsed}
            results.append(row)
            print(json.dumps(row))
    finally:
        session.close()
        (args.out / "probe.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
        shutil.rmtree(workspace, ignore_errors=True)


if __name__ == "__main__":
    main()

"""Offline tests of the hybrid world model on recorded runs (no model call, no game service).

    uv run python scripts/hybrid_offline.py fit RUN_DIR            # fit on all moves; print what was learned
    uv run python scripts/hybrid_offline.py predict RUN_DIR [--every N] [--json OUT]
        # online prediction: before each move, fit on the moves before it and predict the board after it
    uv run python scripts/hybrid_offline.py split RUN_DIR          # fit on the first half, predict the second half
    uv run python scripts/hybrid_offline.py cross TRAIN_DIR TEST_DIR   # fit on one run, predict another (same tile numbers)
    uv run python scripts/hybrid_offline.py plan RUN_DIR --starts STARTS.json --goal GOAL_JSON [--moves N]
        # fit on the run's first N moves (all by default), then plan from each level's first board to the goal

A run directory holds ``transitions.jsonl``. A prediction is right when every cell the model can show
equals the recorded board (tiles merged as the model's animation classes), wrong when one differs,
and "no prediction" when the model cannot say (an action it does not know, no agent, or a board it
shows no cell of). Moves that end a level, RESET and undo are counted apart (``other``).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frameworks.hybrid.model import Model, Move, Shape, key  # noqa: E402


def load(run: Path) -> list[Move]:
    lines = (run / "transitions.jsonl").read_text(encoding="utf-8").splitlines()
    return [Move.from_record(json.loads(line)) for line in lines if line.strip()]


def judge(model: Model, move: Move, state: tuple | None) -> str:
    """right / wrong / none / other for one move, from the abstract state before it."""
    if move.level_up or move.action == "RESET" or move.action in model.undo_actions:
        return "other"
    if state is None or len(state) != len(move.before) * len(move.before[0]):
        state = model.initial(move.before)
    shape = Shape(len(move.before), len(move.before[0]))
    predicted, how = model.step(state, shape, move.action)
    if predicted is None:
        return "none"
    shown = model.render(predicted, shape)
    if all(x is None for row in shown for x in row):
        return "none"
    return "wrong" if model.mismatch(predicted, shape, move.after) else "right"


def tracked(model: Model, moves: list[Move]) -> list[tuple | None]:
    """The abstract state before each move of ``moves`` as ``model`` tracks it (floors remembered,
    an earlier board on the level brings back its state), without fitting on them."""
    out: list[tuple | None] = []
    state, level, seen = None, -1, {}
    for move in moves:
        if move.level != level:
            level, seen, state = move.level, {}, None
        if state is None or len(state) != len(move.before) * len(move.before[0]):
            state = seen.get(key(move.before)) or model.initial(move.before)
        seen.setdefault(key(move.before), state)
        out.append(state)
        if move.level_up or len(move.before) != len(move.after) or len(move.before[0]) != len(move.after[0]):
            state = None
            continue
        if move.after != move.before:
            state = seen.get(key(move.after)) or model.advance(state, move.after)
        seen.setdefault(key(move.after), state)
    return out


def tally(results: list[str]) -> dict:
    counts = Counter(results)
    scored = counts["right"] + counts["wrong"] + counts["none"]
    return {"moves": len(results), "scored": scored, "right": counts["right"], "wrong": counts["wrong"],
            "no_prediction": counts["none"], "other": counts["other"],
            "right_share": round(counts["right"] / scored, 4) if scored else None}


SPLIT = "near"


def online(moves: list[Move], every: int = 1) -> tuple[dict, list[dict]]:
    """Before move t, the model fitted on moves 0..t-1 predicts move t (refit every ``every`` moves)."""
    results, rows = [], []
    model = Model.fit([])
    started = time.monotonic()
    for t, move in enumerate(moves):
        if t % every == 0:
            model = Model.fit(moves[:t], split=SPLIT)
        # the state before move t as the model tracked it (fitted on the moves before it)
        state = model.current if (model.current is not None and model.current_shape is not None
                                  and t and moves[t - 1].after == move.before and not moves[t - 1].level_up) else None
        if t % every:
            state = None  # between refits the tracked state is older than the board: start from the board
        verdict = judge(model, move, state)
        results.append(verdict)
        rows.append({"i": move.i, "action": move.action, "level": move.level, "verdict": verdict})
    summary = tally(results)
    summary["seconds"] = round(time.monotonic() - started, 1)
    return summary, rows


def by_level(rows: list[dict]) -> dict:
    out: dict[int, list[str]] = {}
    for row in rows:
        out.setdefault(row["level"] + 1, []).append(row["verdict"])
    return {level: tally(verdicts) for level, verdicts in sorted(out.items())}


def show_fit(model: Model) -> None:
    legend = model.legend()
    print(json.dumps(legend, indent=1, default=str))
    kinds = Counter(s.get("kind") for s in model.statuses)
    print("moves explained:", dict(kinds))
    for status in model.unexplained()[:12]:
        print("  unexplained", status)
    print(f"rules ({len(model.rules())}):")
    for rule in model.rules():
        print("  ", rule)
    for conflict in model.conflicts()[:6]:
        print("  CONFLICT", conflict)
    print(f"fit took {model.fit_seconds:.2f} s on {len(model.moves)} moves; tried windows {len(model.tried)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("fit", "predict", "split", "cross", "plan"))
    parser.add_argument("--starts", type=Path, help="plan: JSON with start_boards {level: board}")
    parser.add_argument("--goal", default="", help='plan: e.g. {"type": "all_on", "things": [3], "places": [0]}')
    parser.add_argument("--moves", type=int, default=0, help="plan: fit on this many moves (0 = all)")
    parser.add_argument("--split", choices=("near", "gain"), default="near", help="how the rule tree chooses features")
    parser.add_argument("--strict", action="store_true", help="plan: only steps a rule covers (no guesses)")
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--every", type=int, default=1)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    moves = load(args.runs[0])
    global SPLIT
    SPLIT = args.split
    if args.command == "fit":
        show_fit(Model.fit(moves, split=args.split))
    elif args.command == "predict":
        summary, rows = online(moves, args.every)
        print(json.dumps({"online": summary, "by_level": by_level(rows)}, indent=1))
        if args.json:
            args.json.write_text(json.dumps({"online": summary, "rows": rows}, indent=1), encoding="utf-8")
    elif args.command == "plan":
        from frameworks.hybrid import goals, planner
        model = Model.fit(moves[:args.moves] if args.moves else moves, split=args.split)
        goal = goals.parse(json.loads(args.goal))
        checker = goals.Checker(model)
        starts = json.loads(args.starts.read_text(encoding="utf-8"))["start_boards"]
        out = {}
        for level, board in sorted(starts.items(), key=lambda kv: int(kv[0])):
            shape = Shape(len(board), len(board[0]))
            result = planner.search(model, model.initial(board), shape, sorted(model.directions),
                                    lambda state: checker.holds(goal, state), strict=args.strict)
            out[level] = {"found": result.found, "length": len(result.actions), "explored": result.explored,
                          "seconds": round(result.seconds, 2), "limit": result.limit,
                          "plan": " ".join(a.replace("ACTION", "") for a in result.actions)}
        print(json.dumps({"goal": goal.text(), "fitted_on": len(model.moves), "levels": out}, indent=1))
    elif args.command == "split":
        half = len(moves) // 2
        model = Model.fit(moves[:half], split=args.split)
        states = tracked(model, moves)[half:]
        results = [judge(model, move, state) for move, state in zip(moves[half:], states)]
        print(json.dumps({"split": tally(results)}, indent=1))
    else:
        model = Model.fit(moves, split=args.split)
        test = load(args.runs[1])
        results = [judge(model, move, state) for move, state in zip(test, tracked(model, test))]
        if args.json:
            wrong = [(m.i, m.action, m.level) for m, s in zip(test, tracked(model, test)) if judge(model, m, s) == "wrong"]
            args.json.write_text(json.dumps(wrong), encoding="utf-8")
        print(json.dumps({"cross": tally(results)}, indent=1))


if __name__ == "__main__":
    main()

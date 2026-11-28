"""Hybrid runs: one table row per run, every Qwen call, and how each level was won.

    uv run python scripts/hybrid_report.py output/hybrid/modality1 output/hybrid/modality2 ... [--json OUT]

Cost and completion tokens come from every recorded call in ``calls/`` (scripts/lean_stage1_report.py:
the usage OpenRouter streamed, or its generation record for a call cut early). Thinking per call is the
server's ``reasoning_tokens`` as the harness recorded it in replies.jsonl.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frameworks.lean.stats import percentile  # noqa: E402
from harnesses.model_provider import api_key  # noqa: E402
from scripts.lean_stage1_report import calls  # noqa: E402

LIMIT = 15_000


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.is_file() else []


def report(run: Path, key: str, cache: dict) -> dict:
    result = json.loads((run / "result.json").read_text(encoding="utf-8")) if (run / "result.json").is_file() else {}
    replies = lines(run / "replies.jsonl")
    log = lines(run / "hybrid_log.jsonl")
    recorded = calls(run, key, cache) if key else []
    thinking = [int(r.get("thinking_tokens") or 0) for r in replies if r.get("thinking_on")]
    completion = sum(int(c["completion"] or 0) for c in recorded) or sum(int(r.get("output") or 0) for r in replies)
    cost = sum(float(c["cost"] or 0) for c in recorded) or sum(float(r.get("cost_usd") or 0) for r in replies)
    levels = int(result.get("levels_completed") or 0)
    won = [{"level": e["level"], "move": e["move"], "by": e.get("by"), "goal": e.get("goal")}
           for e in log if e.get("kind") == "level_completed"]
    goals = {g["type"] + str(g["things"]) + str(g["places"]): g for g in (result.get("hybrid") or {}).get("goals", [])}
    per_level = {}
    for r in replies:
        level = int(r.get("level") or 0) + 1
        item = per_level.setdefault(level, {"calls": 0, "completion": 0, "thinking": 0})
        item["calls"] += 1
        item["completion"] += int(r.get("output") or 0)
        item["thinking"] += int(r.get("thinking_tokens") or 0)
    table = [{"call": r.get("reply"), "purpose": r.get("purpose"), "level": int(r.get("level") or 0) + 1,
              "move": r.get("moves_total"), "thinking": r.get("thinking_tokens"), "completion": r.get("output"),
              "fail": bool(r.get("thinking_fail")), "dropped": r.get("dropped"), "answer": (r.get("answer") or "")[:300]}
             for r in replies]
    return {"run": run.name, "game": json.loads((run / "run_config.json").read_text(encoding="utf-8")).get("game_id")
            if (run / "run_config.json").is_file() else None,
            "levels": levels, "win_levels": result.get("win_levels"), "moves": result.get("action_count"),
            "reason": result.get("reason"), "error": result.get("error"), "wall_seconds": result.get("wall_seconds"),
            "calls": len(replies), "recorded_calls": len(recorded),
            "by_purpose": {p: sum(1 for r in replies if r.get("purpose") == p) for p in sorted({r.get("purpose") for r in replies})},
            "thinking": {"median": percentile(thinking, 0.5), "p90": round(percentile(thinking, 0.9)),
                         "max": max(thinking, default=0), "total": sum(thinking)},
            "fails_15k": sum(1 for r in replies if r.get("thinking_fail")),
            "dropped": sum(1 for r in replies if r.get("dropped")),
            "completion_total": completion, "completion_per_solved_level": round(completion / levels) if levels else None,
            "cost_usd": round(cost, 4), "providers": sorted({str(c["provider"]) for c in recorded if c.get("provider")}),
            "moves_by_kind": (result.get("hybrid") or {}).get("moves_by_kind"),
            "moves_per_level": (result.get("hybrid") or {}).get("moves_per_level"),
            "won": won, "per_level_calls": per_level, "goals": list(goals.values()), "call_table": table,
            "unexplained_moves": (result.get("hybrid") or {}).get("unexplained_moves")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path(__file__).resolve().parents[1] / ".env")
    args = parser.parse_args()
    try:
        key = api_key("openrouter", env_file=args.env_file)
    except RuntimeError:
        key = ""
    cache: dict = {}
    rows = [report(run, key, cache) for run in args.runs]
    print("| Run | Game | Levels | Moves | Qwen calls (goal/surprise) | Thinking per call: median / p90 / max | 15k FAILs | "
          "Completion tokens per solved level | Wall | Cost | End |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        purposes = r["by_purpose"]
        print(f"| {r['run']} | {r['game']} | {r['levels']}/{r['win_levels']} | {r['moves']} | {r['calls']} "
              f"({purposes.get('goal', 0)}/{purposes.get('surprise', 0)}) | {r['thinking']['median']:,.0f} / "
              f"{r['thinking']['p90']:,} / {r['thinking']['max']:,} | {r['fails_15k']} | "
              f"{r['completion_per_solved_level'] if r['completion_per_solved_level'] is not None else '-'} | "
              f"{(r['wall_seconds'] or 0) / 60:.0f} min | ${r['cost_usd']:.4f} | {r['reason']} |")
    for r in rows:
        print(f"\n{r['run']}: won {r['won']}; moves per level {r['moves_per_level']}; by kind {r['moves_by_kind']}")
        for call in r["call_table"]:
            print(f"  call {call['call']} {call['purpose']} L{call['level']} move {call['move']}: thinking {call['thinking']}, "
                  f"completion {call['completion']}{' FAIL' if call['fail'] else ''}"
                  f"{' dropped: ' + str(call['dropped']) if call['dropped'] else ''} -> {call['answer'][:160]!r}")
    print(f"\ntotal cost: ${sum(r['cost_usd'] for r in rows):.4f}; providers: {sorted({p for r in rows for p in r['providers']})}")
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

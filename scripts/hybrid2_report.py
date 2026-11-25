"""Hybrid2 comparison: one row per game with every condition side by side, thinking per call type, cost.

    uv run python scripts/hybrid2_report.py ROOT [--json OUT]

ROOT holds ``<game>/<condition>/`` run folders; conditions: ``qwen`` (hybrid2, Qwen on), ``noqwen``
(hybrid2, Qwen off), ``explore`` (hybrid2, exploration only: no goals, no Qwen), ``old`` (the first
hybrid, Qwen off). A level counts as evidence for Qwen only if the Qwen run completed it and the no-Qwen
run did not. Cost and thinking come from the recorded calls (scripts/hybrid_report.py).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frameworks.lean.stats import percentile  # noqa: E402
from harnesses.model_provider import api_key  # noqa: E402
from scripts.hybrid_report import lines, report  # noqa: E402

CONDITIONS = ("qwen", "noqwen", "old", "explore")
LIMIT = 15_000


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    try:
        key = api_key("openrouter")
    except RuntimeError:
        key = ""
    cache: dict = {}
    games = sorted(p for p in args.root.iterdir() if p.is_dir())
    rows, purposes = [], {}
    for game in games:
        row = {"game": game.name}
        for condition in CONDITIONS:
            run = game / condition
            if not (run / "result.json").is_file():
                continue
            data = report(run, key, cache)
            row[condition] = data
            for reply in lines(run / "replies.jsonl"):
                item = purposes.setdefault(reply.get("purpose") or "?", {"thinking": [], "fails": 0, "calls": 0})
                item["calls"] += 1
                item["thinking"].append(int(reply.get("thinking_tokens") or 0))
                item["fails"] += bool(reply.get("thinking_fail"))
        q, n = row.get("qwen", {}), row.get("noqwen", {})
        row["qwen_only_levels"] = max(0, int(q.get("levels") or 0) - int(n.get("levels") or 0)) if q and n else None
        rows.append(row)

    def cell(data: dict | None) -> str:
        if not data:
            return "-"
        return f"{data['levels']}/{data['win_levels']} ({data['moves']})"

    print("| Game | Qwen on | Qwen off | Old hybrid (Qwen off) | Exploration only | Levels only with Qwen | Qwen calls | 15k FAILs | Cost |")
    print("|---|---|---|---|---|---|---|---|---|")
    for row in rows:
        q = row.get("qwen") or {}
        print(f"| {row['game']} | {cell(row.get('qwen'))} | {cell(row.get('noqwen'))} | {cell(row.get('old'))} | "
              f"{cell(row.get('explore'))} | {row['qwen_only_levels'] if row['qwen_only_levels'] is not None else '-'} | "
              f"{q.get('calls', '-')} | {q.get('fails_15k', '-')} | {('$%.3f' % q['cost_usd']) if q else '-'} |")
    total = {c: sum(int((r.get(c) or {}).get("levels") or 0) for r in rows) for c in CONDITIONS}
    print(f"\nlevels in all: {total}; cost: ${sum(float((r.get('qwen') or {}).get('cost_usd') or 0) for r in rows):.4f}")
    print("\n| Call type | Calls | Thinking median | p90 | max | Over 15k (FAIL) |\n|---|---|---|---|---|---|")
    for purpose, item in sorted(purposes.items()):
        t = item["thinking"]
        print(f"| {purpose} | {item['calls']} | {percentile(t, 0.5):,.0f} | {percentile(t, 0.9):,.0f} | {max(t, default=0):,} | "
              f"{item['fails']} |")
    if args.json:
        args.json.write_text(json.dumps({"rows": rows, "purposes": purposes}, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()

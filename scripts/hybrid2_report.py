"""Hybrid2 sweep report: levels per seed for each arm, Qwen's credited levels, thinking per call, cost.

    uv run python scripts/hybrid2_report.py ROOT [--games dev|sealed|sealed2|all] [--json OUT]

ROOT holds ``<arm><seed>/<game>/`` run folders; arms: ``qwen`` (Qwen on), ``noqwen`` (Qwen off), ``explore``
(exploration only), ``random`` (the random-goal fake), ``echo`` (the echo fake). baba_is_you is counted
apart (random play wins it).

- **Signed difference** per seed: Qwen on minus Qwen off over the games, a pair voided when either run
  ended on the wall clock.
- **Credit** (council instruction 14): a level counts for an arm when a plan completed it for a goal the
  arm stated at a call on that level that was absent from code's list or below code's first at that call
  (``goal_stated`` and ``level_completed`` in hybrid_log.jsonl). Qwen's credit is its count minus the random
  fake's on the same seed.
- Thinking per call type and cost come from replies.jsonl.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frameworks.lean.stats import percentile  # noqa: E402

SPLIT = json.loads((Path(__file__).resolve().parents[1] / "frameworks/hybrid2/games.json").read_text(encoding="utf-8"))
APART = {"baba_is_you"}


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.is_file() else []


def credit(run: Path) -> int:
    """Levels a plan completed for a goal stated at a call on that level, absent from code's list or below
    code's first at that call."""
    stated: dict[int, set[str]] = {}
    count = 0
    for e in lines(run / "hybrid_log.jsonl"):
        if e.get("kind") == "goal_stated":
            for g in e.get("stated") or []:
                if g.get("code_rank") is None or g["code_rank"] > 0:
                    stated.setdefault(e["level"], set()).add(g["goal"])
        elif e.get("kind") == "level_completed" and e.get("by") == "plan" and e.get("plan_goal") in stated.get(e["level"], set()):
            count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root", type=Path)
    parser.add_argument("--games", default="dev", choices=("dev", "sealed", "sealed2", "all"))
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    names = {"dev": SPLIT["development"], "sealed": SPLIT["sealed_test"], "sealed2": SPLIT.get("sealed_test_2", []),
             "all": SPLIT["sealed_test"] + SPLIT.get("sealed_test_2", [])}[args.games]
    games = [g.removeprefix("ps_").removesuffix("-v1") for g in names]
    runs: dict[tuple[str, int], dict[str, dict]] = {}
    for folder in sorted(p for p in args.root.iterdir() if p.is_dir()):
        m = re.fullmatch(r"([a-z]+)(\d+)", folder.name)
        if not m:
            continue
        arm, seed = m.group(1), int(m.group(2))
        for game in games:
            f = folder / game / "result.json"
            if f.is_file():
                r = json.loads(f.read_text(encoding="utf-8"))
                r["_dir"] = folder / game
                runs.setdefault((arm, seed), {})[game] = r
    arms = sorted({a for a, _ in runs})
    print("| Arm | Seed | Levels (without baba_is_you) | baba_is_you | Games run | Ended on the wall clock | Errors | Credit |")
    print("|---|---|---|---|---|---|---|---|")
    summary = {}
    for (arm, seed), rs in sorted(runs.items()):
        levels = sum(r["levels_completed"] for g, r in rs.items() if g not in APART)
        walls = sorted(g for g, r in rs.items() if r.get("reason") == "wall_budget_exhausted")
        errors = sorted(g for g, r in rs.items() if r.get("error"))
        cred = sum(credit(r["_dir"]) for r in rs.values())
        summary[f"{arm}{seed}"] = {"levels": levels, "walls": walls, "errors": errors, "credit": cred}
        baba = rs.get("baba_is_you", {}).get("levels_completed", "-")
        print(f"| {arm} | {seed} | {levels} | {baba} | {len(rs)} | {', '.join(walls) or '-'} | {', '.join(errors) or '-'} | {cred} |")
    if "qwen" in arms and "noqwen" in arms:
        print("\n| Seed | Qwen on − off (signed, pairs voided on the wall clock) | Voided | Qwen credit − random credit |")
        print("|---|---|---|---|")
        for seed in sorted({s for a, s in runs if a == "qwen"}):
            on, off = runs.get(("qwen", seed), {}), runs.get(("noqwen", seed), {})
            diff, void = 0, []
            for g in games:
                if g in APART or g not in on or g not in off:
                    continue
                if "wall_budget_exhausted" in (on[g].get("reason"), off[g].get("reason")):
                    void.append(g)
                    continue
                diff += on[g]["levels_completed"] - off[g]["levels_completed"]
            rnd = summary.get(f"random{seed}", {}).get("credit")
            qc = summary.get(f"qwen{seed}", {}).get("credit")
            print(f"| {seed} | {diff:+d} | {', '.join(void) or '-'} | "
                  f"{(qc - rnd) if (qc is not None and rnd is not None) else '-'} |")
    print("\n| Game | " + " | ".join(arms) + " |\n|---|" + "---|" * len(arms))
    for g in games:
        cells = []
        for arm in arms:
            vals = [runs[(a, s)][g] for (a, s) in sorted(runs) if a == arm and g in runs[(a, s)]]
            cells.append(" / ".join(f"{r['levels_completed']}" + ("w" if r.get("reason") == "wall_budget_exhausted" else "")
                                    + ("E" if r.get("error") else "") for r in vals) or "-")
        if any(c.strip("0 /-") for c in cells):
            print(f"| {g} | " + " | ".join(cells) + " |")
    purposes: dict[str, dict] = {}
    cost = 0.0
    for (arm, _), rs in runs.items():
        if arm != "qwen":
            continue
        for r in rs.values():
            for reply in lines(r["_dir"] / "replies.jsonl"):
                item = purposes.setdefault(reply.get("purpose") or "?", {"thinking": [], "fails": 0, "calls": 0})
                item["calls"] += 1
                item["thinking"].append(int(reply.get("thinking_tokens") or 0))
                item["fails"] += bool(reply.get("thinking_fail"))
                cost += float(reply.get("cost_usd") or 0)
    if purposes:
        print("\n| Call type | Calls | Thinking median | p90 | max | Over 15k (FAIL) |\n|---|---|---|---|---|---|")
        for purpose, item in sorted(purposes.items()):
            t = item["thinking"]
            print(f"| {purpose} | {item['calls']} | {percentile(t, 0.5):,.0f} | {percentile(t, 0.9):,.0f} | {max(t, default=0):,} | "
                  f"{item['fails']} |")
        print(f"\ncost (Qwen arm): ${cost:.4f}")
    if args.json:
        args.json.write_text(json.dumps(summary, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

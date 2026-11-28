"""Test a rules.py on the start board of every Modality level: plan with it (the run's tool limits), replay the plan with the true rules.

Usage (from the worktree): uv run python all_levels.py path/to/rules.py [more rules.py ...]
"""
import json, sys
from pathlib import Path
WT = Path("C:/Users/adamc/.t3/worktrees/PuzzleScript-interface/t3-79a482b1-774767975f1ede21")
sys.path.insert(0, str(WT))
from harnesses.planner import rules  # noqa: E402
from harnesses.planner.server import PLAN_SECONDS, PLAN_STATES  # noqa: E402
RUN = WT / "output/oc_planner/20261126-B-planner-deepinfra"
ACTS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]
T = [json.loads(l) for l in open(RUN / "transitions.jsonl", encoding="utf-8")]
starts = [T[0]["before"]["grid"]] + [t["after"]["grid"] for t in T if t["after"]["levels_completed"] > t["before"]["levels_completed"]][:3]
truth = (WT / "harnesses/planner/tests/data/modality_rules.py").read_text(encoding="utf-8")


def solves(plan, board):
    boards = rules.predict(truth, board, plan).get("boards") or []
    if len(boards) != len(plan) or not boards:
        return False
    ok = rules.plan(truth, boards[-1], ACTS, 1, 5)
    return bool(ok.get("found") and ok.get("plan") == [])


def test(code):
    out = []
    for lv, b in enumerate(starts, 1):
        p = rules.plan(code, b, ACTS, PLAN_STATES, PLAN_SECONDS)
        row = {"level": lv, "ok": p.get("ok"), "found": p.get("found"), "length": len(p.get("plan") or []) if p.get("found") else None,
               "explored": p.get("explored"), "error": p.get("error")}
        if p.get("found") and p.get("plan"):
            row["wins_with_true_rules"] = solves(p["plan"], b)
        out.append(row)
    return out


if __name__ == "__main__":
    for path in sys.argv[1:]:
        print(path)
        for row in test(Path(path).read_text(encoding="utf-8")):
            print("  ", row)

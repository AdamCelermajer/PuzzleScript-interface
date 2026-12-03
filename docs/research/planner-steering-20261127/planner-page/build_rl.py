"""Rule learning per turn (Opus graders, scratchpad/rule-learning/grades) -> rl.json for the page."""
import glob, json, os
OUT = os.path.dirname(os.path.abspath(__file__))
G = os.path.join(OUT, "..", "rule-learning", "grades")
RULES = json.load(open("C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/docs/research/rule-learning-20261028/rules.json", encoding="utf-8"))["ps_modality-v1"]
NEED = ["M2", "M4", "M5", "M6", "M7", "M8"]   # what a solver needs beyond moving (M1) and refused pushes (M3)
VAL = {"correct": 1, "partial": 0.5, "wrong": 0}
out = {"rules": [{"id": r["id"], "kind": r["kind"], "rule": r["rule"]} for r in RULES], "need": NEED, "runs": {}}
for name, f in (("nov5", "run1.json"), ("deepinfra", "run3.json"), ("lean", "run5.json")):
    calls = json.load(open(os.path.join(OUT, f), encoding="utf-8"))["calls"]
    ev, covered = [], []
    for p in sorted(glob.glob(os.path.join(G, f"{name}-*.json"))):
        j = json.JSONDecoder().raw_decode(open(p, encoding="utf-8-sig").read().strip())[0]
        covered.append(j.get("turns_read"))
        ev += [{k: g[k] for k in ("turn", "move", "rule", "grade", "quote")} for g in j["grades"] if g.get("rule") in VAL or g.get("grade") in VAL]
    ev.sort(key=lambda e: (e["turn"], e["rule"]))
    state, series, enough, near = {}, [], None, None
    by_turn = {}
    for e in ev:
        by_turn.setdefault(e["turn"], []).append(e)
    for c in calls:
        for e in by_turn.get(c["i"], []):
            state[e["rule"]] = e["grade"]
        score = sum(VAL[state[r["id"]]] for r in RULES if r["id"] in state)
        series.append(round(score, 1))
        if enough is None and all(state.get(r) == "correct" for r in NEED):
            enough = c["i"]
        # the same, with M6 (push depends on floor) only partial: a rule that differs from the game only on grey
        if near is None and all(state.get(r) == "correct" for r in NEED if r != "M6") and state.get("M6") in ("correct", "partial"):
            near = c["i"]
    levels = [c["i"] for a, c in zip(calls, calls[1:]) if c["l"] > a["l"]]
    first = {r["id"]: next((e["turn"] for e in ev if e["rule"] == r["id"] and e["grade"] == "correct"), None) for r in RULES}
    out["runs"][name] = {"turns": len(calls), "moves": [c["m"] for c in calls], "think": [c["r"] for c in calls], "level_up": levels, "series": series,
                         "events": ev, "enough": enough, "near": near, "first_correct": first, "covered": covered}
    print(name, "events", len(ev), "enough", enough, "near", near, "levels", levels, "final", series[-1], "first", first)
json.dump(out, open(os.path.join(OUT, "rl.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

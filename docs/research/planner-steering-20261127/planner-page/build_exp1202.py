"""exp.json: the numbers of every run in the Changes and Comparison tabs, from the run folders (read-only).

Today's runs (2 Dec) are read from their recorded calls, so lean-loop and OpenCode are counted the same way:
a call's level is the levels completed when it started (transitions.jsonl times) plus one; a summary call is one
whose request holds the level-summary or context-full prompt as a user message after the last game observation.
The 5 Nov, 26 Nov and 29 Nov runs come from run1/run3/run5.json (built earlier from their own folders).
Label shares and marked passages come from run{N}.json (run build_runs1202.py and add_highlights.py first).
Usage: python build_exp1202.py"""
import glob, json, os
from datetime import datetime, timezone

OUT = os.path.dirname(os.path.abspath(__file__))
ROOT = "C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/output/planner_loop/"
TODAY = [("morning", "lean-loop", "20261202-qwen-modal-r%d"), ("react", "lean-loop", "20261202-react-vs-opencode-react-r%d"),
         ("opencode", "opencode", "20261202-react-vs-opencode-opencode-r%d")]
SUMMARY = ("Level completed. Your conversation so far is about to be replaced", "Your context is full.")


def text(content):
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def when(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=timezone.utc).timestamp() \
        if "+" not in str(value) and not str(value).endswith("Z") else datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def is_summary(messages):
    for m in reversed(messages):
        if m.get("role") != "user":
            continue
        t = text(m.get("content")).lstrip('"')
        if t.startswith("Attached media"):
            continue
        return t.startswith(SUMMARY)
    return False


def today_run(folder):
    T = [json.loads(l) for l in open(folder + "/transitions.jsonl", encoding="utf-8")]
    ups = [when(t["timestamp"]) for a, t in zip([None] + T, T) if (a is None and t["after"]["levels_completed"] > 0)
           or (a is not None and t["after"]["levels_completed"] > a["after"]["levels_completed"])]
    level_move = [0] + [i + 1 for i, t in enumerate(T) if t["after"]["levels_completed"] > (T[i - 1]["after"]["levels_completed"] if i else 0)]
    calls = []
    for f in sorted(glob.glob(folder + "/calls/[0-9][0-9][0-9][0-9].json")):
        c = json.load(open(f, encoding="utf-8"))
        u = (c.get("response") or {}).get("usage") or {}
        if not isinstance(u, dict):
            u = {}
        start = when(c["started"]) if c.get("started") else 0
        msgs = (c.get("request") or {}).get("messages") or []
        calls.append({"r": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
                      "pi": u.get("prompt_tokens") or 0, "l": 1 + sum(1 for t in ups if t <= start),
                      "s": is_summary(msgs)})
    planner = [json.loads(l) for l in open(folder + "/planner_calls.jsonl", encoding="utf-8")] \
        if os.path.exists(folder + "/planner_calls.jsonl") else []
    levels = T[-1]["after"]["levels_completed"]
    finished = os.path.exists(folder + "/result.json")
    per = []
    for l in range(1, 5):
        sub = [c for c in calls if c["l"] == l]
        moves = (level_move[l] if l < len(level_move) else len(T)) - level_move[l - 1] if l <= len(level_move) else 0
        per.append({"moves": moves, "think": sum(c["r"] for c in sub), "summary": sum(c["r"] for c in sub if c["s"])})
    return {"moves": len(T), "levels": levels, "finished": finished, "calls": len(calls),
            "think": sum(c["r"] for c in calls), "summary_think": sum(c["r"] for c in calls if c["s"]),
            "summary_calls": sum(1 for c in calls if c["s"]), "input": sum(c["pi"] for c in calls),
            "longest": max((c["r"] for c in calls), default=0),
            "plan": sum(1 for p in planner if p.get("command") == "plan"),
            "check": sum(1 for p in planner if p.get("command") == "check"), "per_level": per,
            "series": [c["r"] for c in calls], "series_l": [c["l"] for c in calls]}


def old_run(name, inp=None):
    d = json.load(open(os.path.join(OUT, name), encoding="utf-8"))
    c = d["calls"]
    per = []
    for l in range(1, 5):
        sub = [x for x in c if x["l"] == l]
        nxt = [x for x in c if x["l"] > l]
        per.append({"moves": (nxt[0]["m"] if nxt else d["moves"]) - (sub[0]["m"] if sub else 0),
                    "think": sum(x["r"] for x in sub), "summary": sum(x["r"] for x in sub if x.get("compaction"))})
    return {"moves": d["moves"], "levels": d["levels"], "finished": True, "calls": len(c),
            "think": sum(x["r"] for x in c), "summary_think": sum(x["r"] for x in c if x.get("compaction")),
            "summary_calls": sum(1 for x in c if x.get("compaction")),
            "input": inp if inp is not None else sum(x.get("pi", 0) for x in c), "longest": max(x["r"] for x in c),
            "plan": sum(1 for x in c for t in x["tools"] if t["t"] == "plan"),
            "check": sum(1 for x in c for t in x["tools"] if t["t"] == "check"), "per_level": per,
            "series": [x["r"] for x in c], "series_l": [x["l"] for x in c]}


runs = {"nov5": old_run("run1.json", 50_600_000), "nov26": old_run("run3.json", 0), "nov29": old_run("run5.json", 0)}
for key, agent, pattern in TODAY:
    for k in (1, 2, 3):
        runs[f"{key}{k}"] = today_run(ROOT + pattern % k)
# the labels of the long turns (3,000+ thinking tokens, summaries left out) and the marked passages, from run{N}.json
RUNFILE = {"nov5": 1, "nov26": 3, "nov29": 5, "morning1": 6, "morning2": 7, "morning3": 8, "react1": 9, "react2": 10,
           "react3": 11, "opencode1": 12, "opencode2": 13, "opencode3": 14}
for key, n in RUNFILE.items():
    calls = json.load(open(os.path.join(OUT, f"run{n}.json"), encoding="utf-8"))["calls"]
    big = [c for c in calls if (c.get("r") or 0) >= 3000 and not c.get("compaction")]
    lab = [c for c in big if c.get("lab")]
    tok = sum(c["r"] for c in lab)
    share = {k: round(sum(c["lab"]["share"].get(k, 0) * c["r"] for c in lab) / tok, 3) if tok else 0
             for k in ("hand", "solver", "rules", "other")}
    hl = {}
    for c in calls:
        for h in c.get("hl") or []:
            hl[h["kind"]] = hl.get(h["kind"], 0) + 1
    runs[key].update({"share": share, "big": len(big), "labelled": len(lab), "label_tok": tok, "hl": hl})
json.dump(runs, open(os.path.join(OUT, "exp.json"), "w", encoding="utf-8"), separators=(",", ":"))
for k, r in runs.items():
    print(k, r["levels"], r["moves"], r["calls"], r["think"], r["summary_think"], r["summary_calls"], round(r["input"] / 1e6, 1),
          r["plan"], [(p["moves"], p["think"]) for p in r["per_level"]], "" if r["finished"] else "RUNNING")

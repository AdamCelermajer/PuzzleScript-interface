"""Snapshot of the lean-loop + planner run of 29 Nov that solved all 4 levels (read-only on the run folders):
run5.json and ctx5.json, in the same format as run3.json / ctx3.json. The run is one conversation in three pieces
(budget 50, continued to 100, continued to 800), each its own folder; calls are numbered across all three.
Also writes spikes5/l5-call-NNN.txt for every turn with 3,000+ thinking tokens (the label input)."""
import difflib, glob, json, os, re

OUT = os.path.dirname(os.path.abspath(__file__))
ROOT = "C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/output/planner/"
PIECES = [ROOT + p for p in ("20261129-lean-loop-picture-note-50", "20261129-lean-loop-picture-note-50-to-100",
                             "20261129-lean-loop-picture-note-to-800")]
LAST = PIECES[-1]
CUT = 4000
SUMMARY_STARTS = ("Level completed. Your conversation so far is about to be replaced", "Your context is full.")


def text(content):
    if isinstance(content, list):
        return "\n".join(p.get("text", "") if p.get("type") == "text" else "[image]" for p in content if isinstance(p, dict))
    return "" if content is None else str(content)


def norm(m):
    out = {"r": m.get("role"), "c": text(m.get("content"))}
    if m.get("reasoning_content") or m.get("reasoning"):
        out["th"] = m.get("reasoning_content") or m.get("reasoning")
    if m.get("tool_calls"):
        out["tc"] = [{"n": t.get("function", {}).get("name"), "a": t.get("function", {}).get("arguments", "")}
                     for t in m["tool_calls"]]
    return out


def params(req):
    return {"model": req.get("model"), "max_tokens": req.get("max_tokens"),
            "extra": {k: req[k] for k in ("reasoning", "provider", "temperature", "top_p", "top_k") if k in req},
            "tools": [t.get("function", {}).get("name") for t in req.get("tools") or []],
            "tooldefs": [t.get("function", t) for t in req.get("tools") or []]}


def cut(s, n=CUT):
    s = s or ""
    return s if len(s) <= n else s[:n] + f"\n… [{len(s) - n:,} more characters not shown]"


def udiff(old, new, name):
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{name}", f"b/{name}", lineterm="", n=3))
    return ("\n".join(lines), sum(1 for l in lines if l.startswith("+") and not l.startswith("+++")),
            sum(1 for l in lines if l.startswith("-") and not l.startswith("---")))


# every recorded call of the three pieces, in order
records = []
for piece in PIECES:
    for f in sorted(glob.glob(os.path.join(piece, "calls", "[0-9][0-9][0-9][0-9].json"))):
        records.append(json.load(open(f, encoding="utf-8")))

# tool results by tool-call id, from every later request (the conversation is re-sent each call)
outputs = {}
for rec in records:
    for m in (rec.get("request") or {}).get("messages") or []:
        if m.get("role") == "tool" and m.get("tool_call_id"):
            outputs.setdefault(m["tool_call_id"], text(m.get("content")))
# the last call's results never appear in a later request: take them from the events log
events = [json.loads(l) for l in open(os.path.join(LAST, "agent_events.jsonl"), encoding="utf-8")]
tool_events = [e for e in events if e.get("type") == "tool"]

moves, level, files, timeline, calls = 0, 1, {}, [], []
for n, rec in enumerate(records, 1):
    req, res = rec.get("request") or {}, rec.get("response") or {}
    u = res.get("usage") or {}
    last = (req.get("messages") or [{}])[-1]
    summary = last.get("role") == "user" and text(last.get("content")).startswith(SUMMARY_STARTS)
    start_move, start_level = moves, level
    tools, fl = [], []
    for t in res.get("tool_calls") or []:
        name = t.get("name") or (t.get("function") or {}).get("name")
        raw = t.get("arguments") or (t.get("function") or {}).get("arguments") or "{}"
        try:
            inp = json.loads(raw)
        except ValueError:
            inp = {"raw": raw}
        out = outputs.get(t.get("id"))
        if out is None:
            out = next((e.get("output", "") for e in tool_events if e.get("id") == t.get("id")), "")
        shown = inp.get("action") or inp.get("command") or inp.get("filePath") or ("" if not inp else json.dumps(inp, ensure_ascii=False))
        if name == "do":
            m = re.search(r"actions_used=(\d+)/", out)
            moves = int(m.group(1)) if m else moves + 1
            m = re.search(r"levels=(\d+)/(\d+)", out)
            if m:
                level = int(m.group(1)) + 1
        if name in ("write", "edit") and inp.get("filePath"):
            path = inp["filePath"].split("/")[-1]
            old = files.get(path, "")
            new = inp.get("content", "") if name == "write" else old.replace(inp.get("oldString", ""), inp.get("newString", ""), 1)
            files[path] = new
            diff, plus, minus = udiff(old, new, path)
            e = {"path": path, "kind": name, "diff": diff, "plus": plus, "minus": minus, "call": n, "move": start_move}
            timeline.append(e)
            fl.append(e)
            shown = inp["filePath"]
        tools.append({"t": name, "in": cut(shown), "out": cut(out)})
    c = {"i": n, "m": start_move, "l": start_level, "r": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
         "o": u.get("completion_tokens") or 0, "cost": u.get("cost") or 0, "th": res.get("reasoning") or "",
         "re": (res.get("content") or "").strip(), "tools": tools, "files": fl, "after": False}
    if summary:
        c["compaction"] = True
    calls.append(c)

# labels for the turns over 3,000 thinking tokens (spikes5/labels), weighted by characters, as in build_run3.py
LMAP = {"HAND_PLANNING": "hand", "SOLVER": "solver", "RULES": "rules", "OTHER": "other"}
os.makedirs(os.path.join(OUT, "spikes5", "labels"), exist_ok=True)
big = []
for c in calls:
    if c["r"] < 3000 or c.get("compaction"):
        continue
    big.append(c["i"])
    lines = c["th"].split("\n")
    src = os.path.join(OUT, "spikes5", f"l5-call-{c['i']:03d}.txt")
    if not os.path.exists(src):
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(f"# lean-loop call {c['i']} | move {c['m']} | level {c['l']} | {c['r']} thinking tokens | {len(lines)} lines\n")
            fh.write("\n".join(f"L{k:04d}| {l}" for k, l in enumerate(lines, 1)) + "\n")
    lab = os.path.join(OUT, "spikes5", "labels", f"l5-call-{c['i']:03d}.json")
    if not os.path.exists(lab):
        continue
    j = json.JSONDecoder().raw_decode(open(lab, encoding="utf-8-sig").read().strip())[0]
    share = {"hand": 0, "solver": 0, "rules": 0, "other": 0}
    segs = []
    for sg in sorted(j["segments"], key=lambda s: s["l0"]):
        cat = LMAP.get(sg["label"], "other")
        share[cat] += sum(len(l) + 1 for l in lines[sg["l0"] - 1:sg["l1"]])
        segs.append({"cat": cat, "code": sg["label"], "note": sg.get("note", ""), "l0": sg["l0"], "l1": sg["l1"]})
    tot = sum(share.values()) or 1
    c["lab"] = {"share": {k: round(v / tot, 3) for k, v in share.items()}, "outcome": j.get("summary"), "segs": segs,
                "src": j.get("by") or "labelled"}

T = [json.loads(l) for l in open(os.path.join(LAST, "transitions.jsonl"), encoding="utf-8")]
planner = [json.loads(l) for l in open(os.path.join(LAST, "planner_calls.jsonl"), encoding="utf-8")]
result = json.load(open(os.path.join(LAST, "result.json"), encoding="utf-8"))
run = {"levels": T[-1]["after"]["levels_completed"], "win_levels": T[-1]["after"]["win_levels"], "moves": len(T),
       "snapshot": "", "cost": round(sum(c["cost"] for c in calls), 2), "planner_calls": len(planner),
       "planner_kinds": {k: sum(1 for p in planner if p.get("command") == k) for k in ("check", "plan")},
       "finished": True, "reason": result.get("reason"), "pieces": [len(glob.glob(os.path.join(p, "calls", "[0-9][0-9][0-9][0-9].json"))) for p in PIECES],
       "files": [{k: e[k] for k in ("path", "kind", "plus", "minus", "call", "move")} for e in timeline], "calls": calls}
json.dump(run, open(os.path.join(OUT, "run5.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

# the full requests, stored as increments
prev, ctx, first = [], {}, None
for n, rec in enumerate(records, 1):
    req = rec.get("request") or {}
    msgs = [norm(m) for m in req.get("messages") or []]
    k = 0
    while k < min(len(prev), len(msgs)) and prev[k] == msgs[k]:
        k += 1
    ctx[n] = {"base": k, "add": msgs[k:]}
    first = first or params(req)
    prev = msgs
json.dump({"params": first, "calls": ctx}, open(os.path.join(OUT, "ctx5.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
levels = [c["i"] for a, c in zip(calls, calls[1:]) if c["l"] > a["l"]]
print("calls", len(calls), "pieces", run["pieces"], "moves", len(T), "levels", run["levels"], "level-up turns", levels,
      "cost", run["cost"], "planner", run["planner_kinds"], "summaries", [c["i"] for c in calls if c.get("compaction")],
      "think", sum(c["r"] for c in calls), "big turns", len(big), big,
      "labelled", sum(1 for c in calls if c.get("lab")), "size", os.path.getsize(os.path.join(OUT, "run5.json")), os.path.getsize(os.path.join(OUT, "ctx5.json")))

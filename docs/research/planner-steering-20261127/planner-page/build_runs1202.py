"""Today's 3 planner_loop runs on our vLLM server (2 Dec 2026): run6/7/8.json and ctx6/7/8.json, in the same
format as run5.json / ctx5.json, plus each call's prompt tokens ("pi"). Also writes spikesN/rK-call-NNN.txt for every
turn with 3,000+ thinking tokens (the label input); labels go to spikesN/labels/. Read-only on the run folders.
Also the 6 runs of the react-vs-opencode experiment (run9-14).
Usage: python build_runs1202.py [N ...]"""
import difflib, glob, json, os, re, sys

OUT = os.path.dirname(os.path.abspath(__file__))
ROOT = "C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/output/planner_loop/"
RUNS = [(6, "r1", "20261202-qwen-modal-r1"), (7, "r2", "20261202-qwen-modal-r2"), (8, "r3", "20261202-qwen-modal-r3"),
        # the react-vs-opencode experiment (run9-14): a summary may now take several calls (tools first), so a call is
        # a summary call when its last user message is the summary prompt (as in build_exp1202.py)
        (9, "react-r1", "20261202-react-vs-opencode-react-r1"), (10, "react-r2", "20261202-react-vs-opencode-react-r2"),
        (11, "react-r3", "20261202-react-vs-opencode-react-r3"), (12, "oc-r1", "20261202-react-vs-opencode-opencode-r1"),
        (13, "oc-r2", "20261202-react-vs-opencode-opencode-r2"), (14, "oc-r3", "20261202-react-vs-opencode-opencode-r3")]
CUT = 4000
SUMMARY_STARTS = ("Level completed. Your conversation so far is about to be replaced", "Your context is full.")


def text(content):
    if isinstance(content, list):
        return "\n".join(p.get("text", "") if p.get("type") == "text" else "[image]" for p in content if isinstance(p, dict))
    return "" if content is None else str(content)


def last_user_is_summary(messages):
    for m in reversed(messages):
        if m.get("role") != "user":
            continue
        t = text(m.get("content")).lstrip('"')
        if t.startswith("Attached media") or t.startswith("[image]"):
            continue
        return t.startswith(SUMMARY_STARTS)
    return False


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


def build(N, TAG, folder):
    LAST = ROOT + folder
    SP = f"spikes{N}"
    # every recorded call of the three pieces, in order
    records = []
    for f in sorted(glob.glob(os.path.join(LAST, "calls", "[0-9][0-9][0-9][0-9].json"))):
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
        summary = last_user_is_summary(req.get("messages") or []) if N >= 9 else             last.get("role") == "user" and text(last.get("content")).startswith(SUMMARY_STARTS)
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
             "re": (res.get("content") or "").strip(), "tools": tools, "files": fl, "after": False, "pi": u.get("prompt_tokens") or 0}
        if summary:
            c["compaction"] = True
        calls.append(c)

    # labels for the turns over 3,000 thinking tokens (spikes5/labels), weighted by characters, as in build_run3.py
    LMAP = {"HAND_PLANNING": "hand", "SOLVER": "solver", "RULES": "rules", "OTHER": "other"}
    os.makedirs(os.path.join(OUT, SP, "labels"), exist_ok=True)
    big = []
    for c in calls:
        if c["r"] < 3000 or c.get("compaction"):
            continue
        big.append(c["i"])
        lines = c["th"].split("\n")
        src = os.path.join(OUT, SP, f"{TAG}-call-{c['i']:03d}.txt")
        if not os.path.exists(src):
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(f"# planner_loop {TAG} call {c['i']} | move {c['m']} | level {c['l']} | {c['r']} thinking tokens | {len(lines)} lines\n")
                fh.write("\n".join(f"L{k:04d}| {l}" for k, l in enumerate(lines, 1)) + "\n")
        lab = os.path.join(OUT, SP, "labels", f"{TAG}-call-{c['i']:03d}.json")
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
           "finished": True, "reason": result.get("reason"), 
           "files": [{k: e[k] for k in ("path", "kind", "plus", "minus", "call", "move")} for e in timeline], "calls": calls}
    json.dump(run, open(os.path.join(OUT, f"run{N}.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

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
    json.dump({"params": first, "calls": ctx}, open(os.path.join(OUT, f"ctx{N}.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    levels = [c["i"] for a, c in zip(calls, calls[1:]) if c["l"] > a["l"]]
    print("calls", len(calls), TAG, "moves", len(T), "levels", run["levels"], "level-up turns", levels,
          "cost", run["cost"], "planner", run["planner_kinds"], "summaries", [c["i"] for c in calls if c.get("compaction")],
          "think", sum(c["r"] for c in calls), "big turns", len(big), big,
          "labelled", sum(1 for c in calls if c.get("lab")), "size", os.path.getsize(os.path.join(OUT, f"run{N}.json")), os.path.getsize(os.path.join(OUT, f"ctx{N}.json")))


only = {int(a) for a in sys.argv[1:]}
for N, TAG, folder in RUNS:
    if not only or N in only:
        build(N, TAG, folder)

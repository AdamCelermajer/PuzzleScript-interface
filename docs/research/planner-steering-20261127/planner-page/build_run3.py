"""Snapshot of the OpenCode + planner run on DeepInfra (read-only on the run folder): run3.json and ctx3.json."""
import difflib, glob, json, os, re, sys
from datetime import datetime, timezone

OUT = os.path.dirname(os.path.abspath(__file__))
R = "C:/Users/adamc/.t3/worktrees/PuzzleScript-interface/t3-79a482b1-774767975f1ede21/output/oc_planner/20261126-B-planner-deepinfra"
CUT = 4000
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


# the model calls in order, from OpenCode's own event log
steps = []
for f in sorted(glob.glob(os.path.join(R, "raw", "turn-*.jsonl")), key=lambda p: int(re.findall(r"\d+", os.path.basename(p))[0])):
    for line in open(f, encoding="utf-8"):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        p = j.get("part") or {}
        if j.get("type") == "step_start":
            steps.append({"th": "", "re": "", "tools": []})
        elif not steps:
            continue
        elif j.get("type") == "reasoning":
            steps[-1]["th"] += p.get("text", "")
        elif j.get("type") == "text":
            steps[-1]["re"] += p.get("text", "")
        elif j.get("type") == "tool_use":
            st = p.get("state", {})
            steps[-1]["tools"].append({"tool": p.get("tool"), "input": st.get("input") or {}, "output": str(st.get("output") or "")})
# thinking tokens per call from the recorded requests, in the same order
usage = []
for f in sorted(glob.glob(os.path.join(R, "calls", "[0-9][0-9][0-9][0-9].json"))):
    try:
        u = (json.load(open(f, encoding="utf-8")).get("response") or {}).get("usage") or {}
    except ValueError:
        continue
    usage.append(u)

moves, level, files, timeline, calls = 0, 1, {}, [], []
for n, s in enumerate(steps, 1):
    if n > len(usage):
        break  # the call still running has no answer yet
    u = usage[n - 1]
    tools = []
    start_move, start_level = moves, level
    for t in s["tools"]:
        inp = t["input"]
        name = t["tool"]
        shown = inp.get("action") or inp.get("command") or inp.get("filePath") or json.dumps(inp, ensure_ascii=False)
        if name == "do":
            moves += 1
            m = re.search(r"levels=(\d+)/(\d+)", t["output"])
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
            s.setdefault("files", []).append(e)
            shown = inp["filePath"]
        tools.append({"t": name, "in": cut(shown if name != "write" else inp.get("filePath", "")), "out": cut(t["output"])})
    calls.append({"i": n, "m": start_move, "l": start_level, "r": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
                  "o": u.get("completion_tokens") or 0, "cost": u.get("cost") or 0, "th": s["th"], "re": s["re"].strip(),
                  "tools": tools, "files": s.get("files", []), "after": False})

# GPT-6 Luna's labels for the turns over 3,000 thinking tokens (spikes3/labels), weighted by characters
LMAP = {"HAND_PLANNING": "hand", "SOLVER": "solver", "RULES": "rules", "OTHER": "other"}
for c in calls:
    lab = os.path.join(OUT, "spikes3", "labels", f"di-call-{c['i']:03d}.json")
    if not os.path.exists(lab):
        continue
    j = json.JSONDecoder().raw_decode(open(lab, encoding="utf-8-sig").read().strip())[0]
    lines = c["th"].split("\n")
    share = {"hand": 0, "solver": 0, "rules": 0, "other": 0}
    segs = []
    for sg in sorted(j["segments"], key=lambda s: s["l0"]):
        cat = LMAP.get(sg["label"], "other")
        share[cat] += sum(len(l) + 1 for l in lines[sg["l0"] - 1:sg["l1"]])
        segs.append({"cat": cat, "code": sg["label"], "note": sg.get("note", ""), "l0": sg["l0"], "l1": sg["l1"]})
    tot = sum(share.values()) or 1
    c["lab"] = {"share": {k: round(v / tot, 3) for k, v in share.items()}, "outcome": j.get("summary"), "segs": segs,
                "src": "labelled by GPT-6 Luna"}


def is_compaction(path):
    """OpenCode's summary call: no tools, and its own summariser as the system prompt."""
    try:
        r = json.load(open(path, encoding="utf-8"))["request"]
    except (OSError, ValueError, KeyError):
        return False
    s = r["messages"][0]["content"]
    s = s if isinstance(s, str) else " ".join(p.get("text", "") for p in s if isinstance(p, dict))
    return not r.get("tools") and s.startswith("You are a context summarization agent")

for c in calls:
    if is_compaction(os.path.join(R, "calls", f"{c['i']:04d}.json")):
        c["compaction"] = True

T = [json.loads(l) for l in open(os.path.join(R, "transitions.jsonl"), encoding="utf-8")]
planner = [json.loads(l) for l in open(os.path.join(R, "planner_calls.jsonl"), encoding="utf-8")] if os.path.exists(os.path.join(R, "planner_calls.jsonl")) else []
snap = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
run = {"levels": T[-1]["after"]["levels_completed"] if T else 0, "win_levels": T[-1]["after"]["win_levels"] if T else 4,
       "moves": len(T), "snapshot": snap, "cost": round(sum(c["cost"] for c in calls), 2),
       "planner_calls": len(planner), "finished": os.path.exists(os.path.join(R, "result.json")),
       "files": [{k: e[k] for k in ("path", "kind", "plus", "minus", "call", "move")} for e in timeline], "calls": calls}
json.dump(run, open(os.path.join(OUT, "run3.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

# the full requests, stored as increments
prev, ctx, first = [], {}, None
for n, f in enumerate(sorted(glob.glob(os.path.join(R, "calls", "[0-9][0-9][0-9][0-9].json")))[:len(calls)], 1):
    req = json.load(open(f, encoding="utf-8")).get("request") or {}
    msgs = [norm(m) for m in req.get("messages") or []]
    k = 0
    while k < min(len(prev), len(msgs)) and prev[k] == msgs[k]:
        k += 1
    ctx[n] = {"base": k, "add": msgs[k:]}
    first = first or params(req)
    prev = msgs
json.dump({"params": first, "calls": ctx}, open(os.path.join(OUT, "ctx3.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print("calls", len(calls), "moves", len(T), "levels", run["levels"], "cost", run["cost"], "planner", len(planner),
      "files", [(e["path"], e["call"]) for e in timeline], "size", os.path.getsize(os.path.join(OUT, "run3.json")), os.path.getsize(os.path.join(OUT, "ctx3.json")))

"""Add file diffs and the audit's existing labels to run1.json / run2.json (read-only on all sources)."""
import difflib, json, os, re

OUT = os.path.dirname(os.path.abspath(__file__))
AUDIT = "C:/Users/adamc/Desktop/syncall/uni/adam_project/thinking-audit-20261124"
ROOT = "C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/"
MAP = {"SEARCH": "hand", "SIM": "hand", "CODE": "solver", "RULE": "rules"}


def udiff(old, new, name):
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{name}", f"b/{name}", lineterm="", n=3))
    plus = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
    minus = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
    return "\n".join(lines), plus, minus


# ---------------- run 1: file writes from the raw OpenCode logs
rows = [json.loads(l) for l in open(f"{AUDIT}/data/calls/n05a-mod.jsonl", encoding="utf-8")]
where = {}
for r in rows:
    for t in r.get("tools_called") or []:
        where[(r["file"], t["line"])] = r["idx"]
run1 = json.load(open(os.path.join(OUT, "run1.json"), encoding="utf-8"))
by_idx = {c["i"]: c for c in run1["calls"]}
files, timeline = {}, []
raw_files = sorted({r["file"] for r in rows})
for rel in raw_files:
    for n, line in enumerate(open(ROOT + rel, encoding="utf-8"), 1):
        j = json.loads(line)
        p = j.get("part") or {}
        if j.get("type") != "tool_use" or p.get("tool") not in ("write", "edit"):
            continue
        inp = p["state"]["input"]
        path = inp["filePath"].split("/")[-1]
        old = files.get(path, "")
        if p["tool"] == "write":
            new = inp.get("content", "")
        else:
            new = old.replace(inp.get("oldString", ""), inp.get("newString", ""), 1)
        files[path] = new
        diff, plus, minus = udiff(old, new, path)
        idx = where.get((rel, n))
        entry = {"path": path, "kind": p["tool"], "diff": diff, "plus": plus, "minus": minus, "call": idx,
                 "move": by_idx[idx]["m"] if idx in by_idx else None}
        timeline.append(entry)
        if idx in by_idx:
            by_idx[idx].setdefault("files", []).append(entry)
run1["files"] = [{k: e[k] for k in ("path", "kind", "plus", "minus", "call", "move")} for e in timeline]


def is_compaction(path):
    """OpenCode's summary call: no tools, and its own summariser as the system prompt."""
    try:
        r = json.load(open(path, encoding="utf-8"))["request"]
    except (OSError, ValueError, KeyError):
        return False
    s = r["messages"][0]["content"]
    s = s if isinstance(s, str) else " ".join(p.get("text", "") for p in s if isinstance(p, dict))
    return not r.get("tools") and s.startswith("You are a context summarization agent")

for c in run1["calls"]:
    if is_compaction(ROOT + "output/workbench/20261105T080749-vast-4x5090-800-xhigh-merged/run-0001/calls/" + f"{c['i']:04d}.json"):
        c["compaction"] = True

# ---------------- run 1: the audit's labels (24 Nov), only for the calls it sampled
segs = [json.loads(l) for l in open(f"{AUDIT}/notes/labels/n05a-mod.jsonl", encoding="utf-8")]
outcome = {s["call"]: s.get("outcome") for s in segs if s.get("type") == "call"}
per = {}
for s in segs:
    if s.get("type") != "seg":
        continue
    per.setdefault(s["call"], []).append(s)
for name, ss in per.items():
    idx = int(name.split("-c")[-1])
    if idx not in by_idx:
        continue
    share = {"hand": 0, "solver": 0, "rules": 0, "other": 0}
    for s in ss:
        share[MAP.get(s["label"], "other")] += s["l1"] - s["l0"] + 1
    tot = sum(share.values()) or 1
    # the audit's line numbers are lines of its sample file (the thinking wrapped at 320 characters):
    # find where each sample line starts in the thinking text, so a segment becomes a character range
    starts = {}
    sample = os.path.join(AUDIT, "data", "samples", "n05a-mod", f"{name}.txt")
    th = by_idx[idx]["th"]
    if os.path.exists(sample):
        pos = 0
        for line in open(sample, encoding="utf-8"):
            m = re.match(r"^L(\d+)\| ?(.*)$", line.rstrip("\n"))
            if not m:
                continue
            text = m.group(2).strip()
            j = th.find(text[:80], pos) if text else -1
            starts[int(m.group(1))] = j if j >= 0 else pos
            if j >= 0:
                pos = j + len(text)
    def span(s):
        if s["l0"] not in starts:
            return {}
        later = [v for k, v in starts.items() if k > s["l1"]]
        return {"c0": starts[s["l0"]], "c1": min(later) if later else len(th)}
    by_idx[idx]["lab"] = {"share": {k: round(v / tot, 3) for k, v in share.items()},
                          "outcome": outcome.get(name), "src": "from the 24 Nov audit",
                          "segs": [{"cat": MAP.get(s["label"], "other"), "code": s["label"], "note": s.get("note", ""), **span(s)}
                                   for s in sorted(ss, key=lambda s: s["l0"])]}
json.dump(run1, open(os.path.join(OUT, "run1.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

# ---------------- run 2: rules.py and notes from the <rules>/<notes> blocks
run2 = json.load(open(os.path.join(OUT, "run2.json"), encoding="utf-8"))
prev, tl2 = {"rules.py": "", "notes": ""}, []
for c in run2["calls"]:
    for tag, path in (("rules", "rules.py"), ("notes", "notes")):
        m = re.search(rf"<{tag}>(.*?)</{tag}>", c.get("re") or "", re.S)
        if not m:
            continue
        new = m.group(1).strip("\n")
        diff, plus, minus = udiff(prev[path], new, path)
        prev[path] = new
        e = {"path": path, "kind": "write" if not tl2 or all(t["path"] != path for t in tl2) else "edit",
             "diff": diff, "plus": plus, "minus": minus, "call": c["i"], "move": c.get("moves_total")}
        tl2.append(e)
        c.setdefault("files", []).append(e)
run2["files"] = [{k: e[k] for k in ("path", "kind", "plus", "minus", "call", "move")} for e in tl2]
json.dump(run2, open(os.path.join(OUT, "run2.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

# ---------------- GPT-6 Luna labels for every turn over 3,000 thinking tokens (both runs), weighted by characters
LMAP = {"HAND_PLANNING": "hand", "SOLVER": "solver", "RULES": "rules", "OTHER": "other"}
LAB = os.path.join(OUT, "spikes", "labels")


def luna(text, path):
    j = json.JSONDecoder().raw_decode(open(path, encoding="utf-8-sig").read().strip())[0]
    lines = text.split("\n")
    share = {"hand": 0, "solver": 0, "rules": 0, "other": 0}
    segs = []
    for s in sorted(j["segments"], key=lambda s: s["l0"]):
        cat = LMAP.get(s["label"], "other")
        share[cat] += sum(len(l) + 1 for l in lines[s["l0"] - 1:s["l1"]])
        segs.append({"cat": cat, "code": s["label"], "note": s.get("note", ""), "l0": s["l0"], "l1": s["l1"]})
    tot = sum(share.values()) or 1
    return {"share": {k: round(v / tot, 3) for k, v in share.items()}, "outcome": j.get("summary"), "segs": segs,
            "src": "labelled by GPT-6 Luna"}


n_luna = 0
if os.path.isdir(LAB):
    for c in run1["calls"]:
        p = os.path.join(LAB, f"call-{c['i']:03d}.json")
        if os.path.exists(p):
            c["lab"] = luna(c["th"], p); n_luna += 1
    for c in run1["calls"]:
        if "lab" in c and "src" not in c["lab"]:
            c["lab"]["src"] = "from the 24 Nov audit"
    json.dump(run1, open(os.path.join(OUT, "run1.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(run2, open(os.path.join(OUT, "run2.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print("luna labels", n_luna)
print("run1 files", run1["files"])
print("run1 labelled", sorted(i for i, c in by_idx.items() if "lab" in c))
print("run2 files", [(e["path"], e["call"], e["plus"], e["minus"]) for e in tl2])

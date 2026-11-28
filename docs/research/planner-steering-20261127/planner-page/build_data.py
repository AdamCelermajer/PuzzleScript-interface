"""Build the data files for the run-viewer page (read-only on all sources)."""
import json, os, shutil, sys

OUT = os.path.dirname(os.path.abspath(__file__))
AUDIT = "C:/Users/adamc/Desktop/syncall/uni/adam_project/thinking-audit-20261124/data/calls/n05a-mod.jsonl"
R1 = "C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/output/workbench/20261105T080749-vast-4x5090-800-xhigh-merged/run-0001"
A1 = "C:/Users/adamc/Desktop/syncall/uni/adam_project/lean-harness-runs-20261124/stage1/A1"
P4 = "C:/Users/adamc/Desktop/syncall/uni/adam_project/lean-harness-runs-20261124/probe-plan-20261124/level4"
CUT = 4000


def cut(s, n=CUT):
    s = s or ""
    return s if len(s) <= n else s[:n] + f"\n… [{len(s) - n:,} more characters not shown]"


# ---- run 1: the 5 Nov OpenCode run
rows = [json.loads(l) for l in open(AUDIT, encoding="utf-8")]
rows.sort(key=lambda r: r["idx"])
calls = []
for r in rows:
    tools = []
    for t in r.get("tools_called") or []:
        inp = t.get("input") or ""
        try:
            j = json.loads(inp)
            inp = j.get("action") or j.get("command") or j.get("content") or json.dumps(j, ensure_ascii=False, indent=1)
            if "filePath" in j:
                inp = "file: " + j["filePath"] + "\n" + (j.get("content") or "")
        except Exception:
            pass
        tools.append({"t": t.get("tool"), "in": cut(inp), "out": cut(t.get("output") or "")})
    calls.append({"i": r["idx"], "m": r["move"], "l": r["levels_done"] + 1, "r": r["rtok"], "o": r["otok"],
                  "th": r["text"], "re": (r.get("reply_text") or "").strip(), "tools": tools,
                  "after": bool(r.get("after_game"))})
res1 = json.load(open(os.path.join(R1, "result.json"), encoding="utf-8"))
run1 = {"system": open(os.path.join(R1, "system_prompt.txt"), encoding="utf-8").read(),
        "levels": res1.get("levels_completed"), "win_levels": res1.get("win_levels"),
        "moves": res1.get("action_count"), "calls": calls}
json.dump(run1, open(os.path.join(OUT, "run1.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

# ---- run 2: lean harness, Stage 1 arm A, run A1


def lean_calls(folder, prefix):
    out = []
    names = sorted(n for n in os.listdir(os.path.join(folder, "calls")) if n.endswith(".json"))
    for n in names:
        j = json.load(open(os.path.join(folder, "calls", n), encoding="utf-8"))
        msgs = j["request"]["messages"]
        user = msgs[-1]["content"]
        if isinstance(user, list):
            user = "\n".join(p.get("text", "") for p in user if isinstance(p, dict) and p.get("type") == "text")
        resp = j.get("response") or {}
        usage = resp.get("usage") or {}
        rt = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        img = None
        if j.get("images"):
            src = os.path.join(folder, "calls", j["images"][0])
            img = f"{prefix}-{j['images'][0]}"
            shutil.copy(src, os.path.join(OUT, "img", img))
        out.append({"i": j["call"], "state": user, "th": resp.get("reasoning") or "", "re": resp.get("content") or "",
                    "r": rt, "fin": resp.get("finish_reason"), "img": img})
    return out, msgs[0]["content"]


os.makedirs(os.path.join(OUT, "img"), exist_ok=True)
a1_calls, a1_system = lean_calls(A1, "a1")
replies = [json.loads(l) for l in open(os.path.join(A1, "replies.jsonl"), encoding="utf-8")]
for c, rp in zip(a1_calls, replies):
    c["played"] = rp.get("played")
    c["moves_total"] = rp.get("moves_total")
    if c["r"] is None:
        c["r"] = rp.get("thinking_tokens")
res2 = json.load(open(os.path.join(A1, "result.json"), encoding="utf-8"))
run2 = {"system": a1_system, "result": {k: res2.get(k) for k in ("reason", "levels_completed", "action_count", "agent_turns", "wall_seconds")},
        "fail": res2.get("fail"), "calls": a1_calls,
        "rules": open(os.path.join(A1, "rules.py"), encoding="utf-8").read() if os.path.exists(os.path.join(A1, "rules.py")) else ""}
json.dump(run2, open(os.path.join(OUT, "run2.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

# ---- probe at level 4
p_calls, p_system = lean_calls(P4, "p4")
summary = json.load(open(os.path.join(os.path.dirname(P4), "summary.json"), encoding="utf-8"))
l4 = [s for s in summary if s["level"] == 4]
for c, s in zip(p_calls, l4):
    c["r"] = s["thinking_tokens"]
json.dump({"system": p_system, "calls": p_calls}, open(os.path.join(OUT, "probe4.json"), "w", encoding="utf-8"),
          ensure_ascii=False, separators=(",", ":"))

for f in ("run1.json", "run2.json", "probe4.json"):
    print(f, os.path.getsize(os.path.join(OUT, f)))
print("run1", run1["levels"], run1["win_levels"], run1["moves"], len(calls))
print("run2", run2["result"], [(c["i"], c["r"], c["played"]) for c in a1_calls])
print("probe", [(c["i"], c["r"]) for c in p_calls])
print("imgs", sum(os.path.getsize(os.path.join(OUT, "img", f)) for f in os.listdir(os.path.join(OUT, "img"))))

"""Full model requests for the page, stored incrementally (read-only on all sources).

ctx1.json: the 5 Nov run. Each call's request is the previous call's messages up to `base`, plus `add`.
ctx2.json / ctx4.json: lean run and same-board calls (system prompt once, then each call's messages).
"""
import json, os, sys

OUT = os.path.dirname(os.path.abspath(__file__))
R1 = "C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/output/workbench/20261105T080749-vast-4x5090-800-xhigh-merged/run-0001"
A1 = "C:/Users/adamc/Desktop/syncall/uni/adam_project/lean-harness-runs-20261124/stage1/A1"
P4 = "C:/Users/adamc/Desktop/syncall/uni/adam_project/lean-harness-runs-20261124/probe-plan-20261124/level4"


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
            "extra": {k: req[k] for k in ("chat_template_kwargs", "reasoning", "provider", "temperature", "top_p", "top_k")
                      if k in req},
            "tools": [t.get("function", {}).get("name") for t in req.get("tools") or []],
            "tooldefs": [t.get("function", t) for t in req.get("tools") or []]}


# run 1: incremental
names = sorted(n for n in os.listdir(os.path.join(R1, "calls")) if n.endswith(".json") and n[:4].isdigit())
prev, calls, first_params = [], {}, None
for n in names:
    j = json.load(open(os.path.join(R1, "calls", n), encoding="utf-8"))
    req = j.get("request") or {}
    msgs = [norm(m) for m in req.get("messages") or []]
    k = 0
    while k < min(len(prev), len(msgs)) and prev[k] == msgs[k]:
        k += 1
    calls[int(n[:4])] = {"base": k, "add": msgs[k:]}
    if first_params is None:
        first_params = params(req)
    prev = msgs
json.dump({"params": first_params, "calls": calls}, open(os.path.join(OUT, "ctx1.json"), "w", encoding="utf-8"),
          ensure_ascii=False, separators=(",", ":"))


def simple(folder, name):
    out, system, first = {}, None, None
    for n in sorted(x for x in os.listdir(os.path.join(folder, "calls")) if x.endswith(".json")):
        j = json.load(open(os.path.join(folder, "calls", n), encoding="utf-8"))
        req = j.get("request") or {}
        msgs = [norm(m) for m in req.get("messages") or []]
        if system is None and msgs and msgs[0]["r"] == "system":
            system = msgs[0]["c"]
        out[int(n[:4])] = {"base": 0, "add": msgs}
        first = first or params(req)
    json.dump({"params": first, "calls": out}, open(os.path.join(OUT, name), "w", encoding="utf-8"),
              ensure_ascii=False, separators=(",", ":"))


simple(A1, "ctx2.json")
simple(P4, "ctx4.json")
for f in ("ctx1.json", "ctx2.json", "ctx4.json"):
    print(f, os.path.getsize(os.path.join(OUT, f)))
restarts = [i for i, c in calls.items() if c["base"] == 0]
print("run1 calls", len(calls), "fresh contexts at", restarts[:10], "largest add", max(len(c["add"]) for c in calls.values()))

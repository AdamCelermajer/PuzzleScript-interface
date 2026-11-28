"""At a paused moment of the planner run, ask Qwen to write rules.py, then test what it wrote.

1. The request of call N exactly as sent (images restored) + one message asking for the complete rules.py,
   sent to the same model on DeepInfra (tools listed, tool_choice none). Two samples.
2. Its rules.py is run with our own checker and planner (harnesses/planner/rules_worker.py):
   check against every move recorded before that call, then plan from the board at that moment.
3. Any plan found is replayed with the correct Modality rules (test data, written from the game source)
   to see whether it really solves the level.
"""
import base64, json, re, sys, time, urllib.error, urllib.request
from pathlib import Path

WT = Path("C:/Users/adamc/.t3/worktrees/PuzzleScript-interface/t3-79a482b1-774767975f1ede21")
RUN = WT / "output/oc_planner/20261126-B-planner-deepinfra"
ENV = Path("C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/.env")
OUT = Path(__file__).resolve().parent / "rules-at"
OUT.mkdir(exist_ok=True)
sys.path.insert(0, str(WT))
from harnesses.planner import rules  # noqa: E402

N = int(sys.argv[1])
SAMPLE = int(sys.argv[2]) if len(sys.argv) > 2 else 1   # one sample per process, so samples run in parallel
QUESTION = ("Pause the game for a moment; this message does not cost an action. Write the complete rules.py now, "
            "as described in the system prompt: step(board, action) and won(board), encoding everything you know "
            "about this game. Put the whole file in your answer in one ```python block.")
key = next(l.split("=", 1)[1].strip().strip('"') for l in ENV.read_text(encoding="utf-8").splitlines()
           if l.startswith("OPENROUTER_API_KEY="))


def restore(m):
    if isinstance(m.get("content"), list):
        for part in m["content"]:
            u = (part.get("image_url") or {}).get("url", "") if isinstance(part, dict) else ""
            hit = re.match(r"\[image saved as (.+?)\]", u)
            if hit:
                part["image_url"]["url"] = "data:image/png;base64," + base64.b64encode((RUN / "calls" / hit.group(1)).read_bytes()).decode()
    return m


# the moves recorded before call N, and the board at that moment
T = [json.loads(l) for l in open(RUN / "transitions.jsonl", encoding="utf-8")]
run3 = json.load(open(Path(__file__).resolve().parent.parent / "planner-page" / "run3.json", encoding="utf-8"))
moves_before = next(c["m"] for c in run3["calls"] if c["i"] == N)
history = [{"i": k + 1, "action": t["action"], "before": t["before"]["grid"], "after": t["after"]["grid"],
            "level_up": t["after"]["levels_completed"] > t["before"]["levels_completed"]} for k, t in enumerate(T[:moves_before])]
board = T[moves_before - 1]["after"]["grid"]
truth = (WT / "harnesses/planner/tests/data/modality_rules.py").read_text(encoding="utf-8")
ACTS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4"]
best = rules.plan(truth, board, ACTS, 300000, 60)
print(f"call {N}: {moves_before} moves before it; shortest real solution from this board: "
      f"{len(best['plan']) if best.get('found') else None} moves")

req = json.load(open(RUN / "calls" / f"{N:04d}.json", encoding="utf-8"))["request"]
body = {k: v for k, v in req.items() if k not in ("stream", "stream_options")}
body["messages"] = [restore(m) for m in req["messages"]] + [{"role": "user", "content": QUESTION}]
body.update({"tool_choice": "none", "stream": False, "max_tokens": 40000})
for s in (SAMPLE,):
    t = time.time()
    r = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=json.dumps(body).encode(),
                               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=2400) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as exc:
        print(s, "error", exc.code, exc.read().decode()[:300]); continue
    msg = out["choices"][0]["message"]; usage = out.get("usage") or {}
    answer = msg.get("content") or ""
    blocks = re.findall(r"```python\s*\n(.*?)```", answer, re.S)
    code = max(blocks, key=len) if blocks else ""
    # it may answer by calling its write tool instead of writing the file in the text
    calls = msg.get("tool_calls") or []
    for tc in calls:
        try:
            args = json.loads((tc.get("function") or {}).get("arguments") or "{}")
        except ValueError:
            args = {}
        in_call = args.get("content") or args.get("newString") or ""
        if "def step" in in_call and len(in_call) > len(code):
            code = in_call
    rec = {"call": N, "sample": s, "seconds": round(time.time() - t), "usage": usage, "answer": answer,
           "reasoning": msg.get("reasoning"), "rules_py": code, "tool_calls": calls,
           "finish": out["choices"][0].get("finish_reason")}
    if code:
        chk = rules.check(code, history, seconds=60)
        pl = rules.plan(code, board, ACTS, 300000, 60)
        rec["check"] = {k: chk.get(k) for k in ("ok", "error", "checked", "fit", "mismatch_count", "none_count", "won_defined",
                                                  "won_true_no_win_count", "won_false_at_win")}
        rec["plan"] = {k: pl.get(k) for k in ("ok", "error", "found", "explored", "limit")}
        rec["plan"]["length"] = len(pl.get("plan") or []) if pl.get("found") else None
        if pl.get("found"):
            # replay its plan with the correct rules: does it really end the level?
            sim = rules.predict(truth, board, pl["plan"])
            boards = sim.get("boards") or []
            final = boards[-1] if boards else None
            ok = rules.plan(truth, final, ACTS, 1, 5) if final else {}
            rec["plan"]["replayed_steps"] = len(boards)
            rec["plan"]["solves_with_true_rules"] = bool(final) and len(boards) == len(pl["plan"]) and ok.get("found") and ok.get("plan") == []
        rec["plan"]["plan"] = pl.get("plan")
    (OUT / f"call-{N:04d}-sample-{s}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    print(s, f"{rec['seconds']}s thinking {(usage.get('completion_tokens_details') or {}).get('reasoning_tokens')} cost {usage.get('cost')}",
          "| rules.py lines", len(code.splitlines()), "| check", rec.get("check"), "| plan", {k: v for k, v in (rec.get("plan") or {}).items() if k != "plan"})

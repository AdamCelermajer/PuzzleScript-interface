"""Ask the planner-run Qwen why it never used check / plan / rules.py.

Takes the run's last completed request (calls/0360.json) exactly as sent, appends one user message,
and sends it to the same model on the same provider (OpenRouter pinned to DeepInfra). Tools stay in the
request so the model sees them as before; tool_choice is "none" so it answers in text. Two samples.
"""
import json, os, sys, time, urllib.request, urllib.error
from pathlib import Path

RUN = Path("C:/Users/adamc/.t3/worktrees/PuzzleScript-interface/t3-79a482b1-774767975f1ede21/output/oc_planner/20261126-B-planner-deepinfra")
ENV = Path("C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/.env")
OUT = Path(__file__).resolve().parent
QUESTION = ("Pause the game for a moment; this message does not cost an action. In this session you have two tools, "
            "check and plan, and the system prompt describes writing rules.py for them. So far you have not written "
            "rules.py and have not called check or plan. Explain briefly and honestly why, and what would have made "
            "you use them.")

key = next(l.split("=", 1)[1].strip().strip('"') for l in ENV.read_text(encoding="utf-8").splitlines()
           if l.startswith("OPENROUTER_API_KEY="))
req = json.load(open(RUN / "calls" / "0360.json", encoding="utf-8"))["request"]
body = {k: v for k, v in req.items() if k not in ("stream", "stream_options")}
import base64, re
def restore(m):
    # the recorder saved each image as a file and left a placeholder in the request: put the image back
    if isinstance(m.get("content"), list):
        for part in m["content"]:
            u = (part.get("image_url") or {}).get("url", "") if isinstance(part, dict) else ""
            hit = re.match(r"\[image saved as (.+?)\]", u)
            if hit:
                part["image_url"]["url"] = "data:image/png;base64," + base64.b64encode((RUN / "calls" / hit.group(1)).read_bytes()).decode()
    return m
body["messages"] = [restore(m) for m in req["messages"]] + [{"role": "user", "content": QUESTION}]
body["tool_choice"] = "none"
body["stream"] = False
body["max_tokens"] = 30000
print("messages", len(body["messages"]), "model", body.get("model"), "provider", body.get("provider"))
for n in [int(a) for a in sys.argv[1:]] or (1, 2):
    t = time.time()
    r = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=json.dumps(body).encode(),
                               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=1800) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as exc:
        print(n, "error", exc.code, exc.read().decode()[:800]); sys.exit(1)
    msg = out["choices"][0]["message"]
    usage = out.get("usage") or {}
    rec = {"sample": n, "seconds": round(time.time() - t), "provider": out.get("provider"), "usage": usage,
           "reasoning": msg.get("reasoning"), "answer": msg.get("content")}
    (OUT / f"answer-{n}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    print(n, rec["provider"], rec["seconds"], "s", "reasoning", (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
          "cost", usage.get("cost"))

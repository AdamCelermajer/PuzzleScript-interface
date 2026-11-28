"""Pause the planner run at several moments and ask the same question.

For each chosen call: its request exactly as sent (images restored), plus one user message, sent once to
the same model on the same provider (OpenRouter pinned to DeepInfra). Tools stay in the request;
tool_choice "none" so the model answers in text. Answers go to steps/answer-NNNN.json.
"""
import base64, json, re, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RUN = Path("C:/Users/adamc/.t3/worktrees/PuzzleScript-interface/t3-79a482b1-774767975f1ede21/output/oc_planner/20261126-B-planner-deepinfra")
ENV = Path("C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/.env")
OUT = Path(__file__).resolve().parent / "steps-why"
OUT.mkdir(exist_ok=True)
MOVES = {c["i"]: c["m"] for c in json.load(open(Path(__file__).resolve().parent.parent / "planner-page" / "run3.json", encoding="utf-8"))["calls"]}
QUESTION = ("Pause the game for a moment; this message does not cost an action. It is turn {turn} (move {move}). "
            "You have not written rules.py and have not used check or plan. Why not? Explain briefly.")
CALLS = [int(a) for a in sys.argv[1:]]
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


def ask(n):
    req = json.load(open(RUN / "calls" / f"{n:04d}.json", encoding="utf-8"))["request"]
    body = {k: v for k, v in req.items() if k not in ("stream", "stream_options")}
    body["messages"] = [restore(m) for m in req["messages"]] + [{"role": "user", "content": QUESTION.format(turn=n, move=MOVES.get(n, "?"))}]
    body.update({"tool_choice": "none", "stream": False, "max_tokens": 30000})
    t = time.time()
    r = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=json.dumps(body).encode(),
                               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=1800) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as exc:
        return n, f"error {exc.code} {exc.read().decode()[:300]}"
    msg = out["choices"][0]["message"]
    usage = out.get("usage") or {}
    rec = {"call": n, "messages_sent": len(body["messages"]), "seconds": round(time.time() - t), "provider": out.get("provider"),
           "usage": usage, "reasoning": msg.get("reasoning"), "answer": msg.get("content")}
    (OUT / f"answer-{n:04d}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return n, f"ok {rec['seconds']}s thinking {(usage.get('completion_tokens_details') or {}).get('reasoning_tokens')} cost {usage.get('cost')}"


with ThreadPoolExecutor(4) as pool:
    for n, status in pool.map(ask, CALLS):
        print(n, status, flush=True)

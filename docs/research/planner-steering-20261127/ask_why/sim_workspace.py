"""Steering simulation: the planner run paused at call N, with its workspace and tools, asked to write rules.py.

- The request of call N exactly as sent (images restored), plus one user message asking for rules.py, check and plan.
- The workspace is rebuilt as it was at that moment: a folder holding only frame.png (the board then).
  The run wrote no file before call 560.
- Tools answer as in the run: read/write/edit/glob/grep on that folder; bash in a throwaway Docker container
  (no network) on the same folder; check and plan with our real planner (harnesses/planner/rules.py, same
  limits as the run's tools) on the moves recorded before call N and the board at call N.
- do is blocked ("game paused"): no move is played. skill, task and todowrite are not available.
- Stops when plan finds a plan, when the model stops calling tools, or after MAX_CALLS calls.
- A plan found is replayed with the correct Modality rules to see whether it really ends the level.

Usage (from the worktree): uv run python sim_workspace.py N
"""
import base64, fnmatch, json, re, shutil, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

WT = Path("C:/Users/adamc/.t3/worktrees/PuzzleScript-interface/t3-79a482b1-774767975f1ede21")
RUN = WT / "output/oc_planner/20261126-B-planner-deepinfra"
ENV = Path("C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/.env")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(WT))
from harnesses.planner import rules  # noqa: E402
from harnesses.planner.server import PLAN_SECONDS, PLAN_STATES, CHECK_SECONDS, check_text, plan_text  # noqa: E402

N = int(sys.argv[1])
MAX_CALLS = 15
AGENT_DIR = "/tmp/agent-player-nrbqx5m5"
ACTS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]
QUESTION = ("Pause the game for a moment: no action can be played until you are done. Write rules.py in your folder now, "
            "as described in the system prompt: step(board, action) and won(board), encoding everything you know about "
            "this game. Then call check, fix rules.py if needed, and call plan.")
key = next(l.split("=", 1)[1].strip().strip('"') for l in ENV.read_text(encoding="utf-8").splitlines()
           if l.startswith("OPENROUTER_API_KEY="))

OUT = HERE / "sim" / f"call-{N:04d}"
if OUT.exists():
    raise SystemExit(f"{OUT} exists already")
WS = OUT / "workspace"
WS.mkdir(parents=True)
LOG = OUT / "steps.jsonl"

# the moment: moves before call N, the board then, its picture
T = [json.loads(l) for l in open(RUN / "transitions.jsonl", encoding="utf-8")]
run3 = json.load(open(HERE.parent / "planner-page" / "run3.json", encoding="utf-8"))
moves_before = next(c["m"] for c in run3["calls"] if c["i"] == N)
history = [{"i": k + 1, "action": t["action"], "before": t["before"]["grid"], "after": t["after"]["grid"],
            "level_up": t["after"]["levels_completed"] > t["before"]["levels_completed"]} for k, t in enumerate(T[:moves_before])]
board = T[moves_before - 1]["after"]["grid"]
shutil.copy(RUN / "frames" / f"{moves_before:03d}.png", WS / "frame.png")
truth = (WT / "harnesses/planner/tests/data/modality_rules.py").read_text(encoding="utf-8")


def restore(m):
    if isinstance(m.get("content"), list):
        for part in m["content"]:
            u = (part.get("image_url") or {}).get("url", "") if isinstance(part, dict) else ""
            hit = re.match(r"\[image saved as (.+?)\]", u)
            if hit:
                part["image_url"]["url"] = "data:image/png;base64," + base64.b64encode((RUN / "calls" / hit.group(1)).read_bytes()).decode()
    return m


def local(path):
    path = (path or "").replace("\\", "/")
    if path.startswith(AGENT_DIR):
        path = path[len(AGENT_DIR):].lstrip("/")
    elif path.startswith("/"):
        return None
    p = (WS / path).resolve()
    return p if str(p).startswith(str(WS.resolve())) else None


def run_tool(name, args):
    """Returns (text, image_bytes or None, extra record)."""
    if name == "do":
        return "The game is paused for this question: no action can be played now.", None, {}
    if name in ("skill", "task", "todowrite"):
        return f"{name} is not available right now.", None, {}
    if name in ("check", "plan"):
        path = WS / "rules.py"
        if not path.is_file():
            return "There is no rules.py in your folder yet. Write one with step(board, action) and won(board).", None, {}
        code = path.read_text(encoding="utf-8", errors="replace")
        if name == "check":
            r = rules.check(code, history, seconds=CHECK_SECONDS)
            return check_text(r, history), None, {"result": {k: r.get(k) for k in ("ok", "checked", "fit", "mismatch_count", "none_count", "won_defined")}}
        r = rules.plan(code, board, ACTS, PLAN_STATES, PLAN_SECONDS)
        return plan_text(r), None, {"result": {k: r.get(k) for k in ("ok", "found", "explored", "limit", "exhausted")}, "plan": r.get("plan"), "found": r.get("found")}
    if name == "read":
        p = local(args.get("filePath"))
        if p is None or not p.exists():
            return f"File not found: {args.get('filePath')}", None, {}
        if p.is_dir():
            return "\n".join(sorted(x.name + ("/" if x.is_dir() else "") for x in p.iterdir())), None, {}
        if p.suffix.lower() == ".png":
            return "Image read successfully", p.read_bytes(), {}
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        off = max(int(args.get("offset") or 1), 1) - 1
        lim = int(args.get("limit") or 2000)
        body = "\n".join(f"{i + 1:05d}| {l}" for i, l in enumerate(lines[off:off + lim], off))
        return f"<file>\n{body}\n</file>", None, {}
    if name == "write":
        p = local(args.get("filePath"))
        if p is None:
            return f"Cannot write outside your folder: {args.get('filePath')}", None, {}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(args.get("content") or "", encoding="utf-8")
        return "Wrote file successfully.", None, {}
    if name == "edit":
        p = local(args.get("filePath"))
        if p is None or not p.is_file():
            return f"File not found: {args.get('filePath')}", None, {}
        text, old, new = p.read_text(encoding="utf-8"), args.get("oldString") or "", args.get("newString") or ""
        if old not in text:
            return "oldString not found in content", None, {}
        if not args.get("replaceAll") and text.count(old) > 1:
            return "Found multiple matches for oldString. Provide more surrounding lines or use replaceAll.", None, {}
        p.write_text(text.replace(old, new) if args.get("replaceAll") else text.replace(old, new, 1), encoding="utf-8")
        return "Edit applied successfully.", None, {}
    if name == "glob":
        base = local(args.get("path") or AGENT_DIR) or WS
        hits = [str(x.relative_to(WS)) for x in base.rglob("*") if fnmatch.fnmatch(x.name, args.get("pattern") or "*") or fnmatch.fnmatch(str(x.relative_to(WS)), args.get("pattern") or "*")]
        return "\n".join(f"{AGENT_DIR}/{h}" for h in hits) or "No files found", None, {}
    if name == "grep":
        base = local(args.get("path") or AGENT_DIR) or WS
        out = []
        for x in base.rglob(args.get("include") or "*"):
            if x.is_file() and x.suffix != ".png":
                for i, l in enumerate(x.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if re.search(args.get("pattern") or "", l):
                        out.append(f"{AGENT_DIR}/{x.relative_to(WS)}:{i}: {l}")
        return "\n".join(out[:100]) or "No files found", None, {}
    if name == "bash":
        wd = args.get("workdir") or AGENT_DIR
        secs = min(max(int(args.get("timeout") or 120000) / 1000, 1), 300)
        cmd = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "bash", "-v", f"{WS.resolve().as_posix()}:{AGENT_DIR}",
               "-w", wd, "puzzlescript-agents:local", "-lc", args.get("command") or ""]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=secs + 30, encoding="utf-8", errors="replace")
            return ((p.stdout or "") + (p.stderr or ""))[-30000:] or "(no output)", None, {}
        except subprocess.TimeoutExpired:
            return f"Command timed out after {secs:.0f} s", None, {}
    return f"Unknown tool {name}", None, {}


req = json.load(open(RUN / "calls" / f"{N:04d}.json", encoding="utf-8"))["request"]
body = {k: v for k, v in req.items() if k not in ("stream", "stream_options")}
messages = [restore(m) for m in req["messages"]] + [{"role": "user", "content": QUESTION}]
body.update({"stream": False})
summary = {"call": N, "moves_before": moves_before, "calls": 0, "cost": 0.0, "thinking_tokens": 0, "plan": None, "stopped": None}
print(f"call {N}: {moves_before} moves before it", flush=True)
for step in range(1, MAX_CALLS + 1):
    body["messages"] = messages
    t = time.time()
    r = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=json.dumps(body).encode(),
                               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=2400) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as exc:
        summary["stopped"] = f"error {exc.code} {exc.read().decode()[:300]}"
        break
    msg = out["choices"][0]["message"]
    usage = out.get("usage") or {}
    summary["calls"] += 1
    summary["cost"] += usage.get("cost") or 0
    summary["thinking_tokens"] += (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    calls = msg.get("tool_calls") or []
    asst = {"role": "assistant", "content": msg.get("content") or "", "reasoning": msg.get("reasoning") or ""}
    if calls:
        asst["tool_calls"] = [{"id": c["id"], "type": "function", "function": c["function"]} for c in calls]
    messages.append(asst)
    rec = {"step": step, "seconds": round(time.time() - t), "usage": usage, "reasoning": msg.get("reasoning"),
           "content": msg.get("content"), "finish": out["choices"][0].get("finish_reason"), "tools": []}
    images, found = [], None
    for c in calls:
        try:
            args = json.loads(c["function"].get("arguments") or "{}")
        except ValueError:
            args = {}
        name = c["function"]["name"]
        text, img, extra = run_tool(name, args)
        messages.append({"role": "tool", "tool_call_id": c["id"], "content": text, "name": name})
        if img:
            images.append(img)
        rec["tools"].append({"name": name, "args": args, "output": text, **extra})
        if name == "plan" and extra.get("found") and extra.get("plan"):
            found = extra["plan"]
    if images:
        messages.append({"role": "user", "content": [{"type": "text", "text": "Attached media from tool result:"}] +
                         [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(b).decode()}} for b in images]})
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"step {step}: {rec['seconds']}s thinking {(usage.get('completion_tokens_details') or {}).get('reasoning_tokens')} "
          f"tools {[x['name'] for x in rec['tools']]}", flush=True)
    if found:
        sim = rules.predict(truth, board, found)
        boards = sim.get("boards") or []
        final = boards[-1] if boards else None
        ok = rules.plan(truth, final, ACTS, 1, 5) if final else {}
        summary["plan"] = {"length": len(found), "plan": found, "replayed_steps": len(boards),
                           "solves_with_true_rules": bool(final) and len(boards) == len(found) and ok.get("found") and ok.get("plan") == []}
        summary["stopped"] = "plan found"
        break
    if not calls:
        summary["stopped"] = "the model stopped calling tools"
        break
else:
    summary["stopped"] = f"{MAX_CALLS} calls"
if (WS / "rules.py").is_file():
    code = (WS / "rules.py").read_text(encoding="utf-8")
    summary["rules_py_lines"] = len(code.splitlines())
    summary["true_rules_plan_length"] = len(rules.plan(truth, board, ACTS, PLAN_STATES, PLAN_SECONDS).get("plan") or [])
(OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps({k: v for k, v in summary.items() if k != "plan"} | {"plan": {k: v for k, v in (summary["plan"] or {}).items() if k != "plan"}}), flush=True)

"""(run5: the 29 Nov lean-loop run) Split each run into chunks of whole turns (~230k characters), with the diff of every file it wrote (rules.py holds its beliefs) for per-turn rule grading."""
import json, os
S = os.path.dirname(os.path.abspath(__file__))
P = os.path.join(S, "..", "planner-page")
LIMIT = 230_000
for name, f in (("lean", "run5.json"),):
    calls = json.load(open(os.path.join(P, f), encoding="utf-8"))["calls"]
    chunks, cur, size = [], [], 0
    for c in calls:
        tools = "\n".join(f"  TOOL {t['t']}: {t['in'][:300]}\n    -> {t['out'][:400]}" for t in c["tools"])
        block = (f"===== TURN {c['i']} | move {c['m']} | level {c['l']}{' | COMPACTION (summary call)' if c.get('compaction') else ''} =====\n"
                 f"--- thinking ---\n{c.get('th') or ''}\n--- reply ---\n{c.get('re') or ''}\n--- tool calls ---\n{tools}\n"
                 + "".join(f"--- file {e['kind']} {e['path']} (diff) ---\n{e['diff'][:6000]}\n" for e in c.get("files") or []))
        if cur and size + len(block) > LIMIT:
            chunks.append(cur); cur, size = [], 0
        cur.append((c["i"], block)); size += len(block)
    chunks.append(cur)
    for k, ch in enumerate(chunks):
        path = os.path.join(S, "chunks2", f"{name}-{k}.txt")
        open(path, "w", encoding="utf-8").write("".join(b for _, b in ch))
        print(name, k, f"turns {ch[0][0]}-{ch[-1][0]}", os.path.getsize(path))

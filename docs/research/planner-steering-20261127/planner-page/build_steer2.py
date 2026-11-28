"""Steering subpage (tab 6), one block per steering point. Rebuild when a simulation finishes."""
import difflib, html, json, os
P = os.path.dirname(os.path.abspath(__file__))
A = os.path.join(P, "..", "ask_why")
E = html.escape
DO = 13  # median thinking tokens of a plain do call on level 4 in the real run
# real run windows (thinking tokens, calls) from run3.json
calls = json.load(open(os.path.join(P, "run3.json"), encoding="utf-8"))["calls"]
def real(a, b=560):
    s = [x for x in calls if a <= x["i"] < b]
    return sum(x["r"] for x in s), len(s), (s[-1]["m"] + 1 - s[0]["m"]) if s else 0
LEVEL_END = {2: 92, 3: 209, 4: 560}   # first call of the next level (level 4 solved at call 559)

def fmt(n): return f"{n:,}"
def chips(levels):
    out = []
    for lv, ok, note in levels:
        out.append(f'<span class="st-chip {"ok" if ok else "no"}" title="{E(note)}">L{lv} {"✓" if ok else "✗"}<small>{E(note)}</small></span>')
    return "".join(out)

STEPS = [
  {"id": "52", "title": "Call 52", "where": "start of level 2, move 43", "status": "done",
   "how": "Rebuilt workspace: picture readable, tools working, do blocked. 10 calls, $0.12.",
   "flow": "read picture → write rules.py (25,554 thinking tokens) → check: 2 moves wrong, won() true on 2 boards where the level went on → 4 edits → check: all 33 moves correct → plan: 7 actions",
   "rules_tokens": 31760, "lines": 126, "file": "rules-files/call-0052-sim-final.py", "patch": "rules-files/call-0052-sim-push-patched.py",
   "patch_label": "Our test patch (white/dark wall also when pushing)",
   "levels": [(1, False, "plan does not win"), (2, False, "7-move plan does not win; 33 with one rule fixed"), (3, False, "plan does not win"), (4, False, "won() true at the start")],
   "errors": [
     ("Win rule \"no blue tile visible\" fires when the robot stands on the blue target and hides it.",
      "check caught it at once (\"won() is True on 2 boards where the level went on\"), and Qwen fixed it itself in 4 edits. In the real run it noted the robot covering the blue at call 22."),
     ("Push rule: \"pushing ignores the white/dark wall\". The truth is the opposite: the crate's floor must match the player's. None of its 43 moves had tried such a push, so check could not see it; the 3rd move of its plan would have been refused. With that wall added (our 2-line test patch), plan finds the 33-move solution and it wins.",
      "The real run had this rule right from call 138."),
     ("Levels 3 and 4 not yet seen (new layouts, and on level 4 new tiles).",
      "Level 3 starts at call 92, level 4 at call 209."),
   ],
   "save": {"real": (52, 92), "steer_level": 31760 + 33 * 13,
            "text": "Level 2: the real run finished it with {rl} thinking tokens; the steered session spent {sl} (rules.py, fixes, 33 do moves), so it costs more here. The point at call 52 is the loop: check found its first mistake and it fixed it."}},
  {"id": "150", "title": "Call 150", "where": "middle of level 3, move 139", "status": "done",
   "how": "Rebuilt workspace: picture readable, tools working, do blocked. 3 calls, $0.06.",
   "flow": "write rules.py (15,987 thinking tokens) → check: all 127 moves correct → plan: 57 actions (the shortest), wins",
   "rules_tokens": 16125, "lines": 131, "file": "sim/call-0150/workspace/rules.py",
   "levels": [(1, True, "6 moves"), (2, True, "33 moves"), (3, True, "57 from here, the shortest"), (4, False, "won() true at the start")],
   "errors": [
     ("Level 4 tiles it had never seen: 9 (blue target on dark) and 10 (frame on checkered). It used 9 as \"frame on blue\" in won(), so won() is true at the level-4 start, and it cannot walk onto a 9.",
      "First seen at move 198. The real run read 9 from the picture at call 210 and saw 10 at call 211."),
     ("Push rule \"push if my own step is legal\": wrong only around grey and dark floor. Did not matter for levels 1–3.",
      "The real run planned forbidden pushes at calls 224, 246, 278, 306 and 345 and never stated the rule fully."),
   ],
   "save": {"real": (150, 209), "steer_level": 16125 + 57 * 13,
            "text": "Level 3: the real run was already following a hand plan and finished with only {rl} thinking tokens, so steering costs more ({sl}). The gain is on level 4, once rules.py covers the new tiles: see call 209."}},
  {"id": "209", "title": "Call 209", "where": "start of level 4, move 198", "status": "done",
   "how": "Rebuilt workspace: picture readable, tools working, do blocked. 7 calls, $0.16.",
   "flow": "read picture (6,243 thinking tokens) → write rules.py (25,270) → check: 14 moves wrong → rewrite (8,484) → check: 6 wrong, all the undo key → plan: 158 actions (the shortest), wins",
   "rules_tokens": 41186, "lines": 157, "file": "rules-files/call-0209-sim-final.py",
   "levels": [(1, True, "6 moves"), (2, True, "33 moves"), (3, True, "66 moves"), (4, True, "158 moves, the shortest")],
   "errors": [
     ("Only the undo key (ACTION7) is predicted wrong. Everything a solver needs is right, on all 4 levels, with no help from us.",
      "In the real run all six rules a solver needs were right by call 166 (rule-learning tab)."),
   ],
   "save": {"real": (209, 560), "steer_level": 41186 + 158 * 13,
            "text": "Level 4: the real run spent {rl} thinking tokens, 348 moves and 351 calls, $2.17. Steered: {sl} (the 7-call rules.py session plus 158 do moves at 13 tokens), 158 moves."}},
  {"id": "209t", "title": "Call 209, text only", "where": "same moment, no tools", "status": "done",
   "how": "The request as sent plus one message; its answer contained the file (2 other tries came back empty). We ran check and plan on it ourselves.",
   "flow": "write rules.py in the answer (16,836 thinking tokens) → our check: all 185 moves correct → our plan: no plan",
   "rules_tokens": 16836, "lines": 126, "file": "rules-files/call-0209-retry.py", "patch": "rules-files/call-0209-retry-target-remembered.py",
   "patch_label": "Our test patch (target remembered)",
   "levels": [(1, True, "6 moves"), (2, True, "33 moves"), (3, True, "66 moves"), (4, False, "no plan; 158 with one bug fixed")],
   "errors": [
     ("When the robot stands on the target the board shows only the robot; its rules.py remembers the target in a hidden variable, which breaks when the planner explores branches (the route crosses the target 3 times). With the target written in (our test patch), plan finds the 158-move solution.",
      "Never a problem for hand play: it noted the robot covering the blue at call 22."),
   ],
   "save": {"real": (209, 560), "steer_level": 16836 + 158 * 13,
            "text": "If the bug were fixed: {sl} against {rl}. Without tools it got no plan feedback, unlike the workspace version above."}},
]

def block(s):
    head = f'<div class="st-step-head"><h3>{E(s["title"])}</h3><span>{E(s["where"])}</span></div>'
    if s["status"] != "done":
        return f'<article class="st-step pending">{head}<p class="st-how">{E(s["how"])}</p><p class="st-pend">Running. {E(s.get("note", ""))}</p></article>'
    errs = "".join(f'<li><p>{E(e)}</p><p class="st-real"><b>Real run:</b> {E(r)}</p></li>' for e, r in s["errors"])
    sv = s["save"]; rl, rc, rm = real(*sv["real"]); sl = sv["steer_level"]
    w = max(4, round(sl / max(rl, sl) * 100)); wr = round(rl / max(rl, sl) * 100)
    save = (f'<div class="st-save"><div class="st-bar"><span>Real</span><i style="--w:{wr}%;--k:var(--hot)"></i><b>{fmt(rl)}</b></div>'
            f'<div class="st-bar"><span>Steered</span><i style="--w:{w}%;--k:var(--accent)"></i><b>{fmt(sl)}</b></div>'
            f'<p>{E(sv["text"].format(rl=fmt(rl), sl=fmt(sl)))}</p></div>')
    code = open(os.path.join(A, s["file"]), encoding="utf-8").read()
    more = f'<details class="more"><summary>Its rules.py ({s["lines"]} lines)</summary><div class="more-body"><pre class="txt">{E(code)}</pre></div></details>'
    if s.get("patch"):
        fixed = open(os.path.join(A, s["patch"]), encoding="utf-8").read()
        d = "\n".join(difflib.unified_diff(code.splitlines(), fixed.splitlines(), "rules.py (Qwen)", "rules.py (target remembered)", lineterm="", n=2))
        spans = "".join(f'<span class="{"f" if l.startswith(("+++","---")) else "a" if l.startswith("+") else "d" if l.startswith("-") else "h" if l.startswith("@@") else ""}">{E(l) or " "}</span>' for l in d.split("\n"))
        more = f'<details class="more"><summary>{E(s.get("patch_label", "Our test patch"))}</summary><div class="more-body"><pre class="diff">{spans}</pre></div></details>' + more
    return (f'<article class="st-step">{head}<p class="st-how">{E(s["how"])}</p><p class="st-flow">{E(s["flow"])}</p>'
            f'<h4>Plans from its rules.py, replayed with the true rules</h4><div class="st-chips">{chips(s["levels"])}</div>'
            f'<h4>Errors in its rules.py</h4><ul class="st-errs">{errs}</ul>'
            f'<h4>Thinking tokens</h4>{save}{more}</article>')

sec = ('  <!-- 6 -->\n  <section class="view" id="v-steer">\n    <div class="head">\n      <h2>Steering: asking for rules.py at a paused moment</h2>\n'
       '      <p class="rl-note">The DeepInfra run paused at a call; one message asks for rules.py, check and plan. No move is played and the run is not continued. '
       'Each rules.py is then tested from the start of every level with our planner (the run\'s limits), and every plan is replayed with the true Modality rules. '
       'Thinking for a plain <code>do</code> move is counted at 13 tokens, the real run\'s median on level 4.</p>\n    </div>\n'
       + "".join(block(s) for s in STEPS) + '\n  </section>\n')
css = """.st-step{background:var(--surface);border:1px solid var(--rule);border-radius:12px;padding:16px 20px;margin:0 0 16px;display:grid;gap:8px}
.st-step.pending{background:var(--wash)}
.st-step-head{display:flex;gap:12px;align-items:baseline;flex-wrap:wrap}.st-step-head h3{font-size:17px;margin:0}.st-step-head span{color:var(--muted);font-size:14px}
.st-step h4{margin:8px 0 0;font-size:13px;font-weight:600;color:var(--muted)}
.st-how,.st-pend{margin:0;font-size:13.5px;color:var(--muted)}.st-flow{margin:0;font-family:var(--mono);font-size:12.5px}
.st-chips{display:flex;flex-wrap:wrap;gap:8px}.st-chip{display:grid;gap:1px;border-radius:8px;padding:6px 10px;font-weight:600;font-size:14px;min-width:96px}
.st-chip small{font-weight:400;font-size:12px}.st-chip.ok{background:#e3f3e8;color:#137552}.st-chip.no{background:var(--hot-wash);color:#a53a14}
.st-errs{margin:0;padding-left:18px;display:grid;gap:8px;font-size:14px}.st-errs p{margin:0}.st-real{color:var(--muted);font-size:13.5px}
.st-save{display:grid;gap:6px;max-width:640px}.st-save p{margin:2px 0 0;font-size:13.5px;color:var(--muted)}
.st-bar{display:grid;grid-template-columns:64px minmax(0,1fr) 70px;gap:10px;align-items:center;font-size:13.5px}
.st-bar span{color:var(--muted)}.st-bar i{display:block;height:12px;width:var(--w);background:var(--k);border-radius:3px}.st-bar b{font-variant-numeric:tabular-nums;font-weight:600;text-align:right}
"""
p = os.path.join(P, "planner-vs-hand-search.html")
h = open(p, encoding="utf-8").read()
a = h.index("  <!-- 6 -->"); b = h.index("  </section>", a) + len("  </section>\n")
h = h[:a] + sec + h[b:]
# replace the old steering CSS block
s0 = h.index(".st-step{"); s1 = h.index(".st-bar span{color:var(--muted)}", s0); s1 = h.index("\n", s1) + 1
h = h[:s0] + css + h[s1:]
h = h.replace('<span class="num cool">3 points</span><span class="what">rules.py asked at calls 52, 150, 209: what it solves, its errors</span>', '<span class="num cool">4 of 4 levels</span><span class="what">rules.py asked at calls 52, 150, 209; at 209 it solves every level</span>', 1)
h = h.replace('<span class="num cool">3 of 4 levels</span><span class="what">one rules.py at level 4 start: plans win levels 1–3, level 4 after one bug</span>',
              '<span class="num cool">3 points</span><span class="what">rules.py asked at calls 52, 150, 209: what it solves, its errors</span>', 1)
open(p, "w", encoding="utf-8").write(h); print("ok")

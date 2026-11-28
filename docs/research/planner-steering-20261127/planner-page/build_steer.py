"""Steering subpage (tab 6): the call-209 rules.py probe, inserted into the page."""
import difflib, html, os
P = os.path.dirname(os.path.abspath(__file__))
A = os.path.join(P, "..", "ask_why", "rules-files")
code = open(os.path.join(A, "call-0209-retry.py"), encoding="utf-8").read()
fixed = open(os.path.join(A, "call-0209-retry-target-remembered.py"), encoding="utf-8").read()
diff = "\n".join(l for l in difflib.unified_diff(code.splitlines(), fixed.splitlines(), "rules.py (Qwen)", "rules.py (target remembered)", lineterm="", n=2))
def diffhtml(t):
    out = []
    for l in t.split("\n"):
        c = "f" if l.startswith(("+++", "---")) else "a" if l.startswith("+") else "d" if l.startswith("-") else "h" if l.startswith("@@") else ""
        out.append(f'<span class="{c}">{html.escape(l) or " "}</span>')
    return "".join(out)
CHECK = """rules.py predicts all 185 moves it has a rule for correctly. That does not prove it right.
No rule (step returned None) for 8 moves: 5 6 7 8 25 26 39 40"""
PLAN = """No plan: your rules reach 9,880 boards from here and none satisfies won(). The search has no depth limit (it stops only at 100,000 boards or 10 s). This is about your rules, not the level.
In the search step returned None for ACTION7 (9,880 times); the planner cannot pass a None."""
sec = f'''  <!-- 6 -->
  <section class="view" id="v-steer">
    <div class="head">
      <h2>Steering: asking for rules.py at the start of level 4</h2>
      <p class="rl-note">The DeepInfra run paused at call 209, right after level 3 (move 198). Same request as sent, plus one message: "write the complete rules.py now". No move is played and the run is not continued. Its rules.py is run offline with our <code>check</code> and <code>plan</code> (the run's own limits), and every plan is replayed with the true Modality rules.</p>
    </div>
    <div class="st-compare">
      <div class="st-col"><h3>Real run, call 209 to level 4 solved</h3>
        <div class="st-bar"><span>Thinking</span><i style="--w:100%;--k:var(--hot)"></i><b>68,933</b></div>
        <div class="st-bar"><span>Moves</span><i style="--w:100%;--k:var(--hot)"></i><b>348</b></div>
        <p>351 model calls, $2.17, one compaction (28,179 thinking tokens of hand search)</p></div>
      <div class="st-col"><h3>Steered: rules.py, then plan</h3>
        <div class="st-bar"><span>Thinking</span><i style="--w:27.4%;--k:var(--accent)"></i><b>about 18,900</b></div>
        <div class="st-bar"><span>Moves</span><i style="--w:45.4%;--k:var(--accent)"></i><b>158</b></div>
        <p>16,836 thinking tokens to write rules.py ($0.06), one plan call, then 158 <code>do</code> moves at the run's median 13 thinking tokens each</p></div>
    </div>
    <h3 class="st-h">Its rules.py on every level</h3>
    <div class="tbl"><table>
      <thead><tr><th>Level</th><th>Plan from its rules.py</th><th>Wins with the true rules</th><th>Shortest real solution</th></tr></thead>
      <tbody>
        <tr><td>1</td><td>6 moves</td><td>yes</td><td>6</td></tr>
        <tr><td>2</td><td>33 moves</td><td>yes</td><td>33</td></tr>
        <tr><td>3</td><td>66 moves</td><td>yes</td><td>66</td></tr>
        <tr><td>4</td><td>no plan</td><td>–</td><td>158</td></tr>
        <tr><td>4, one bug fixed</td><td>158 moves</td><td>yes</td><td>158</td></tr>
      </tbody>
    </table></div>
    <h3 class="st-h">What check and plan would have told it on level 4</h3>
    <div class="st-tools"><div><h4>check</h4><pre class="txt">{html.escape(CHECK)}</pre></div><div><h4>plan</h4><pre class="txt">{html.escape(PLAN)}</pre></div></div>
    <h3 class="st-h">The one bug</h3>
    <p class="st-p">When the robot stands on the blue target, the board numbers show only the robot, so the target disappears from the board. Its rules.py remembers the target in a hidden variable, which works move by move but not when the planner explores many branches. The level-4 route crosses the target 3 times, so the planner loses it. With the target's position written in (our 4-line test patch, for this level only, not Qwen's), the planner finds the 158-move solution in under a second.</p>
    <details class="more"><summary>The patch</summary><div class="more-body"><pre class="diff">{diffhtml(diff)}</pre></div></details>
    <details class="more"><summary>Qwen's full rules.py ({len(code.splitlines())} lines)</summary><div class="more-body"><pre class="txt">{html.escape(code)}</pre></div></details>
    <p class="st-p st-faint">Two other text-only tries at call 209 came back empty: Qwen wanted to look at the board picture first, and those requests allowed no tools. Rebuilt-workspace versions (picture readable, tools working, <code>do</code> blocked) are running from calls 52, 150 and 209.</p>
  </section>
'''
css = """.st-compare{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:0 0 20px}
.st-col{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:14px 16px;display:grid;gap:8px;align-content:start}
.st-col h3{font-size:15px;margin:0}.st-col p{margin:0;font-size:13.5px;color:var(--muted)}
.st-bar{display:grid;grid-template-columns:64px minmax(0,1fr) auto;gap:10px;align-items:center;font-size:13.5px}
.st-bar span{color:var(--muted)}.st-bar i{display:block;height:12px;width:var(--w);background:var(--k);border-radius:3px}.st-bar b{font-variant-numeric:tabular-nums;font-weight:600}
.st-h{font-size:16px;margin:22px 0 8px}.st-p{max-width:78ch;font-size:14.5px}.st-faint{color:var(--muted);font-size:13.5px;margin-top:18px}
.st-tools{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.st-tools h4{margin:0 0 4px;font-size:13px;color:var(--muted);font-family:var(--mono)}
.st-tools pre{white-space:pre-wrap;margin:0}
@media (max-width:760px){.st-compare,.st-tools{grid-template-columns:1fr}}
"""
p = os.path.join(P, "planner-vs-hand-search.html")
h = open(p, encoding="utf-8").read()
assert 'id="v-steer"' not in h
anchor = '  <!-- 5 -->'
assert h.count(anchor) == 1
i = h.index("  </section>", h.index(anchor)) + len("  </section>\n")
h = h[:i] + sec + h[i:]
h = h.replace("#v-rules figure.graph{margin-bottom:16px}\n", "#v-rules figure.graph{margin-bottom:16px}\n" + css, 1)
card = '    <a href="#steer"><span class="step">6. Steering</span><span class="num cool">3 of 4 levels</span><span class="what">one rules.py at level 4 start: plans win levels 1–3, level 4 after one bug</span></a>\n  </nav>'
h = h.replace("  </nav>", card, 1)
h = h.replace('"issues","rules"];', '"issues","rules","steer"];', 1)
h = h.replace("grid-template-columns:repeat(5,minmax(0,1fr))}", "grid-template-columns:repeat(3,minmax(0,1fr))}", 1)
open(p, "w", encoding="utf-8").write(h)
print("ok", h.count('id="v-steer"'), h.count('"steer"]'), h.count("repeat(3,minmax(0,1fr))}"))

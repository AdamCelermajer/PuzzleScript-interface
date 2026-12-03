"""steps.json: for each step of the Results timeline, what changed as text: prompt diffs taken from the first
recorded request of each step's run (ctx{N}.json), the level-summary prompts from the first summary call, tool
lists and descriptions, and a short technical sketch. Usage: python build_steps.py"""
import difflib, json, os, re

OUT = os.path.dirname(os.path.abspath(__file__))
RUN = {1: 1, 2: 3, 3: 5, 4: 6, 5: 9, 6: 12}  # step -> ctx file of its (first) run


def ctx(n):
    return json.load(open(os.path.join(OUT, f"ctx{n}.json"), encoding="utf-8"))


def full(d, i):
    prev = []
    for k in sorted(map(int, d["calls"])):
        if k > i:
            break
        c = d["calls"][str(k)]
        prev = prev[:c["base"]] + c["add"]
    return prev


def system(n):
    return full(ctx(n), 1)[0]["c"]


def game_prompt(n):
    """Our prompt: the whole system prompt on lean-loop; on OpenCode the part after "Instructions from: ..."."""
    s = system(n)
    m = re.search(r"Instructions from: \S+\n", s)
    if not m:
        return s.strip()
    return s[m.end():s.find("Skills provide", m.end())].strip()


def summary_prompt(n):
    d = ctx(n)
    for k in sorted(map(int, d["calls"])):
        msgs = full(d, k)
        for m in reversed(msgs):
            if m["r"] == "user" and m["c"].lstrip('"').startswith("Level completed"):
                return m["c"].lstrip('"').rstrip('"').strip()
    return ""


def tools(n):
    return ctx(n)["params"].get("tools") or []


def tooldef(n, name):
    t = next((t for t in ctx(n)["params"].get("tooldefs") or [] if t.get("name") == name), {})
    return t.get("description", "")


def diff(old, new):
    out = []
    """Line diff; a line replaced by one line becomes a word diff ["~", pieces]; unchanged runs longer than
    3 lines keep one line on each side and fold the rest into ["…", count]."""
    O, N = old.split("\n"), new.split("\n")
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, O, N, autojunk=False).get_opcodes():
        if op == "equal":
            run = [[" ", l] for l in O[a1:a2]]
            out += run if len(run) <= 3 else run[:1] + [["…", len(run) - 2]] + run[-1:]
        elif op == "replace" and a2 - a1 == b2 - b1:
            out += [["~", words(x, y)] for x, y in zip(O[a1:a2], N[b1:b2])]
        else:
            out += [["-", l] for l in O[a1:a2]] + [["+", l] for l in N[b1:b2]]
    return out


def words(a, b):
    """One changed line as word pieces: [" ", text] kept, ["-", text] removed, ["+", text] added."""
    A, B = re.split(r"(\s+)", a), re.split(r"(\s+)", b)
    out = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, A, B, autojunk=False).get_opcodes():
        if op == "equal":
            out.append([" ", "".join(A[a1:a2])])
        else:
            if a2 > a1:
                out.append(["-", "".join(A[a1:a2])])
            if b2 > b1:
                out.append(["+", "".join(B[b1:b2])])
    return out


def tool_diff(a, b):
    return "Tools: " + ", ".join(t if t in a else "+" + t for t in b) + \
        ("" if not set(a) - set(b) else "   removed: " + ", ".join(t for t in a if t not in b))


persona = len(system(1)) - len(game_prompt(1))
check_example = ""
for c in json.load(open(os.path.join(OUT, "run5.json"), encoding="utf-8"))["calls"]:
    for t in c["tools"]:
        o = t.get("out") or ""
        if "automatic check" in o and "Error" not in o and " wrong" in o and c["i"] > 20:
            check_example = t["out"][:1400]
            break
    if check_example:
        break

steps = [
    [{"title": "Our prompt (after OpenCode's own system prompt)", "kind": "text", "text": game_prompt(1)},
     {"title": "What else the model gets", "kind": "text",
      "text": f"OpenCode's system prompt comes first: its coding-assistant persona, about {persona:,} characters.\n"
              + "Tools: " + ", ".join(tools(1))}],
    [{"title": "Prompt diff (our part)", "kind": "diff", "lines": diff(game_prompt(1), game_prompt(3))},
     {"title": "New tools", "kind": "text", "text": tool_diff(tools(1), tools(3)) + "\n\ncheck: " + tooldef(3, "check")
      + "\n\nplan: " + tooldef(3, "plan")}],
    [{"title": "Prompt diff", "kind": "diff", "lines": diff(game_prompt(3), system(5))},
     {"title": "What else changed for the model", "kind": "text",
      "text": f"OpenCode's persona (about {persona:,} characters) is gone: the system prompt is only ours.\n"
              + tool_diff(tools(3), tools(5))},
     {"title": "The post hook (sketch)", "kind": "code", "text":
      "after every tool call:\n"
      "    if rules.py changed (its sha differs from the last look):\n"
      "        result = run `python game.py check`   # rules.py against every move so far\n"
      "        tool_output += \"\\n\\n[rules.py changed — automatic check]\\n\" + result\n"
      "after every do that completes a level:\n"
      "    ask for the level summary, then replace the conversation with it"},
     {"title": "What Qwen sees under a write of rules.py (29 Nov run)", "kind": "text", "text": check_example},
     {"title": "Level summary prompt", "kind": "text", "text": summary_prompt(5)}],
    [{"title": "Level summary prompt diff", "kind": "diff", "lines": diff(summary_prompt(5), summary_prompt(6))},
     {"title": "Server", "kind": "text", "text": "model: " + str(ctx(5)["params"].get("model")) + "  →  "
      + str(ctx(6)["params"].get("model")) + "\n(the same Qwen 3.8-27B, now FP8 on our own vLLM, Modal H100)\nThe system prompt did not change."}],
    [{"title": "Prompt diff", "kind": "diff", "lines": diff(system(6), system(9))},
     {"title": "Level summary prompt diff", "kind": "diff", "lines": diff(summary_prompt(6), summary_prompt(9))},
     {"title": "Summary with tools (sketch)", "kind": "code", "text":
      "before: one call with tool_choice=\"none\"; a tool call inside it was dropped by vLLM -> empty summary\n"
      "now:    up to 12 calls with the tools offered\n"
      "        each tool call runs (read, write, edit, bash, plan); do answers\n"
      "        \"Not during the summary: write the summary first; the game goes on after it.\"\n"
      "        the first reply without a tool call is the summary"}],
    [{"title": "Our prompt against step 5" + (": the same text" if system(9).strip() == game_prompt(12) else ""), "kind": "diff",
      "lines": diff(system(9), game_prompt(12))},
     {"title": "What else changed for the model", "kind": "text",
      "text": f"OpenCode's persona is back before our prompt (about {len(system(12)) - len(game_prompt(12)):,} characters).\n"
              + tool_diff(tools(9), tools(12))},
     {"title": "The post hook as an OpenCode plugin (sketch of after_tool.js)", "kind": "code", "text":
      "export const AfterTool = async () => ({\n"
      "  \"tool.execute.after\": async (input, output) => {\n"
      "    write requests/<id>.json  {tool, args, output}      // hand the call to our harness\n"
      "    wait for requests/<id>.answer (up to 300 s)          // the harness runs the same check hook\n"
      "    if (answer) output.output += \"\\n\\n\" + answer        // Qwen sees it under the tool call\n"
      "  },\n"
      "})"},
     {"title": "Level summary on OpenCode (sketch)", "kind": "code", "text":
      "do completes a level -> the turn stops at the next finished step\n"
      "same session, one more turn: the summary prompt, tools on, do refused\n"
      "its last text = the summary\n"
      "new OpenCode session: \"Summary of the session so far: ...\" + the next level's board + \"Continue.\""}],
]
json.dump(steps, open(os.path.join(OUT, "steps.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
for i, s in enumerate(steps, 1):
    print(i, [(b["title"], len(b.get("lines") or b.get("text") or "")) for b in s])
print("check example:", check_example[:300])
print("summary 5:", summary_prompt(5)[:200])
print("summary 9:", summary_prompt(9)[:400])

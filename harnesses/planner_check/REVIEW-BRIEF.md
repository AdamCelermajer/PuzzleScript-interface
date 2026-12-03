# Review brief: planner_check experiment (check hook vs check tool)

Repo: C:\Users\adamc\Desktop\syncall\uni\adam_project\PuzzleScript-interface (uncommitted work; read `git status` and `git diff`).
Work READ-ONLY: do not edit, launch, or start anything (no `--launch`, no Docker runs that call a real model, no Modal).
Report findings only.

## What was agreed (the spec to check against)

Two arms, each run on **OpenCode** (agent `opencode`), **2 runs per arm, 4 runs in total**:

| arm | how rules.py is checked | tools the model gets (besides OpenCode's own) |
|---|---|---|
| hook | automatically after every tool call that changed rules.py; the check result is appended under that tool call (OpenCode plugin `tool.execute.after`) | `do_tool`, `planner_tool` |
| tool | only when the model calls `check_tool`; no automatic check | `do_tool`, `planner_tool`, `check_tool` |

The same for both arms (the only difference must be the check):
- model `vast/q3.8-27b-fp8` (Qwen 3.8-27B FP8 on our vLLM server on Modal), effort `xhigh`;
- game `ps_modality-v1`, 800 moves, backend `http://host.docker.internal:8000`;
- picture at render scale 28 (the current default);
- **no summary at a new level**: context handled only by OpenCode's own compaction;
- tools renamed: `do` -> `do_tool`, `plan` -> `planner_tool`, `check` -> `check_tool` (the game server's answers must use the new names too);
- `planner_tool` is the A* search in `harnesses/planner_loop/rules_worker.py` (h from an optional `h(board)` in rules.py, else 0).

The system prompt (our part; OpenCode puts its own persona before it and its skills list after it):

Hook arm:
```
You are playing an unknown puzzle game. Complete as many levels as you can within your action budget.

Each observation gives the game status, the available actions and the grid (one number per tile type). The current picture is frame.png in your working folder. Actions are opaque: learn what they do by trying them. Every action costs one from your budget.

Your folder persists for the whole run: keep notes and scripts there as you find useful. Learn about the game only by playing it: do not search this machine or the network for its files.

Play with do_tool.

You also have planner_tool, which uses a rule file, rules.py, that you write in your folder:
    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet
    def won(board): True if the board completes the level
Each time rules.py changes, it is checked against every move so far; the result is shown under the tool call that changed it. planner_tool uses rules.py to find the actions from the current board to a board where won() is True; play them with do_tool.
Never search for moves in your thinking: don't trace paths, try move sequences or check a route step by step. Every sequence of moves you play comes from planner_tool. When you don't know what a move does, write your guess into step() in rules.py and call planner_tool. When planner_tool finds nothing, or its actions don't work, fix rules.py and call planner_tool again instead of working the moves out yourself. Play planner_tool's actions with do_tool exactly as given, without checking them in your head. The only moves you choose yourself are single moves to test a rule.
```

Tool arm: identical, except these two lines:
```
You also have two tools that use a rule file, rules.py, which you write in your folder:
...
check_tool tests rules.py on every move so far. planner_tool uses rules.py to find the actions from the current board to a board where won() is True; play them with do_tool.
```

## Where to look
- `harnesses/planner_check/` (new): `prompt.py`, `run.py`, `harness.py`, `experiment.py`, `README.md`, `tests/`.
- Reused: `harnesses/planner_loop/server.py` (game server, check/plan), `harnesses/planner_loop/prompt.py` (`check_hook`), `harnesses/planner_loop/rules_worker.py` (A*), `harnesses/agentic/agentic.py` and `harnesses/agentic/prompt.py` (the baseline it swaps names into), `agents/opencode.py` (OpenCode session, plugin, compaction limits, sampling), `agents/launch.py`, `harnesses/registry.py`.
- For comparison, the earlier OpenCode runs of 2 Dec: `output/planner_loop/20261202-react-vs-opencode-opencode-r1/` (run_config.json, system_prompt.txt, calls/0001.json) and the 26 Nov run `output/oc_planner/20261126-B-planner-deepinfra/`.
- You may run: `uv run python -m harnesses.planner_check.experiment` (prints commands only), `uv run python -m agents.launch ... --dry-run`, `uv run pytest -q harnesses/planner_check harnesses/planner_loop`.

## What to report
For each item of the spec: correct, wrong, or not verifiable, with the file and line. Also anything that would make
the two arms differ in more than the check, make a run fail or hang, waste paid GPU time, or record wrong data
(e.g. tool names in logs that analysis scripts expect, the summary or compaction behaviour, OpenCode's context limit
and sampling for this model, the after-tool plugin being installed only in the hook arm, timeouts). Keep it short:
a list of findings, most serious first.

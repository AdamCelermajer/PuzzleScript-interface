# planner

The agent-driven baseline (`harnesses/agentic`, `--driver agent`) plus the player's own rule file, as on
26 Nov 2026 on OpenCode, with today's prompt and tool names.

- **rules.py**, written by the player: `step(board, action)` (the next board, or None) and `won(board)`.
- **Tools:** `do_tool` (one game action), `check_tool` (rules.py against every move so far) and `planner_tool`
  (a breadth-first search with rules.py from the current board to a board `won()` accepts; at most 100,000 boards
  or 10 s, no depth limit). The search is the 26 Nov one: the same plans and boards searched (tested against
  git `01e61e1`).
- **Prompt:** the baseline's first paragraphs, then:

```
Play with do_tool.

You also have two tools that use a rule file, rules.py, which you write in your folder:
    def step(board, action): the board after the action (a new list of rows), or None if you don't know yet
    def won(board): True if the board completes the level
check_tool tests rules.py on every move so far. planner_tool uses rules.py to find the actions from the current board to a board where won() is True; play them with do_tool.
Never search for moves in your thinking: don't trace paths, try move sequences or check a route step by step. Every sequence of moves you play comes from planner_tool. When you don't know what a move does, write your guess into step() in rules.py and call planner_tool. When planner_tool finds nothing, or its actions don't work, fix rules.py and call planner_tool again instead of working the moves out yourself. Play planner_tool's actions with do_tool exactly as given, without checking them in your head. The only moves you choose yourself are single moves to test a rule.
```

- No hook after tool calls and no summary at a new level: a full context is left to the agent (OpenCode's own
  compaction).
- A run can be stopped, steered and resumed (`agents.control`, see `agents/README.md`): a resumed run goes on with
  the same board, move count, files and conversation; `check_tool` still tests every move, the parent's too.

Changes from 26 Nov: the tool names (do, check, plan -> do_tool, check_tool, planner_tool), the planner_tool
description ("Returns the actions to play with do_tool, in order, ..."), the last paragraph (was "Do not search for
moves in your head: use plan. If it finds no plan, fix rules.py and try again."), the picture at render scale 28
(the game service's default since 1 Dec), and the rules.py sandbox hardened since.

Files: `prompt.py` (prompt and tools), `server.py` (do, check, plan; the game script), `rules.py` and
`rules_worker.py` (rules.py in its own process: check and the search), `run.py` (entry), `harness.py`.
Archived for later: the post-hook check, level summaries and the A* planner (`archive/planner-loop-20261203/`),
and the 3 Dec check experiment harness (`archive/planner-check-20261203/`).

```
uv run python -m agents.launch --harness planner --agent opencode --model vast/q3.8-27b-fp8 --effort xhigh \
    --game-id ps_modality-v1 --backend-url http://host.docker.internal:8000
```

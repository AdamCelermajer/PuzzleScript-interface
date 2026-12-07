# planner

The agent-driven baseline (`harnesses/agentic`, `--driver agent`) plus the player's own rule file, as on
26 Nov 2026 on OpenCode, with today's prompt and tool names.

- **rules.py**, written by the player: `step(board, action)` (the next board, or None) and `won(board)`.
- **Tools:** `do_tool` (one game action), `check_tool` (rules.py against every move so far) and `planner_tool`
  (a breadth-first search with rules.py from the current board to a board `won()` accepts; at most 100,000 boards
  or 10 s, no depth limit). The search is the 26 Nov one: the same plans and boards searched (tested against
  git `01e61e1`).
- **Prompt:** the baseline's first paragraphs, then the prompt approved on 3 Dec (in the code since 7 Dec):

```
Your main job is to learn the game's rules: make rules.py predict every move. planner_tool turns correct rules into solutions, so you don't need to solve levels yourself.

Tools:
- do_tool: plays one action. Costs one action.
- check_tool: runs rules.py on every move so far and shows which moves it predicts wrong. Free.
- planner_tool: uses rules.py to find the actions from the current board to a board where won() is True. Free.

rules.py is your model of the game, in your folder. A board is the grid, as a list of rows of numbers.
    def step(board, action): the board after the action, or None if you don't know yet
    def won(board): True if the board completes the level (your guess of the goal)

How to play:
1. If you don't know what an action does, play it once with do_tool and write what happened into step().
2. After every change to rules.py, call check_tool and fix what it reports.
3. To reach the goal, call planner_tool and play its actions with do_tool, in order.
4. If planner_tool finds nothing, or a move does not do what rules.py predicted, fix rules.py (step or won) and go back to 2.

Don't work out routes in your thinking: finding routes is planner_tool's job.
```

- No hook after tool calls and no summary at a new level: a full context is left to the agent (OpenCode's own
  compaction).
- A run can be stopped, steered and resumed (`agents.control`, see `agents/README.md`): a resumed run goes on with
  the same board, move count, files and conversation; `check_tool` still tests every move, the parent's too.

Changes from 26 Nov: the tool names (do, check, plan -> do_tool, check_tool, planner_tool), the planner_tool
description ("Returns the actions to play with do_tool, in order, ..."), the prompt after the baseline's paragraphs
(on 26 Nov: the rule-file paragraph and "Do not search for moves in your head: use plan. If it finds no plan, fix
rules.py and try again."; from 3 to 7 Dec a stricter version of that line), the picture at render scale 28
(the game service's default since 1 Dec), and the rules.py sandbox hardened since.

Files: `prompt.py` (prompt and tools), `server.py` (do, check, plan; the game script), `rules.py` and
`rules_worker.py` (rules.py in its own process: check and the search), `run.py` (entry), `harness.py`.
Archived for later: the post-hook check, level summaries and the A* planner (`archive/planner-loop-20261203/`),
and the 3 Dec check experiment harness (`archive/planner-check-20261203/`).

```
uv run python -m agents.launch --harness planner --agent opencode --model vast/q3.8-27b-fp8 --effort xhigh \
    --game-id ps_modality-v1 --backend-url http://host.docker.internal:8000
```

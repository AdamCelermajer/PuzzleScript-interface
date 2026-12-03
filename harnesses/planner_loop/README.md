# planner_loop

The agent-driven baseline (`harnesses/agentic/`) on our lean-loop agent, plus a rule file the model writes and a
planner that searches with it. This is the setup of the 29 Nov 2026 run that solved Modality 4/4: the system
prompt and tools are those of that run, word for word. One change since: the instruction for the summary at a new
level asks for facts and guesses only (no plan or list of open questions for the next level), because the 29 Nov
level-4 start spent 37k thinking tokens working through such a list in its head.

```
uv run python -m agents.launch --harness planner_loop --agent lean-loop --model openrouter/qwen/qwen3.8-27b \
    --effort xhigh --provider deepinfra --game-id ps_modality-v1 --backend-url http://host.docker.internal:8000
```

## What the model has

- **`rules.py`**, written by the model: `step(board, action)` (the next board, or None for "no rule yet") and
  `won(board)` (its guess of the goal).
- **`do ACTION`**: one move, answered as in the baseline, with the picture's size before the grid.
- **`plan`**: a breadth-first search with `rules.py` from the current board to a board `won()` accepts; it returns
  the moves (played with `do`) or why there are none.
- **The check**, not a tool: whenever `rules.py` changes, it runs on every move so far, and the result (moves it
  predicts wrong, moves it has no rule for, whether `won()` fits the level ends) is added under that tool call.
- **A summary at each new level**: the conversation is replaced by the model's own summary and the next board; the
  folder stays.

## Files

| file | |
|---|---|
| `prompt.py` | what the model is told (two paragraphs, the `plan` tool), the picture line, the two after-tool hooks: the check, and the summary at a new level |
| `server.py` | the game: `do`, `check`, `plan`, the record of moves, continuing a finished run |
| `rules.py` | runs the model's `rules.py` in a process of its own with a time limit: the check and the plan |
| `rules_worker.py` | that process: the check, the search, and a best-effort sandbox (only some modules, no files, processes or network) |
| `run.py` | the entry: the baseline loop with this server and prompt swapped in; lean-loop only |
| `harness.py` | the declaration (`registry.py`) |

Records: `planner_calls.jsonl` (every check and plan with its text), plus the baseline's `transitions.jsonl`,
`agent_events.jsonl`, `calls/` and `agent_files/`.

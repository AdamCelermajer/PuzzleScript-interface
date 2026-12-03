# planner_lean

The agent-driven baseline (`harnesses/agentic/`) for our lean-loop agent, built so the model learns the game and code
does the searching: it writes what it believes actions do as code, says where it wants to go, and a search finds the
moves.

```
uv run python -m agents.launch --harness planner_lean --agent lean-loop --model <model> --effort <effort> \
    --game-id <game> --backend-url http://host.docker.internal:8000 --max-steps 200
```

## What the model has

Its folder holds ordinary Python files that import each other as usual; it can run them itself with bash.

| file | |
|---|---|
| `rules.py` | written by the model: `step(board, action)`, the board after the action |
| `plan.py` | starts as `target(board)` (the boards to reach, `return False`) and `plan(board)` = `search(board, step, target)` |
| `search.py` | the search `plan.py` uses: breadth-first, prints why when it finds nothing. The model may read or change it |
| `history/level-N.txt` | written by the game: each level's start board, every move with the cells it changed, and the board before the move that completed the level |

| tool | |
|---|---|
| `do ACTION` | one move; its result ends with whether `rules.py` predicted it (right, wrong with the cells, or no rule) |
| `plan` | runs `plan(board)` and follows its actions through `step()`: the plan and where it ends, or why there is none |
| `play` | plays the last plan, once; stops at the first move `rules.py` predicted wrong, or when the level ends |
| (check) | not a tool: whenever `rules.py` changes, every move so far is checked (this level in detail, earlier levels in one line) and the result is added under that tool call |

At a level end the history is replaced by the model's own summary (each rule marked verified, with its moves, or a
guess; what ended the level; which files are out of date); the folder stays. A turn without a tool call is answered
with a nudge, and four in a row end the run as idle.

## Files

| file | |
|---|---|
| `prompt.py` | what the model is told, the starting `plan.py` and `search.py`, the summary prompts, the two after-tool hooks (check, summary) |
| `server.py` | the game: `do` with its prediction line, `check`, `plan`, `play`, `history/` |
| `runner.py` | runs the model's files in its folder, in a process of its own with a time limit: predict, check, plan |
| `run.py` | the entry: the baseline loop with the server, prompt, turn prompt and idle limit swapped in; lean-loop only |
| `harness.py` | the declaration (`registry.py`) |

Records: `planner_calls.jsonl` (every check, plan and play with its text), plus the baseline's `transitions.jsonl`,
`agent_events.jsonl`, `calls/` and `agent_files/` (every version of the model's files).

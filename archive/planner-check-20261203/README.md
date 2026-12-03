# planner_check

The 26 Nov planner prompt with the tools renamed (`do_tool`, `planner_tool`, `check_tool`) and a stricter last
paragraph, in two versions that differ only in how rules.py is checked; and the 26 Nov setup plus a summary at
each new level (`--setup`):

| `--setup` | rules.py is checked | Tools |
|---|---|---|
| `hook` | automatically after every tool call that changed it; the result is added under that call | do_tool, planner_tool |
| `tool` | when Qwen calls check_tool | do_tool, planner_tool, check_tool |
| `nov26-summary` | when Qwen calls check (the 26 Nov prompt and tools, word for word) | do, plan, check |

hook and tool: no summary at a new level, a full context is left to the agent (OpenCode's own compaction).
nov26-summary: planner_loop's summary at each new level (`LEVEL_SUMMARY`; do refused while it is written, then a
new session from the summary).
Reuses planner_loop's game server, rules engine (planner_tool is its A* `plan`) and check hook; the server's
answers are given the new tool names (`prompt.renamed`).

- `prompt.py`: the two system prompts and the tools.
- `run.py`: the entry (`python -m harnesses.planner_check.run --setup hook|tool|nov26-summary ...`).
- `experiment.py`: the three setups on OpenCode, 2 runs each; prints the launch commands, `--launch` starts them.

```
uv run python -m agents.launch --harness planner_check --setup hook --agent opencode --model vast/q3.8-27b-fp8 \
    --effort xhigh --game-id ps_modality-v1 --backend-url http://host.docker.internal:8000
```

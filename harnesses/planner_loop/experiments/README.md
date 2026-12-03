# planner_loop experiments

One file per experiment: its arms (existing launch settings, no new harness options), what differs between them
and what is kept equal, and the launch commands. `python -m harnesses.planner_loop.experiments.<name>` prints
the commands; `--launch` starts them.

| Experiment | Question | Arms |
|---|---|---|
| `react_vs_opencode.py` | Does our loop or OpenCode make Qwen think less, with the same prompt, tools and model? | lean-loop, opencode |

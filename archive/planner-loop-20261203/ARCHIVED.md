# Archived 3 Dec 2026

This was `harnesses/planner_loop/`, the planner harness from 29 Nov to 3 Dec 2026. Nothing imports it any more;
its imports still say `harnesses.planner_loop` (where it lived). Its last state is in commit `b589c9c`.

What it had, kept here for later:
- rules.py checked automatically after every change: `check_hook` in `prompt.py` (the post hook; on OpenCode
  through the after-tool plugin in `agents/opencode.py`);
- a summary at each new level (`summary_hook`, `LEVEL_SUMMARY` facts-only, the summary may use tools);
- the no-planning prompt line of 2 Dec;
- `plan` as A* with an optional `h(board)` in rules.py (`rules_worker.py` `search_boards`), 3 Dec;
- `--continue-from` (replay a finished run's moves, restore the folder and the lean-loop conversation);
- `experiments/react_vs_opencode.py`.

Runs: `output/planner_loop/` (the 29 Nov reproduction, the 2 Dec morning runs, `20261202-react-vs-opencode-*`).
The current planner harness is `harnesses/planner/` (the 26 Nov planner with renamed tools).

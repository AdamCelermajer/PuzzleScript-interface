# Archived 3 Dec 2026

This was `harnesses/planner_check/`, the harness of the 3 Dec experiment on OpenCode (`experiment.py`, 2 runs per
setup): `hook` (renamed tools, rules.py checked after every change), `tool` (renamed tools and check_tool) and
`nov26-summary` (the 26 Nov prompt and tools word for word plus a summary at each new level). It imported
`harnesses.planner_loop` (archived alongside as `planner-loop-20261203/`). Its last state is in commit `b589c9c`.
`REVIEW-BRIEF.md` is the brief the two reviews (Fable, Gemini Neon) checked it against.

Runs: `output/planner_check/20261203-planner-check-{hook,tool,nov26-summary}-r{1,2}` (hook-r2 stopped by hand at
3/4 levels; tool-r2 ran out of its 800 moves at 2/4).

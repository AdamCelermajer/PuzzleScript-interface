# Archive

Code and documents that nothing in the repository uses any more, kept as they were for reference.
Nothing here is imported or tested; paths inside may point to where the files used to live.

| Folder | What it was | Archived |
|---|---|---|
| `website/` | the first workbench pages (plain JS), replaced by `website/app/` | 2 Nov 2026 |
| `avo-legacy/` | AVO's first runner (`frameworks/avo/legacy/`), replaced by `frameworks/avo/` | 2 Nov 2026 |
| `paper/` | the first proposal draft; the current one is `docs/proposal/` | 2 Nov 2026 |
| `thinking-comparison/` | June 2026 thinking-mode comparison logs | 2 Nov 2026 |
| `examples/` | a basic API client example | 2 Nov 2026 |
| `tmp/` | PDF page review images | 2 Nov 2026 |
| `AVO_IMPLEMENTATION_REPORT.md` | the first AVO implementation report | 2 Nov 2026 |
| `client/` | the first rule-learning agent, its dashboards and play tools, and its tests; its game adapter is now `game/` | 2 Nov 2026 |
| `studies-tests/` | tests of the study code in `studies/` (that code imports the archived client) | 2 Nov 2026 |
| `workbench/` | the API's run manager for the first agent, its OpenRouter key and model routes | 2 Nov 2026 |
| `avo-solver/` | AVO's solver score: fresh `solver.py` evaluation and self-checks, the final solver, and the solver prompts; AVO runs research mode only (old campaigns stay readable, not resumable) | 2 Nov 2026 |
| `planner-lean-20261201/` | `harnesses/planner_lean/` (1 Dec 2026): the planner for lean-loop with automatic checks, a per-move prediction line, real `rules.py`/`plan.py`/`search.py` files run by `runner.py`, `play` of the last plan, `history/` and level summaries. Tried only with Claude Haiku 5.5 (runs in `output/planner_lean/`); dropped to restart from the planner baseline | 1 Dec 2026 |
| `planner-20261201/` | `harnesses/planner/` (1 Dec 2026): the agent-driven player plus `check` and `plan` tools on its own rules.py, for any agent (the OpenCode baseline of 26 Nov). Replaced by `harnesses/planner_loop/`, which kept its server, rule checker and planner | 1 Dec 2026 |
| `planner-loop-20261203/` | `harnesses/planner_loop/` (29 Nov to 3 Dec 2026): the planner on lean-loop or OpenCode with rules.py checked automatically after every change (post hook), a summary at each new level (facts-only, with tools), the no-planning prompt line, the A* `plan` (optional `h(board)`), `--continue-from`, and `experiments/react_vs_opencode.py`. Runs: `output/planner_loop/` (29 Nov reproduction, 2 Dec morning, react-vs-opencode). Kept for later: the post hook, summaries and A*. Replaced by `harnesses/planner/` | 3 Dec 2026 |
| `planner-check-20261203/` | `harnesses/planner_check/` (3 Dec 2026): the hook / tool / nov26-summary experiment on OpenCode (renamed tools; check after every change against check_tool; the 26 Nov setup plus level summaries), with its review brief. Runs: `output/planner_check/20261203-planner-check-*` | 3 Dec 2026 |

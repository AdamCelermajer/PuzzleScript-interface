# Planner vs hand search: rule learning and steering (26–27 Nov 2026)

Sources for the page "Planner vs hand search"
(https://claude.ai/artifact/N61n8ypGJuM5RG4ehxp7CE). It compares Qwen 3.8-27B searching by hand with
Qwen writing `rules.py` and letting `plan` search, on `ps_modality-v1`.

Runs analysed:
- 5 Nov OpenCode run: `output/workbench/20261105T080749-vast-4x5090-800-xhigh-merged/run-0001` (main checkout).
- DeepInfra run with the planner: `output/oc_planner/20261126-B-planner-deepinfra` (this worktree, gitignored).

The scripts still point at those absolute paths and at the main checkout `.env` for the OpenRouter key.

## Folders

- `planner-page/`: the page and what builds it.
  - `planner-vs-hand-search.html`: the published page (6 tabs).
  - `build_*.py`: build the tab data; `run1.json` (5 Nov), `run3.json` (DeepInfra) and `rl.json` (rule learning) are their outputs.
  - `steps_data.py` + `build_steer2.py`: the steering tab.
- `rule-learning/`: per-turn grading of rules M1–M8 (`docs/research/rule-learning-20261028/rules.json`).
  - `BRIEF.md`: the grader brief.
  - `make_chunks.py`: splits the runs into `chunks2/`.
  - `grades/`: one JSON per chunk.
- `ask_why/`: steering probes on the DeepInfra run.
  - `sim_workspace.py`: replays the request at call N, adds one question asking for rules.py, check and plan, and emulates the tools. bash runs in Docker; check and plan use the real `oc_planner` code; `do` is blocked.
  - `sim/call-0052`, `call-0150`, `call-0209`: each holds `steps.jsonl`, `summary.json` and the final `workspace/`.
  - `all_levels.py`: plans from every level's start board with a given rules.py, then replays that plan under the true rules.
  - `rules-files/`: the rules.py files tested, plus the two hand patches (`*-push-patched.py`, `*-target-remembered.py`).
  - `ask_rules.py`, `rules-at/`: the text-only probes.
  - `ask_steps*.py`, `steps-why*/`: earlier probes asking why it chose a step.

## Results

- **Enough rules known:**
  - 5 Nov: turn 107; level 4 solved at turn 498, with 103,744 thinking tokens in between.
  - DeepInfra: turn 166; level 4 solved at turn 559, with 70,324 thinking tokens in between.
- **Steering at call 52:** check caught a wrong win rule and Qwen fixed it. Its 7-move plan fails because pushes ignore the white/dark wall in its rules. With that rule patched, plan finds the 33-move solution.
- **Steering at call 150:** its plan solves level 3 in 57 moves, the shortest. Its rules.py fails on level 4 because of tiles it had not seen yet.
- **Steering at call 209:** its rules.py solves all 4 levels with no patch (6, 33, 66 and 158 moves).
  - Level 4 thinking: about 43,200 tokens steered, against 68,933 in the real run.
  - Level 4 moves: 158 steered, against 348 in the real run.

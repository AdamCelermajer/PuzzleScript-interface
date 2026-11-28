---
date: 2026-11-27
title: Planner vs hand search - rule learning per turn and steering at calls 52, 150, 209
threads: [qwen-harness]
runs: [output/oc_planner/20261126-B-planner-deepinfra, output/workbench/20261105T080749-vast-4x5090-800-xhigh-merged/run-0001]
commits: [01e61e1]
docs: [docs/research/planner-steering-20261127/README.md]
reconstructed: false
---
## Did
- Graded rules M1-M8 per turn in the 5 Nov run and the DeepInfra planner run, using LLM graders on chunks of the runs.
- Asked Qwen for rules.py at calls 52, 150 and 209 of the DeepInfra run, in a simulated workspace with real check and plan; cost $0.12, $0.06 and $0.16.
- Tested each rules.py from every level's start board; added the rule-learning and steering tabs to the page shown to the supervisors.
## Found
- Enough rules known at turn 107 (5 Nov) and turn 166 (DeepInfra); level 4 solved only at turns 498 and 559, with 103,744 and 70,324 thinking tokens in between.
- Call 52: check caught the wrong win rule and Qwen fixed it; its plan fails on a push rule it never tested; with that rule patched, plan solves level 2 in 33 moves.
- Call 150: it solves levels 1-3 (57 moves on level 3, the shortest) and fails level 4 on unseen tiles.
- Call 209: its rules.py solves all 4 levels unaided; level 4 takes about 43k thinking tokens and 158 moves, against 69k and 348 in the real run.
- Steering at 52 or 150 costs more than the real run, since levels 2-3 were cheap; the saving is on level 4.
## Decided
- Paid retries and extra samples need Adam's approval first.
## Next
- —

---
date: 2026-12-07
title: Run control - stop, steer and resume any run
threads: [harness-revamp, qwen-harness]
runs: []
commits: [7c50a8e, 36deb5b, e49eb28]
docs: [agents/README.md, harnesses/planner/README.md, harnesses/README.md]
reconstructed: false
---
## Did
- Added three commands to `agents.control`: `stop` (the run ends after its current step), `steer "TEXT"` (shown once as "[note from the operator] TEXT" under the next tool result or with the next instruction, logged in `steer.jsonl`) and `resume`.
- `resume` continues a stopped, crashed or killed run in a new `<name>-resumeN` folder: the game replayed to the same board and move count, the player's files restored, the conversation rebuilt from `calls/` and OpenCode's tool events and loaded with `opencode import`. `--max-steps` raises the budget, `--endpoint` moves the run to another GPU, `--message` adds a note.
- Works for `planner` and agent-driven `agentic` (planner runs through `agentic.play`). Only planner was run end to end; for agentic only the launch command was checked, with a dry run. The 3 Dec pause and hold code stays; its old `resume` is now `unpause`.
## Found
- Tests: 744 passed, 4 skipped.
- Free checks on real OpenCode in Docker with a fake model: a small planner run stopped and resumed through `agents.control` carried its conversation exactly, and each note was shown once.
- A copy of the killed run `20261203-planner-check-hook-r2` (356 moves, 3 levels, 71 messages, 80k tokens), relabelled as a planner run, resumed in 37 s: the same 71 messages and picture, then the note; all 8 files identical; 2 new moves, then stopped.
- With no note waiting, tool results are unchanged (compared with `20261203-planner-check-tool-r1`).
## Decided
- Stop, steer and resume are the only run-control primitives; timeouts, spot GPUs and endpoint moves are built from them (Adam).
- Self-hosted Qwen moves from Modal to rented vast.ai machines: Modal was too expensive (Adam).
## Next
- vast.ai rental setup for the planner runs.
- Count a resumed run's moves and thinking across its `-resumeN` folders on the results page.

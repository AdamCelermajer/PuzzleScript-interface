---
date: 2026-11-28
title: Framework and harness merged - harnesses run on swappable agents
threads: [harness-revamp, qwen-harness]
runs: []
commits: [374df52, 50e04f1]
docs: [harnesses/README.md, agents/README.md, docs/architecture/workbench.md, docs/architecture/revamp-contract.md]
reconstructed: false
---
## Did
- Renamed `frameworks/` to `harnesses/` (agentic, planner, avo, harness2) and the old `harnesses/` to `agents/` (codex, claude-code, opencode, opencode-lean, antigravity, bare).
- Changed the CLI to `agents.launch --harness <id> --agent <id>`, run specs to `run-spec-v3`, and the workbench API and UI to the same words.
- Moved the planner's rules.py engine into `harnesses/planner/`; archived lean, lean_oc, hybrid and hybrid2 to `archive/qwen-lean-20261128/`.
## Found
- Tests: 473 Python passed, 2 skipped; web 58/58; a test API on port 8020 listed old oc_planner runs as harness `planner` with agent `opencode`.
## Decided
- A harness is the method around the game (prompt, tools, what is kept); an agent is the loop that runs it, so the same harness runs on OpenCode or on our own lean loop (Adam).
- Old runs stay as they are on disk and are read through `current_names` / `current_command`; old ids `baseline` and `oc_planner` map to `agentic` and `planner`.
## Next
- Agent interface (add_tool, after_tool, on_context_full) and a spec for our own lean agent, for Adam to check before building.

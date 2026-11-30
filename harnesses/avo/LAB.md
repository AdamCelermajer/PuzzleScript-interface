# AVO

Operator entry point: start `npm run workbench` and use the Launch page, or run
`python -m agents.launch --harness avo --agent <agent> ...`. Each campaign runs in one plain
Docker container; agent sessions refuse to start outside it. The native commands below describe
the controller interface. See `agents/README.md`.

AVO gives a persistent agent session (codex, claude-code, opencode, opencode-lean, antigravity
or bare) an isolated workspace and a small interface to an unknown environment. The agent
advances through the game as far as it can, keeping `world_model.md`; a candidate scores
the levels its research session completes (fewer actions break ties). There is no solver:
solver-scored AVO was archived on 2 Nov 2026 (`archive/avo-solver/`).

The agent decides how to use its workspace. It may create notes, scripts, simulations,
tests, intermediate representations, or temporary hardcoded transitions. The framework
does not impose an internal hypothesis format or candidate-publication workflow.

The framework owns observations, environment execution, checkpoints, budgets, terminal
detection, artifact archival, and scoring. Action IDs remain opaque.

## Layout

```text
harnesses/avo/
  harness.py                  Harness declaration (options, container entry, resume)
  core/                       environment execution and evidence
  client/                     turn protocol and the agent-agnostic client
  environments/puzzlescript/ PuzzleScript adapter, prompt, and fitness
  evolution/                  outer x_i optimizer and candidate evaluation
  prompts/                    player and outer instructions
  tests/                      maintained tests
  research_score.py           a session's best level and the tie-break
  run.py                      one research run
  evolve.py                   outer sequence of research runs
```

## Run PuzzleScript

Start the local stack:

```powershell
npm run local
```

Then run one player or the outer optimizer:

```powershell
uv run python -m harnesses.avo.run --profile puzzlescript --set game_id=ps_sokoban_basic-v1
uv run python -m harnesses.avo.evolve --profile puzzlescript --set game_id=ps_midas-v1
```

Run artifacts default to `output/avo/runs/` and `output/avo/evolution/`; older runs stay
in `avo/output/`.

See `SPEC.md` for the runtime contract and `evolution/README.md` for the x_i layout.

## Session logs

Every agent session writes its record outside the agent workspace (`agents/base.py`). A
single run uses `<output>/analysis/`; evolution uses `<output>/optimizer_analysis/` for the
outer optimizer and `<output>/x_NNNN/research/analysis/` for each inner player.

The record holds `session.json` (agent, model, effort, role), `system_prompt.txt`, our
message of each turn in `sent.jsonl`, the normalized events in `agent_events.jsonl`, each
turn's raw CLI output in `raw/turn-N.jsonl`, AVO's `session_metadata.json`, and, for agents
that route their model calls through the call recorder (`agents/recorder.py`), every request
and its reply as sent in `calls/`; `session.json` says when an agent's calls are not recorded.
The recorder never saves authorization, API-key or cookie headers.

Session logs may contain full prompts, reasoning emitted by the server, command
output, tool results, and workspace contents. Treat the output directory as
private data.

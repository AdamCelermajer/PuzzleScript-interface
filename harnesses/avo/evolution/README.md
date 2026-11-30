# Whole-run AVO loop

Operator entry point: the workbench Launch page (`npm run workbench`), or
`python -m agents.launch --harness avo --agent <agent> ...`, runs each campaign in one
Docker container. The native command below describes the controller interface; agent
sessions refuse to start outside the container. See `../../README.md`.

The outer loop evaluates complete player-agent packages.

```text
x_i = STRATEGY.md + inherited seed
R_i = one fresh, 500-action research run using x_i
f(x_i) = most levels completed during R_i (fewer actions to reach them break ties)
```

The outer optimizer designs `x_0001` from one frozen initial observation. After each
evaluation it can page through the complete research events, including full boards and
transitions. It can inspect, fork, register, and evaluate
`RunCandidate` packages but has no environment actions. The existing player agent retains the
environment tools, evidence, checkpoints, free-form workspace, supervisor, and task
evaluator.

PuzzleScript example:

```powershell
uv run python -m harnesses.avo.evolve `
  --profile puzzlescript `
  --set game_id=ps_midas-v1 `
  --max-evaluations 10 `
  --player-model gpt-5.3-codex-spark `
  --player-effort high `
  --player-max-environment-steps 500 `
  --optimizer-model gpt-5.6-sol `
  --optimizer-effort high `
  --optimizer-max-agent-turns 30
```

These are the defaults: the outer `gpt-5.6-sol` session may evaluate up to ten
complete hypotheses (`x_0001` through `x_0010`). Each hypothesis gets one isolated
`gpt-5.3-codex-spark` high-effort research session with at most 500 environment
actions. Candidate ids are `x_` followed by letters, digits, `_` or `-`.

`--max-wall-seconds` limits the whole campaign: each research session is capped at the
campaign's remaining time, and the elapsed time is kept in `wall_clock.json` (saved at every
optimizer tool call), so a resumed campaign continues the same clock: a campaign that used up
its time resumes only with a larger `--max-wall-seconds` (or 0), and the resume says so.
A player agent that fails before any game action (its model endpoint down) is an
infrastructure failure too, not a 0-level attempt. A resume keeps the agent, models, game and conditions
(`harness.py:check_resume`); the wall-time limit and the evaluation count may change.
A backend failure during an evaluation stops the campaign (`error.json`, needs assistance);
a failed agent turn after at least one game action is recorded as an attempt with finish
reason `agent error: ...`.

Output:

```text
output/avo/evolution/<run>/
├── evolution_config.json
├── lineage.json
├── wall_clock.json      campaign time used so far, kept across resumes
├── optimizer_analysis/  the optimizer's session record (see ../LAB.md)
├── outer/               the optimizer's workspace, kept across resumes
│   └── drafts/
├── orphans/             registrations a stop cut before the lineage saved them (only if any)
├── x_0001/
│   ├── manifest.json
│   ├── STRATEGY.md
│   ├── seed/
│   ├── research/
│   │   ├── analysis/    the player's session record
│   │   ├── evidence.jsonl
│   │   └── frames/
│   ├── research.crashed-1/  an attempt that raised before it was recorded (only if retried)
│   ├── solver/          final workspace (historical name), inherited by children
│   └── summary.json
└── x_0002/
```

There is no solver: the research session is the scored run (`../research_score.py`).
Solver-scored AVO, with its fresh `solver.py` evaluation and self-checks, was archived on
2 Nov 2026 (`archive/avo-solver/`). Failed evaluations remain in `lineage.json` and must
become evidence for the outer optimizer's next candidate rather than triggering a new
top-level run directory.

The outer optimizer and every inner player have independent agent session records.
See `../LAB.md` for their contents, including the model calls recorded for every session.

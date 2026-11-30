# Harnesses

A **harness** is everything around the game for one method: the prompt, the tools, what
history is kept, and its options. An **agent** (`agents/`) is the swappable coding CLI or
in-process loop that runs it (codex, claude-code, opencode, opencode-lean, antigravity, bare,
lean-loop).
Every run is one harness × one agent × one model, launched as one Docker container by
`python -m agents.launch --harness <id> --agent <id> ...`.

| id | folder | what it is | options | restart |
|---|---|---|---|---|
| `agentic` | `agentic/` | shown as Baseline: the coding agent plays the game itself, no outer method; `driver` sets who drives it: `controller` (`run.py` and `turn_based.py`, we send one frame per call and get one action) or `agent` (`agentic.py`, the agent plays through `python game.py` in a folder that persists). See `agentic/README.md` | `max_steps`, `driver`, `stop_after_levels` (end once N levels are done, without showing the next one), `start_level`, `one_level` (play only the start level), `hide_budget`, `temperature`, `restore_context` and `carry_moves` (how a continued run goes on); controller only: `memento` (a fresh session every turn), `turn_timeout`; agent driver only: `start` (a folder under `studies/<study>/start/` whose files the agent's folder starts with). The controller always gives the agent a `notes/` folder and asks it to keep its working memory there (until 21 Oct 2026 this was the `notes` option, "Baseline+") | `--continue-from PARENT` into a new directory; with the agent driver only with `carry_moves` |
| `planner` | `planner/` | the agent-driven `agentic` player plus tools that run the agent's own `rules.py`: `check` (test it on every move so far) and `plan` (search with it from the current board, played with `do`). With an agent that has the `after_tool` capability (`lean-loop`) it runs in auto-check mode: `do`, `play` (a list of actions in one call, stopped where `rules.py` has no rule, at the first board it predicts wrong, or when a level ends) and `plan` are offered, there is no `check` tool, `rules.py` is checked automatically whenever it changes (this level's moves apart from the earlier levels'), tile numbers new to the run are named under the grid, and a reply without a tool call gets a nudge. If the agent's folder has a `plan.py`, `plan` runs its own `plan(board)` (with the built-in search as a helper, `search(board, goal, heuristic)`). With `context_summary` too, the history is replaced by the agent's own summary at every new level. `auto_check` and `level_summary` in `run_config.json` and `result.json` say which a run used | `max_steps`, `stop_after_levels`, `start_level`, `one_level` | `--continue-from PARENT` extends a finished planner run in a new directory: the parent's moves are replayed and counted, `--max-steps` is the new total |
| `avo` | `avo/` | an optimizer agent evolves a player's strategy; there is no solver: a candidate scores the levels its research session completes, fewer actions breaking ties ("AVO · research score", `avo/research_score.py`). Solver-scored AVO (`fitness`, `solver_moves`, `final_solver`) was archived on 2 Nov 2026 (`archive/avo-solver/`) | `max_evaluations`, `research_moves`, `world_model_mode`, `research_moves_schedule`, `attempt_world_model`, `continue_levels`; plus `--optimizer-model/--optimizer-effort` | `--resume` in the same directory (research campaigns only) |
| `harness2` | `harness2/` | Harness²: a coach edits the harness files (AGENTS.md, skills, scripts) of an agent that plays through `game.py` in its own folder, from run outcomes; the kept harness is re-run fresh | `k`, `recursion`, `max_steps`, `stop_after_levels` (per player run); per-level runs: `levels` (each of levels 1..N its own task), `budgets` (game actions of each round), `skip_below_shortest`, `max_rounds`; plus `--optimizer-model/--optimizer-effort` | `--resume` in the same directory |

The launcher, the container entry (`agents/entry.py`) and the workbench read only the
interface in `base.py`, through `registry.py`:

- `Option(name, kind, default, ...)`: becomes the CLI flag `--name-with-dashes`, the key in
  `run_spec.json` `options`, and an editor on the workbench Launch page. A choice or bool
  option with several selected values launches one matched run per value.
- `Harness.entry(spec, resume, results, parent)`: the module and arguments run inside the
  container.
- `optimizer`, `artifact` (subfolder the harness writes its records to, e.g. AVO's
  `campaign/`), `restart` and `check_restart`, and `variant` (display name for a set of
  options).
- `check(options)`: a host-side check across options (e.g. Baseline's `start` needs the agent
  driver); `prepare(spec, run_dir)`: host-side, before the container starts, copies what the run
  needs into its directory (Baseline's `start` folder becomes `<run>/start/`).

## Adding a harness

1. Create `harnesses/<id>/` with the code and a `harness.py` that defines one `Harness`.
2. Add it to `HARNESSES` in `registry.py`.

The CLI flags, `run_spec.json`, the workbench API (`GET /api/workbench/harnesses`) and the
Launch form follow from the declaration. A harness without an `artifact` folder should
write `result.json` in the agentic shape (`status`, `solved`, `levels_completed`,
`action_count`) so the run catalog can show its outcome.

## Harness²

Uses Google Research's [Harness²](https://github.com/google-research/harness2), pinned to
`1cfe254e8d25b15f37048c3730134686abe60335`. One task is one PuzzleScript game.

The player is `agentic` with `driver=agent` (`agentic/agentic.py`, notes off), set up as in the paper: one OpenCode session with one task and
one working folder that persists for the whole rollout. It plays only through
the `do` tool (`python game.py do ACTION`, RESET is one of the actions) in that folder; a small server in the player
process owns the game session and the action budget and records every move in the
baseline shape (`transitions.jsonl`, `frames/`, `result.json`), so the run page replays
each rollout. When the agent ends a turn with actions left it is told to continue in the
same session (two turns without an action end the rollout). At the end, with the game
closed, it writes `world_model.md` as a report; it goes to the coach (with a `solver.py`, if the
player wrote one on its own), and its folder is kept under `workspace/`. The starting harness is
empty (stock OpenCode); candidates add `AGENTS.md`, `.opencode/` skills, agents and
plugins, and `scripts/` to the folder before the session starts.

The improver uses our installed OpenCode binary, `--optimizer-model` and
`--optimizer-effort`, capped at 120 steps per session. Parallel and sequential recursion
both expose levels completed and actions used in every trajectory. Adoption considers
all base, INV, DOM and composition rollouts: most levels, then fewer actions, then base
on an exact tie. There is no blind selector or cross-game library.

At `k=1`, each game uses **4 player runs + 1 fresh final run, 3 improver sessions**
(invalid proposals or transport failures can add improver attempts). The fresh final run
supplies the root `result.json`; `adoption.json` records base levels, best-of-pool levels,
the adopted label and every selection rollout. `recursion.json` and `improver/` retain
stage decisions and session logs. Resume reuses completed players and cached proposals;
an interrupted player restarts only its own rollout. `--max-wall-seconds` applies per
player and per improver session (0 leaves players unlimited; improvers default to 3600s).

```powershell
uv run python -m agents.launch --harness harness2 --agent opencode --model openrouter/qwen/qwen3.8-27b --effort low --optimizer-model openrouter/anthropic/claude-opus-4.8 --optimizer-effort high --game-id ps_modality-v1 --backend-url http://host.docker.internal:8000 --k 1 --recursion parallel --max-steps 200
```

Local tests need Python 3.12 or 3.13 and `uv sync --extra dev`; the Docker image uses 3.12.

## Outputs

New CLI runs default to `output/<harness>/<run>`; workbench launches use
`output/workbench/<job>/run-NNNN`. Runs from before this layout stay where they were
recorded (`avo/output/`, `studies/codex_agent/output/`, `output/baseline/`,
`output/oc_planner/`); the catalog still reads them. New runs write `run_spec.json` as
`run-spec-v3` (`harness`, `agent`). `current_names` in `registry.py` reads the older ones:
`run-spec-v2` said `framework` for the harness and `harness` for the agent, with the ids
`baseline` (now `agentic`) and `oc_planner` (now `planner`); `run-spec-v1` (`mode`: baseline,
baseline-plus, campaign) maps to `agentic` (notes off/on) and `avo`.

# PuzzleScript Research Workbench

A local workbench for running AVO campaigns and persistent Codex players against
PuzzleScript through an ARC-compatible interface, then inspecting their evidence.

## Start here

```powershell
npm install
uv sync
npm run workbench
```

Start Docker Desktop before launching. Open [Runs](http://127.0.0.1:5173/).
The launcher starts/reuses the `puzzlescript-backend` Compose stack: Node runtime
(3543) and ARC service (8000). Workbench API (8010) and Vite website (5173) stay
local. Closing its terminal stops only the local processes that launcher created;
the shared backend stays running until `scripts/backend.ps1 stop`. See
[backend management and local debugging](docs/architecture/docker-backend.md).
Experiment workers and
Docker campaigns have their own lifetime; stop a workbench-owned batch from Runs.

The website alone (`npm run website:dev` or `scripts/start-website-monitor.ps1`)
is not the full workbench: run discovery, launch controls and the paper library
require the Workbench API too. Live AVO trace routes are provided by Vite's local
dev server; `website:build` produces the static pages, not a standalone live backend.

## Workflows

| Page | Purpose |
| --- | --- |
| Runs (`/`) | All active AVO/Codex runs, grouped by batch; process status and last evidence |
| AVO (`/runs/avo.html`) | Review and launch one or several independent Docker campaigns |
| Codex player (`/runs/codex.html`) | Baseline/baseline+, game/model/effort/repeat matrices, and new-session continuation |
| Results (`/runs/results.html`) | Compare individual outcomes and open their traces and artifacts |
| AVO console (`/experiments/avo-lab.html`) | Candidate lineage, research and fresh evaluation frames, logs, artifacts and architecture |
| Research | Papers, notes, goal recognition, optimal path and other studies |

AVO and direct-play launches require the `puzzlescript-agents:local` Docker image
and the chosen agent's credentials. See [agents](agents/README.md).
Use `http://host.docker.internal:8000` for the host ARC backend from Docker.
Parallel campaigns are independent per-game lineages; they do not share research.
AVO fitness is the levels a candidate's research session completes, fewer actions
breaking ties; solver-scored AVO was archived on 2 Nov 2026.

The direct Codex player uses the existing Codex OAuth login. Baseline+ enables
its persistent note tools. Continuation creates a separate session/run, verifies
replayed transitions and retains the parent game, model, effort and condition;
the entered action budget is additional. See [player details](harnesses/agentic/README.md).

Launch forms show the run count, concurrency, time limit and exact commands before
launch. They do not start model calls during preview. Stop controls act only on
batches created by the workbench; externally owned experiments are monitor-only.

## Source ownership

- `website/`: navigation, launch forms, run/result pages and AVO trace viewer.
- `workbench/`: local API, artifact catalog and bounded experiment workers.
- `harnesses/`: the harnesses, one folder per method (`agentic` direct player, `planner`, `avo`
  campaigns, `harness2`): prompt, tools, history and options, plus `registry.py`; see its [README](harnesses/README.md).
- `agents/`: the agents that run a harness (codex, claude-code, opencode, opencode-lean, antigravity,
  bare) and `python -m agents.launch --harness <id> --agent <id>` (one Docker container per run).
- `puzzlescript_interface/`: Node game engine and ARC-compatible Python service.
- `game/`: the game adapter and types every harness uses.
- `studies/`: other research studies (their outputs are still listed by the workbench); `studies/old_react/` preserves an earlier approach.
- `archive/`: code and documents no longer used (old website pages, AVO's legacy runner, the first proposal); not imported, not tested.
- `benchmark/`: benchmark server and scoring tools; see its [README](benchmark/README.md).

New workbench artifacts go under `output/workbench/<batch>/run-NNNN/`; CLI launches
default to `output/<harness>/<run>/`. Existing artifacts stay where they are: the
catalog also reads `avo/output/` and `studies/codex_agent/output/`, excluding copied
controller trees and workspaces.
Generated `output/` and `outputs/` are ignored by Git. Already tracked historical
artifacts remain tracked; no archive is deleted or silently migrated.

## Other entry points

```powershell
npm run local                         # Docker Node + ARC service, no workbench
npm run benchmark:local               # benchmark stack
uv run python -m agents.launch --harness agentic --agent codex --model gpt-5.6-sol `
  --effort low --game-id ps_sokoban_basic-v1 --backend-url http://host.docker.internal:8000
uv run python -m harnesses.agentic.batch --game-id ps_sokoban_basic-v1 --repeats 3 --parallel 3
```

OpenCode and bare use OpenRouter (`OPENROUTER_API_KEY`). Official ARC
runs require `ARC_API_KEY`; local games do not. Copy `.env.example` only if these
optional settings are needed. The maintained Codex workflows use OAuth.

## Checks

```powershell
uv run python -m pytest tests/workbench tests/agents harnesses/agentic/tests harnesses/avo/tests -q
node --test tests/workbench/run-paths.test.mjs
npm run website:build
npm test
```

[Workbench architecture and status semantics](docs/architecture/workbench.md)

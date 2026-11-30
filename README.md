# PuzzleScript Research Workbench

A local workbench for running LLM agents on PuzzleScript games through an
ARC-compatible interface, then inspecting their evidence. A run is one harness
(`agentic` player, `planner`, `avo` campaigns, `harness2`) on one agent (codex,
claude-code, opencode, opencode-lean, antigravity, bare, lean-loop).

## Start here

```powershell
npm install
npm --prefix website/app install
uv sync --extra dev
npm run workbench
```

Start Docker Desktop before launching. Open [Results](http://127.0.0.1:5173/).
The launcher starts/reuses the `puzzlescript-backend` Compose stack: Node runtime
(3543) and ARC service (8000). Workbench API (8010) and Vite website (5173) stay
local. Closing its terminal stops only the local processes that launcher created;
the shared backend stays running until `scripts/backend.ps1 stop`. See
[backend management and local debugging](docs/architecture/docker-backend.md).
Experiment workers and
Docker campaigns have their own lifetime; stop a workbench-owned batch from Runs.

The website alone (`npm run website:dev` or `scripts/start-website-monitor.ps1`)
is not the full workbench: run discovery, launch controls, live traces and the paper
library come from the Workbench API (FastAPI); Vite only serves the SPA and proxies.

## Workflows

| Page | Purpose |
| --- | --- |
| Results (`/`) | Game × agent/model grid: runs and best levels per cell |
| Board (`/board`) | Research board cards (Present mode, PDF export) |
| Runs (`/runs`) | All runs, grouped by batch; process status and last evidence |
| Run detail (`/runs/<run>`) | One run's moves, frames, model calls and artifacts |
| Prompt build (`/prompt-build`) | One recorded session, call by call: what the model was sent |
| Launch (`/launch`) | Harness × agent × model × game matrices, continuation and resume |
| Pinned (`/pinned`) | Moments kept from run timelines, with notes |
| Compare (`/compare`) | Side-by-side runs |
| Benchmarks (`/benchmarks`) | Game catalog, play, tags and per-game evidence |
| Diary (`/diary`) | Work-session entries from `docs/diary/` |
| Tools (`/tools`) | Notes, paper library, BFS optimal path |

Launches require the `puzzlescript-agents:local` Docker image
and the chosen agent's credentials. See [agents](agents/README.md).
Use `http://host.docker.internal:8000` for the host ARC backend from Docker.
Parallel campaigns are independent per-game lineages; they do not share research.
AVO fitness is the levels a candidate's research session completes, fewer actions
breaking ties; solver-scored AVO was archived on 2 Nov 2026.

The `agentic` player runs on any agent and always has a `notes/` folder for its
working memory. Continuation creates a separate session/run, verifies
replayed transitions and retains the parent game, model, effort and condition;
the entered action budget is additional. See [player details](harnesses/agentic/README.md).

Launch forms show the run count, concurrency, time limit and exact commands before
launch. They do not start model calls during preview. Stop controls act only on
batches created by the workbench; externally owned experiments are monitor-only.

## Source ownership

- `website/app/`: the workbench SPA (React): navigation, launch forms, run/result pages and trace viewers.
- `workbench/`: local API, artifact catalog and bounded experiment workers.
- `harnesses/`: the harnesses, one folder per method (`agentic` direct player, `planner`, `avo`
  campaigns, `harness2`): prompt, tools, history and options, plus `registry.py`; see its [README](harnesses/README.md).
- `agents/`: the agents that run a harness (codex, claude-code, opencode, opencode-lean, antigravity,
  bare, lean-loop: our own stripped-down agent) and `python -m agents.launch --harness <id> --agent <id>` (one Docker container per run).
- `puzzlescript_interface/`: Node game engine and ARC-compatible Python service.
- `game/`: the game adapter and types every harness uses.
- `studies/`: `thursday/` analysis scripts and `goal_recognition/` (read by the Benchmarks page); `studies/codex_agent/output/` is still listed by the workbench.
- `experiement/bfs_solver/`: the BFS solver behind the optimal-path tool (the misspelt name is imported by `workbench/app.py`).
- `archive/`: code and documents no longer used (old website pages, AVO's legacy runner, the first proposal, retired studies and scripts); not imported, not tested.
- `benchmark/`: benchmark server and scoring tools; see its [README](benchmark/README.md).

New workbench artifacts go under `output/workbench/<batch>/run-NNNN/`; CLI launches
default to `output/<harness>/<run>/`. Existing artifacts stay where they are: the
catalog also reads `avo/output/` and `studies/codex_agent/output/`, excluding copied
controller trees and workspaces.
Generated `output/`, `outputs/` and `avo/output/` are ignored by Git and kept on
disk; no archive is deleted or silently migrated.

## Other entry points

```powershell
npm run local                         # Docker Node + ARC service, no workbench
npm run benchmark:local               # benchmark stack
uv run python -m agents.launch --harness agentic --agent codex --model gpt-5.6-sol `
  --effort low --game-id ps_sokoban_basic-v1 --backend-url http://host.docker.internal:8000
uv run python -m harnesses.agentic.batch --game-id ps_sokoban_basic-v1 --repeats 3 --parallel 3
```

OpenCode, opencode-lean and bare use OpenRouter (`OPENROUTER_API_KEY`) or NanoGPT
(`NANOGPT_API_KEY`); lean-loop uses OpenRouter or the vast.ai vLLM (`VAST_LLM_BASE_URL`);
Claude Code uses `CLAUDE_CODE_OAUTH_TOKEN`. Official ARC
runs require `ARC_API_KEY`; local games do not. Copy `.env.example` only if these
optional settings are needed. The maintained Codex workflows use OAuth.

## Checks

```powershell
npm test                 # pytest (tests/, harnesses/) and the offline Node runtime tests
npm run test:web         # SPA unit tests (vitest)
npm run website:build
```

[Workbench architecture and status semantics](docs/architecture/workbench.md)

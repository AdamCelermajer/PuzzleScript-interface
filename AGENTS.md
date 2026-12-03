# AGENTS.md

This file provides guidance to coding agents (Codex, Claude Code and others) when working with code in this repository.

## Project Overview

A research framework for LLM agents that learn puzzle game mechanics by observing state transitions. Supports two environments:
1. **PuzzleScript** – local games stored as `puzzlescript_interface/games/<name>/script.txt`, run via a local Node.js runtime plus ARC-compatible Python service
2. **ARC-AGI-3** – official benchmark tasks accessed through a remote REST API

## Repo Layout

A run is one **harness** plus one **agent**. A harness is everything around the game for one method: prompt, tools, what history is kept, options. An agent is the swappable loop or coding CLI that runs it (codex, claude-code, opencode, opencode-lean, antigravity, bare, lean-loop: our own stripped-down agent on OpenRouter or vast.ai). The maintained harnesses are `agentic` (the minimal harness, shown as Baseline, no outer method; `--driver controller|agent` sets who drives the game; the controller always gives the agent a `notes/` folder to keep its working memory in), `planner_loop` (the agent-driven player on lean-loop with `plan` on its own rules.py, checked automatically after every change, and a summary at each new level: the setup of the 29 Nov 4/4 Modality run), `avo` (campaigns) and `harness2` (score-aware Harness²: a coach edits the harness files of an agent that plays through a game command). The browser homepage is a run catalog, not the historical rule agent.

- `website/app/` and `workbench/` — the workbench single-page app (React) and its FastAPI backend: runs, launch, benchmarks, diary, tools. Code and studies no longer used are kept in `archive/` (not imported, not tested).
- `harnesses/` — the harnesses, one folder each (`agentic/`: the player without an outer method, `run.py`/`turn_based.py` when our controller drives and `agentic.py` when the agent drives through `game.py`, continuation and batches; `planner_loop/`; `avo/`: AVO research/evolution, prompts and evaluation; `harness2/`), declared through `Harness`/`Option` in `base.py` and listed in `registry.py`. Adding a harness = one folder with `harness.py` + one line in `registry.py`. See `harnesses/README.md`.
- `agents/` — the agents (codex, claude-code, opencode, opencode-lean, antigravity, bare, lean-loop) and `python -m agents.launch --harness <harness id> --agent <agent id> ...`, which runs every run in one Docker container. See `agents/README.md`.
- `benchmark/` — the benchmark catalog (`games.json`, tracks), its server and scoring tools; see `benchmark/README.md`.
- `experiement/` (misspelling kept: `workbench/app.py` imports it) — `bfs_solver/`, the BFS solver behind the workbench optimal-path tool.
- `studies/` — `thursday/` (analysis scripts and agent start folders) and `goal_recognition/` (its data is read by `workbench/benchmarks.py`); `studies/codex_agent/output/` is an old run root. Retired studies are in `archive/studies/`.
- `scripts/` — backend/workbench launchers (`backend.ps1`, `start-workbench.ps1`, `start-owned-processes.ps1`), the vast.ai campaign (`vast/campaign.py`, `vast-tunnel.ps1`) and benchmark build scripts.
- Run outputs: new CLI runs default to `output/<harness>/<run>`, workbench launches to `output/workbench/<job>/run-NNNN`; older runs stay in `avo/output/` and `studies/codex_agent/output/` (archives the catalog still reads). `run_spec.json` is `run-spec-v3` (`harness`, `agent`); older v1/v2 specs said `framework` for the harness and `harness` for the agent, and are read through `current_names` in `harnesses/registry.py`.

Shared environment code:

- `game/` — the game as harnesses see it: `arcade_env.py` (reset/step/frames over the local service or official ARC), `types.py` (`GameAction`, `GameState`, `FrameData`) and `grid.py`. The first rule-learning agent that used to live with it is in `archive/client/`.
- `puzzlescript_interface/` — the local PuzzleScript implementation of an ARC-compatible challenge surface. This includes the PuzzleScript games, Node.js runtime, and FastAPI adapter.

## Runtime Architecture

The project has a deliberate split: the PuzzleScript game engine only exists as an npm package, so a **Node.js Express server** wraps it and exposes an internal REST API. A separate **Python ARC-compatible service** adapts that runtime into the public ARC-AGI-3 contract, and the harnesses talk only to that ARC surface.

```
Harnesses (harnesses/, through game/arcade_env.py)
    ↓ ARC toolkit / ARC REST
PuzzleScript ARC Service (puzzlescript_interface/api/app.py)
    ↓ internal HTTP REST
Node.js Server (puzzlescript_interface/runtime/server.js)  ←→  PuzzleScript npm package
```

For official ARC-AGI-3 tasks, the harnesses communicate directly with the remote API through the same ARC toolkit path.

## Setup & Running

**Install dependencies (once):**
```bash
npm install        # Node.js deps (the SPA has its own: npm --prefix website/app install)
uv sync --extra dev   # Python deps; pip fallback: `pip install -r requirements.txt` (runtime deps exported from uv.lock: `uv export --no-hashes --format requirements-txt -o requirements.txt`; add `pytest httpx` for tests)
```

**Environment variables** (`.env`, see `.env.example`) — each agent has one provider: Codex uses the existing Codex OAuth login (`~/.codex/auth.json`), Claude Code uses `CLAUDE_CODE_OAUTH_TOKEN`, OpenCode and bare use `OPENROUTER_API_KEY` / `NANOGPT_API_KEY`, lean-loop uses `OPENROUTER_API_KEY` or the vast.ai endpoint, Antigravity uses the `puzzlescript-agy-home` Docker volume (`uv run python -m agents.launch login antigravity`). Settings:
- `CLAUDE_CODE_OAUTH_TOKEN` — Claude Code agent
- `OPENROUTER_API_KEY` — OpenRouter API (opencode, opencode-lean, bare, lean-loop)
- `NANOGPT_API_KEY` — NanoGPT API (opencode, opencode-lean, bare)
- `VAST_LLM_BASE_URL` — self-hosted vLLM endpoint for `vast/` models (default `http://host.docker.internal:18100/v1`, the SSH tunnel); `VAST_API_KEY` is read only by `scripts/vast/campaign.py`
- `ARC_API_KEY` — ARC-AGI-3 official API (required only for official ARC-AGI-3 runs)
- `PORT` — port of the Node.js PuzzleScript runtime (default `3543`; `PUZZLESCRIPT_RUNTIME_PORT` takes precedence)
- `ARC_PROXY_PORT` — port of the local ARC-compatible Python service (default `8000`)
- `PUZZLESCRIPT_SERVER_URL` — URL override for the Python service to reach the Node.js runtime
- `WORKBENCH_API_PORT` / `WORKBENCH_WEB_PORT` — workbench API (default `8010`) and SPA (default `5173`)
- `PUZZLESCRIPT_GRID_ENCODING` — grid encoding (default `visible-cell-v1`; see Data Flow)
- `PUZZLESCRIPT_RENDER_SCALE` — pixels per sprite pixel of `rendered_frame` (a positive integer, default 28 on host and in Docker; 9 reproduces older host-run images)
- `PUZZLESCRIPT_GAME_HISTORY=1` — write `puzzlescript_interface/.runtime/game_history.jsonl` (off by default)

**Start the local PuzzleScript stack** (runtime + ARC service in Docker):
```bash
npm run local                  # docker compose up -d --wait, via scripts/backend.ps1 up
scripts/backend.ps1 status     # both services and ports
scripts/backend.ps1 stop       # stop both backend services
```

`npm run local` starts the `puzzlescript-backend` Compose stack, waits for health and returns; the stack keeps running until `scripts/backend.ps1 stop`. See `docs/architecture/docker-backend.md`.

**Host-only Node debugging** (stop the Docker backend first: same ports):
```bash
npm start          # scripts/start-owned-processes.ps1: the Node runtime on the host
npm run dev        # dev mode with auto-restart (nodemon)
```

**Start only the local PuzzleScript ARC service**:
```bash
uv run python -m puzzlescript_interface.api.main
```

## Key Source Files

| File | Role |
|------|------|
| `puzzlescript_interface/runtime/server.js` | Node.js PuzzleScript runtime — session management, game execution, internal REST API |
| `puzzlescript_interface/api/app.py` | ARC-compatible PuzzleScript service — game catalog, scorecards, `/api/...` routes |
| `game/arcade_env.py` | ARC toolkit adapter for both local PuzzleScript and official ARC |
| `game/types.py` | Shared ARC types: `GameAction`, `GameState`, `FrameData` |
| `harnesses/agentic/prompt.py` | What the baseline player is told, the same for both drivers |
| `agents/base.py` | One agent session: start, turn, record every model call (`agents/recorder.py`) |
| `agents/launch.py` | One Docker container per run |

## Data Flow

1. `env.reset()` → ARC toolkit RESET → local service `/api/cmd/RESET` → PuzzleScript service loads `puzzlescript_interface/games/<game-id>/script.txt` internally
2. `env.step(action)` → ARC toolkit ACTION → local service `/api/cmd/ACTION...` → FastAPI adapter forwards the action to the PuzzleScript runtime and returns `FrameData`
3. `FrameData.frame` is a `list[list[list[int]]]`. Local PuzzleScript globally defaults to `visible-cell-v1`: one ID per rendered tile texture, values 0–65535. Identical visible pixels share an ID even when hidden objects differ. Official ARC retains its own 0–15 contract. `PUZZLESCRIPT_GRID_ENCODING=visible-cell-hex-v2` explicitly enables the legacy 2×2 hexadecimal encoding; never select encoding by game title.
4. `FrameData.legend` is populated by the local adapter from the runtime (`intToName`: tile ID → name); official ARC does not send it, so code must not require it

## Server REST API (internal behavior)

The real request/response shapes used by `puzzlescript_interface/api/client.py`:

```
GET  /health
POST /init     body: { gameName: "ps_sokoban_basic-v1" } OR { gameSource: "<raw text>" }, optional levelIndex (raw, from 0) or level (playable, from 1)
POST /action   body: { sessionId, action: "ACTION1"|"ACTION2"|...|"RESET" }
POST /snapshot body: { sessionId }               -> { snapshotId }
POST /restore  body: { sessionId, snapshotId }
GET  /observe  query: ?sessionId=...
POST /session/close body: { sessionId }         -> { closed }
```

`gameSource` is refused unless `PUZZLESCRIPT_ALLOW_GAME_SOURCE=1`. Game history (`puzzlescript_interface/.runtime/game_history.jsonl`) is written only with `PUZZLESCRIPT_GAME_HISTORY=1`. Idle sessions are dropped after `PUZZLESCRIPT_SESSION_TTL_HOURS` (default 6).

Actions map to: `ACTION1`=Up, `ACTION2`=Down, `ACTION3`=Left, `ACTION4`=Right, `ACTION5`=Space/Action, `ACTION7`=Undo. `ACTION6` is not supported by the ARC-compatible adapter.

### ARC-compatible adapter endpoints

For ARC-AGI-3-style agents, use the dedicated FastAPI service `puzzlescript_interface/api/app.py` via `puzzlescript_interface/api/main.py` (default port `8000`), which forwards requests to the PuzzleScript runtime in `puzzlescript_interface/runtime/server.js`.

Proxy routes:

```
GET  /api/games
GET  /api/games/{game_id}
POST /api/scorecard/open
GET  /api/scorecard/{card_id}
POST /api/scorecard/close
POST /api/cmd/RESET      body: { game_id, card_id } OR { game_id, card_id, guid }, optional level_index or level
POST /api/cmd/ACTION1..5 body: { game_id, guid }
POST /api/cmd/ACTION7    body: { game_id, guid }
POST /api/state/save     body: { game_id, guid }               -> { snapshot_id }
POST /api/state/restore  body: { game_id, guid, snapshot_id }
```

A RESET with a `guid` returns to the session's start level; asking it for another `level`/`level_index` is a 400 (open a new session instead).

The public ARC surface returns ARC fields (`frame`, `state`, `levels_completed`, `game_id`, `win_levels`, `guid`, `available_actions`, `action_input`) plus the local extras `legend`, `projection` and, when rendered, `rendered_frame`.

## Tests

`npm test` runs `uv run pytest -q` (testpaths `tests` and `harnesses`) and the offline Node runtime tests (`observation-contract`, `projection`, `level-start`, `runtime-sessions`; in-process, ephemeral ports, temporary runtime dir); `npm run test:web` runs the SPA's vitest. `tests/puzzlescript_interface/server-api.test.js` is run by hand: it spawns a runtime on the fixed port 3100 (`PUZZLESCRIPT_TEST_PORT` overrides), which can clash with a running stack. The old website's Node tests are in `archive/website/tests/`.

## Coding Guidelines

- State assumptions before implementing; surface tradeoffs rather than picking silently
- Minimum code that solves the problem — no speculative abstractions
- Touch only what the task requires; do not refactor adjacent code
- Respect existing naming and architectural patterns exactly

## Current workbench

`npm run workbench` starts or reuses the local services and serves the SPA (`website/app/`) on port 5173 (any hostname, e.g. Tailscale). Sections: Results (home, `/`), Runs, Launch, Run detail, Compare, Pinned, Benchmarks, Diary, Board, Prompt build, Tools. Every launch goes through `POST /api/workbench/runs` (`harnesses: [{id, options}]` and `agents: [ids]`; harness list from `GET /api/workbench/harnesses`, agent list from `GET /api/workbench/agents`) → `python -m agents.launch --harness ... --agent ...`. `workbench/catalog.py` discovers existing output paths without moving them; Docker process status and worker heartbeats are distinct from recorded solver success. `workbench/experiment_job.py` runs bounded subprocess batches with persistent manifests and exact ownership for stops. Never restart shared game services as part of a website refresh. See `docs/architecture/workbench.md`.

## Diary

At the end of a substantial work session (new results, decisions, experiments or a feature), add or update one entry in `docs/diary/` (`YYYY-MM-DD-<slug>.md`, sections `## Did`, `## Found`, `## Decided`, `## Next`), following `docs/diary/README.md`. Keep it terse and factual, cite commits, docs and runs, and register any new thread in the README's thread table. Runs started that day are linked automatically by `workbench/diary.py`.

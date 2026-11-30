# Workbench

The workbench is one React single-page app (`website/app/`) served by Vite and one FastAPI backend
(`workbench/`, `workbench.app:app`). The SPA talks only to FastAPI, under `/api/workbench/*` and
`/api/optimal-path/*`, through the Vite proxy. Every run is launched as `python -m agents.launch`
(one Docker container per run, see `agents/README.md`) by a detached batch worker
(`workbench.experiment_job`). Code and pages no longer used are in `archive/`.

## Starting it

`npm run workbench` (`scripts/start-workbench.ps1`) checks, in a loop every five seconds:

- the PuzzleScript runtime (3543) and ARC service (8000): Docker backend (`scripts/backend.ps1 up`,
  started once; an explicit Docker stop is respected), or host processes with `-LocalBackend`;
- the Workbench API (`python -m workbench.main`, 127.0.0.1:8010, `WORKBENCH_API_PORT`);
- the website on 127.0.0.1:5173 (`WORKBENCH_WEB_PORT`): a production build served by `vite preview`
  and rebuilt by `vite build --watch` (reload the page to pick it up); `WORKBENCH_WEB_DEV=1` serves
  the slower Vite dev server with hot reload instead;
- that the website reaches the API, and the Tailscale URL when Tailscale reports this machine's DNS name.

Healthy processes already listening are reused (also an API whose command line Windows hides, when
its health response identifies it); an unknown process on a port is refused, never killed. Closing
the terminal stops only the processes that launcher started. `scripts/start-website-monitor.ps1`
keeps the launcher running and restarts it when it exits (`-AllowedHosts` adds host names, below).
Never restart the shared game services as part of a website refresh.

Adam opens the SPA from this machine and from his other devices over Tailscale (`tailscale serve`
in front of the 127.0.0.1 server). `website/app/vite.config.ts` listens on 127.0.0.1 unless
`WORKBENCH_HOST` says otherwise, accepts the host names in `WORKBENCH_ALLOWED_HOSTS` (plus their short
names, localhost and IP addresses; any host name when unset), and proxies `/api` to the API with
`changeOrigin` (the API sees `Host: 127.0.0.1:8010`). `start-workbench.ps1` gives Vite and the API the
same list: the configured names plus the detected Tailscale DNS name. The runtime port is
`PUZZLESCRIPT_RUNTIME_PORT`, else `PORT`, else 3543.

## SPA pages (`website/app/src/main.tsx`)

| Path | Page |
|---|---|
| `/` | Results: games × (agent, model) matrix of best levels solved (`GET /results/matrix`) |
| `/runs`, `/runs/<run id>` | Runs (live catalog, batches, stop/pause/resume/dismiss/archive) and one run's detail: Baseline/planner record, AVO campaign console, Harness² levels and coach sessions |
| `/launch` | Launch: harness cards with their options × agents × models × efforts × games |
| `/compare` | Compare finished runs |
| `/prompt-build` | One recorded session as the conversation the model saw |
| `/pinned` | Pinned moments of runs |
| `/benchmarks`, `/benchmarks/<game>` | Game metadata, tags, tiers, solve rates, manual play, reviewed rules |
| `/board`, `/board/new`, `/board/<slug>`, `/board/present` | Research board cards |
| `/diary`, `/diary/new`, `/diary/<slug>`, `/diary/<slug>/edit`, `/diary/present` | `docs/diary/` entries |
| `/tools`, `/tools/notes`, `/tools/papers`, `/tools/optimal-path` | Notes, paper investigation, BFS optimal paths |

## API routes (`/api/workbench`)

| Area | Routes (module) |
|---|---|
| Catalog | `GET /catalog`, `GET /comparison?job=`, `POST /runs/archive` (`experiments.py`, `catalog.py`, `comparisons.py`) |
| Launch | `GET /harnesses`, `GET /agents`, `GET /model-catalog`, `POST /runs/preview`, `POST /runs` (`experiments.py`, `runs.py`, `agent_catalog.py`, `model_catalog.py`) |
| Batches | `POST /experiments/{stop,stop-run,pause,dismiss,resume,resume-run}`, `GET /experiments/log`, `POST /runs/resume` (`experiments.py`, `runs.py`) |
| One run | `GET /record`, `/record/{timeline,usage,file,notes_history,notes_history/turn,agent_files,agent_files/version}`, `/harness2/session`, `/submission[/file,/download]` (`record_routes.py`, `submissions.py`) |
| Model calls | `GET /record/calls[/folders,/one,/file]`, `/prompt-builds[/one]` (`calls_routes.py`, `prompt_build.py`) |
| AVO console | `GET /avo/{runs,run,frame,logs,artifacts,artifact}` (`avo_console.py`) |
| Results, benchmarks | `GET /results/matrix`; `GET /benchmarks[/{game}][/{game}/thumbnail.png]`, `PATCH /benchmarks/{game}`, `PUT /benchmarks/{game}/rules`, `POST /benchmarks/{game}/play`, `POST /benchmarks/play/{session}/{action}`, `DELETE /benchmarks/play/{session}` (`results.py`, `benchmarks.py`) |
| Writing | `GET/POST /notes`, `POST /pseudocode`, `GET/PUT/PATCH /board…`, `GET /diary…`, `PUT /diary/{slug}`, `GET/POST/PATCH/DELETE /pins` (`avo_console.py`, `board.py`, `diary.py`, `pins.py`) |
| Papers | `/paper-investigation/papers…` (import by URL, PDF upload, annotations, questions), `POST /paper-investigation/ask` (`app.py`, `paper_library.py`, `paper_investigation.py`) |
| Other | `GET /health`, `GET /games` (the ARC service's game list), `GET /codex/status` (`app.py`) |

`POST /experiments` and `POST /experiments/preview` (the pre-revamp launcher: `avo.docker.launch`,
host-side `harnesses.agentic.run`) answer 410 Gone; `plan_runs`/`ExperimentRequest` remain only to
read and test old manifests. `/api/optimal-path/*` is the BFS solver tool (`experiement/bfs_solver/web_api.py`).

## Launch flow

1. The Launch page reads `GET /harnesses` and `GET /agents` and previews the matrix with
   `POST /runs/preview` (starts nothing).
2. `POST /runs` writes `output/workbench/<stamp>[-label]-<id>/job.json` (config, one row per run
   with its `agents.launch` command and `output` = `run-NNNN`) and detaches
   `python -m workbench.experiment_job <job dir>`.
3. The worker runs at most `parallel` children at once, writes `job.json` every second with a
   `heartbeat`, and records each child's status and exit code. When Docker first reports a child's
   container (`ps-agent-<12 hex>`, mounted at `/results` on the run folder) the worker records its
   name in the row (`container`). API restarts leave workers and their children running.
4. Each run owns its wall budget (`max_wall_seconds`, 0 = unlimited) inside `agents.launch`; the
   worker only backstops a child that outlives it by the 600 s report grace. Older batches with
   `max_hours` keep their shared batch cutoff.

## Catalog

`workbench/catalog.py` discovers runs under `output/`, `avo/output/` and
`studies/codex_agent/output/` without moving them (copied controllers, workspaces, candidate
traces, frames and links are pruned). A run's identity comes from `run_spec.json` first (v3; v1/v2
and legacy configs are read through `harnesses.registry.current_names`). Status sources are kept
apart: a fresh worker heartbeat (< 20 s) confirms what the worker recorded; Docker (`docker ps` +
`/results` mounts of `ps-agent-*` and legacy `avo-isolated-*` containers) confirms a run is running;
a final artifact (`result.json`, `evolution_summary.json`) confirms its result. Old files saying
`running` prove nothing: such runs are `unconfirmed`.

`GET /catalog` is stale-while-revalidate: callers get the last snapshot at once while one
background rebuild (filesystem walk + Docker probe) refreshes it after 2 s; a launch, stop or
resume clears it. Results, benchmarks, the diary run index and comparisons reuse that scan through
`catalog.recent_snapshot` (a copy up to 15–60 s old is served at once and rebuilt in the background
without Docker; a copy older than two minutes, e.g. after a night, is rebuilt first).
NaN or infinite numbers recorded by a run become `null` instead of breaking the listing.

Archiving (`POST /runs/archive`) only records run ids in `output/workbench/archived.json`; the
id must name an existing run (a deleted one may still be un-archived).

## Stopping, pausing and resuming

- `POST /experiments/stop?job=` on an active batch writes `stop.request`; the worker removes its
  children's containers (which lets each launcher clean up its credentials) and marks them
  cancelled. If the worker's heartbeat is stale nothing would read the request, so the API removes
  the batch's own containers itself (checking each `docker rm`), marks the batch and its active runs
  `cancelled` in `job.json` (resumable as a batch; a container it could not remove leaves its run
  `unconfirmed` with the error) and returns `worker_alive: false`, `containers_removed`, `failed`.
  A finished batch answers 409.
- `POST /experiments/stop-run?job=&run=run-NNNN` stops one run; the rest of the batch goes on.
- `POST /experiments/pause` asks the worker to stop its children as `paused` (resumable). With a
  stale heartbeat the request is still written (a worker whose manifest write is blocked is alive
  and acts on it) and the answer says `worker_alive: false` with a warning: if nothing pauses, use Stop.
- Only a container the run owns is ever removed: the name the worker recorded in `job.json`, or the
  `ps-agent-*` container Docker reports with that run folder mounted. `launcher.json` sits in the
  agent-writable run folder and is never trusted for this.
- A child that cannot be stopped in time is marked `unconfirmed` with the error; the batch goes on.
- `POST /runs/resume {run_id}` follows the harness's `restart`: **avo** (`resume`) copies the saved
  campaign into a new batch and continues it with `--resume`; **agentic** and **planner**
  (`continue`) start a new directory with `--continue-from <parent>`. The source gets a
  `recovery.json` (`resumed_as`), so it is not offered again. Runs still active in their batch or
  running in Docker (409), already resumed, solved/finalized, needs-assistance, legacy-Enqueue and
  legacy-agent runs are refused. **harness2** declares `resume` but has no artifact subfolder, so
  this path refuses it (400). `POST /experiments/resume?job=` resumes a whole paused, cancelled or
  failed batch; `/experiments/resume-run?run=` is an alias of the single-run path.
- `POST /experiments/dismiss` hides an inactive resumable batch from Runs (metadata in `job.json`;
  nothing is deleted).

## Security

The API listens on 127.0.0.1 only. There is no login, so the browser flow over Tailscale keeps
working; instead `workbench/security.py` checks:

- Every request's `Host` must be a trusted host (the list below), reads included. Through the Vite
  proxy it is always 127.0.0.1:8010, and local scripts use 127.0.0.1, so this refuses a browser page
  that reaches port 8010 through DNS rebinding. It does not contain an agent container: a container
  can reach `host.docker.internal:8010` and send `Host: 127.0.0.1:8010` and no Origin, so its reads
  and changes pass; only `WORKBENCH_TOKEN` stops its changes.

Every POST/PUT/PATCH/DELETE also passes:

- `Sec-Fetch-Site: cross-site` is refused (403).
- An `Origin` header must name a trusted host: localhost, 127.0.0.1, ::1, this machine's host name,
  a Tailscale address (100.64.0.0/10, fd7a:115c:a1e0::/48), or a name in `WORKBENCH_ALLOWED_HOSTS`
  (comma-separated; a listed name's first label, its MagicDNS short name, counts too; without it the
  DNS name `tailscale status` reports for this machine is asked, off the event loop, and again a
  minute later if Tailscale was down). Ports are ignored. Origin, not Host, identifies the page behind
  the proxy. Requests without `Origin` (curl, scripts) pass.
  `start-workbench.ps1` passes the detected Tailscale DNS name plus any configured names to the API.
- A request body must be `application/json` (415 otherwise); the PDF upload takes
  `application/pdf` or `application/octet-stream` and is capped at 50 MB while reading.
- Optional: with `WORKBENCH_TOKEN` set, every change also needs the header `X-Workbench-Token`
  (off by default; the SPA does not send it yet).

Opening the SPA under a host name not covered above makes every change fail with 403 and a message
naming the origin; add that name to `WORKBENCH_ALLOWED_HOSTS`.

Other safeguards: run paths are resolved inside the artifact roots and never through links; saved
commands and outputs are not exposed by the catalog; model-request bodies stay on disk (the AVO
`requests` log stream returns metadata only); paper imports resolve the host and refuse private,
loopback, link-local and tailnet addresses, at every redirect, and connect only to the address they
checked (no proxy); the paper copilot
(`POST /paper-investigation/ask`) runs Codex on the host with a read-only sandbox, every approval
denied, and web search, browser, apps, plugins and memories switched off (`agents.codex.DISABLED_CONFIG`).
The benchmark detail route returns reviewed rules and per-level solution lengths, never game source.

On shutdown the API closes the AVO replay Node worker and open manual-play scorecards; the paper
library folder is created on first use, not on import.

## Run API (revamp contract §4)

All routes are under `/api/workbench`; the contract is `docs/architecture/revamp-contract.md`.
Names since 28 Nov 2026: a **harness** (`harnesses/<id>/`: `agentic`, `planner`, `avo`, `harness2`)
is the method around the game, formerly "framework"; an **agent** (`agents/`: codex, claude-code,
opencode, opencode-lean, antigravity, bare, lean-loop) is the loop or CLI that runs it, formerly
"harness". Old run specs, batch rows and saved commands are read through
`harnesses.registry.current_names` and `current_command` (old ids `baseline` → `agentic`,
`oc_planner` → `planner`).

- `GET /agents[?catalogs=false]` → `{agents:[{id, label, providers, models:[{id,label,...}], efforts,
  ready, missing, ...}]}` for every agent (`workbench/agent_catalog.py`). Codex/Claude/Antigravity
  model lists are static; opencode and bare list the public OpenRouter/NanoGPT catalogs
  (`catalogs=false` skips that fetch). `agents.registry` is imported lazily and may override
  labels/models; when it cannot be imported every entry reports `missing: ["agents package", ...]`.
  Readiness checks only that credentials exist (`.env`/environment key names, `~/.codex/auth.json`),
  the Docker image `puzzlescript-agents:local` and the volume `puzzlescript-agy-home`. Values are
  never returned.
- `GET /harnesses` → `{harnesses:[{id, label, description, options:[{name, flag, kind, default,
  help, choices, minimum, maximum}], optimizer, artifact, restart}]}` from `harnesses/registry.py`.
  The Launch page builds its harness cards and option editors from it; picking several values of
  a choice/bool option launches one matched run per value.
- `POST /runs/preview` and `POST /runs` take a RunRequest: `{harnesses:[{id, options}], agents[],
  models[], optimizer_model?, optimizer_effort?, efforts[], games[], repeats, parallel,
  max_wall_seconds, provider?, label?, backend_url?}`. The same harness may appear twice with
  different options (e.g. agentic with two drivers). The matrix is games × harnesses ×
  (agent, model) × efforts × repeats (at most 120 runs). (agent, model) pairs whose provider does
  not match are skipped with a warning; a model no selected agent runs is an error. Options are
  checked against the harness's `Option` list; `optimizer_model`/`optimizer_effort` are rejected
  when explicitly set without a harness that has an optimizer, and omitted from commands of
  harnesses without one. `provider` (upstream host pin) is accepted only for the opencode,
  opencode-lean, bare and lean-loop agents with OpenRouter or NanoGPT models. Preview returns
  `{runs:[{harness, options, variant, agent, model, game_id, command, ...}], warnings, count,
  parallel}` and starts nothing; launch returns `{job_id, count, warnings}` and detaches one
  `workbench.experiment_job` worker. Rows sharing game/agent/model/effort/repeat share a
  `match_id`, so variants compare within one launch.
- Backend URL: one setting, `backend_url` or `WORKBENCH_BACKEND_URL`, default
  `http://host.docker.internal:8000` (every agent runs in Docker). `ps_enqueue-v1` is routed to
  port 8001 on a local host because only the dedicated runtime (`scripts/start-enqueue-backend.ps1`,
  runtime 3544 with `PUZZLESCRIPT_METHOD=ondemand`, ARC 8001) runs that engine.
- `POST /runs/resume {run_id}` → `{job_id, run_id, ...}`, as described under resuming above.
  Settings come from `run_spec.json`, else the legacy config.
- Catalog rows add `harness`, `variant`, `options`, `max_wall_seconds`, `agent` (legacy
  `tools`→`bare`, `raw`→`bare-raw (legacy)`, `opencode`→`opencode (legacy)`), `effort`,
  `optimizer_effort`, `provider`, `spec_source`, `continued_from`, `resumable`, `can_continue`,
  `can_stop`, `job_run`. The results matrix filters by `variant`. `/record` adds `run_spec`,
  `normalized`, `agent_events` (`{total, invalid_lines, truncated, events}`, tail of
  `agent_events.jsonl`, `events_limit` default 500), `prompts` and `has_calls`; otherwise
  `agent_events` is null and legacy files are listed. `/record/usage` sums every recorded model call
  in one convention whatever the API dialect (`run_tokens.call_usage`: input includes cache hits,
  output includes reasoning).
- `/avo/*`, `POST /notes`, `POST /pseudocode` (`workbench/avo_console.py`) keep the shapes and
  `{error}` bodies of the former Vite middleware. Live frames without a stored PNG are replayed by
  one persistent Node worker (`workbench/avo_replay_worker.cjs`) from saved evidence only. AVO logs
  fall back to `agent_events.jsonl` when an analysis directory has no `conversation.jsonl`; a log
  stream is parsed once and cached until one of its files changes.

## AVO campaigns

AVO evolves a solver through a sequential candidate lineage; fitness is the fresh solver's levels
from `lineage.json` evaluations, never research progress. `GET /submission?run=` reads the best
completed evaluation (maximum fresh fitness, first on ties): `solver.py` with its helper files
(downloaded as `solver/` in a ZIP) and the outer optimizer's final `world_model.md`, which does not
contribute to fitness. A PuzzleScript 5xx, connection failure or timeout stops a campaign with
`error.json` status `needs_assistance`; such a run cannot be resumed into the same lineage.
Matched world-model comparisons (`pair_id`, `GET /comparison`) exist only in batches saved by the
retired launcher and stay readable.

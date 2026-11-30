# PuzzleScript Interface

`puzzlescript_interface/` contains the local PuzzleScript workflow used by the root README:

- `runtime/` contains the Node.js PuzzleScript runtime.
- `api/` contains the ARC-compatible Python service.
- `games/` contains PuzzleScript game folders in the `name/script.txt` layout.

## Run Locally

The shared backend runs in Docker (`npm run local`, i.e. `scripts/backend.ps1 up`; runtime on
`127.0.0.1:3543`, ARC service on port 8000). `up` never rebuilds or recreates running containers and
warns when the images are older than the code; `scripts/backend.ps1 rebuild` applies code changes and
drops every open game (see State below).

To run both on the host instead, from the repository root:

```bash
npm start                                         # scripts/start-owned-processes.ps1: the runtime
uv run python -m puzzlescript_interface.api.main  # the ARC-compatible service
```

Agents are launched with `uv run python -m agents.launch ... --backend-url http://host.docker.internal:8000`
(see `agents/README.md`); `uv run python scripts/check-backend.py` checks a service without any model call.

### Settings

Runtime (Node):

- `PUZZLESCRIPT_RUNTIME_PORT` (falls back to `PORT`, default 3543) and `PUZZLESCRIPT_RUNTIME_HOST`
  (default `127.0.0.1`; the Docker image sets `0.0.0.0` inside the container).
- `PUZZLESCRIPT_RENDER_SCALE`: integer pixels per sprite pixel in `rendered_frame`, default 28 (a host-run
  runtime used 9 before 29 Nov 2026; set 9 to reproduce those images).
- `PUZZLESCRIPT_GAME_HISTORY=1`: append every init/action to `game_history.jsonl` under
  `PUZZLESCRIPT_RUNTIME_DIR` (default the ignored `puzzlescript_interface/.runtime/`). Off by default.
- `PUZZLESCRIPT_CONSOLE_BOARD=1`: print each board to the console (debugging).
- `PUZZLESCRIPT_SESSION_TTL_HOURS` (default 24; 0 turns it off): sessions idle that long are freed.
- `PUZZLESCRIPT_ALLOW_GAME_SOURCE=1`: let `/init` take a raw `gameSource` script. Off by default; only
  catalog game names (`[A-Za-z0-9_.-]+`, resolved inside `games/`) are accepted.

ARC service (Python): `ARC_PROXY_PORT` (default 8000), `ARC_PROXY_HOST` (default `0.0.0.0`; the service
has no authentication), `PUZZLESCRIPT_SERVER_URL`, `PUZZLESCRIPT_ONLY_GAME_ID`. Games the installed engine
cannot run are left out of the catalog (`KNOWN_BROKEN_GAMES` in `api/catalog.py`).

### State

All state is in memory: runtime sessions and their snapshots, the ARC service's guid bindings and
scorecards. Restarting or recreating either container loses all of it, and open runs fail with
"Session guid not found". Closing a scorecard frees its sessions in the runtime; `ArcadeEnv.close()`
closes the scorecard it opened. Sessions idle for `PUZZLESCRIPT_SESSION_TTL_HOURS` (24 h) are freed;
the next command on such a guid gets a 404 that says so, and the guid is forgotten. Closed scorecards
stay readable until the service restarts.

A command whose answer is lost after the runtime applied it (all retries failed) is not lost for the
game: repeating it with the same `seq` returns the stored answer. Sending a *different* command next
gets a 409 on every later command of that guid, because the client no longer knows the game state;
start a new session (RESET without a guid). The ARC service only sends `X-Action-Seq` when the runtime
behind it understands `seq`, so clients never retry through to a runtime that would act twice.

### RESET, levels and actions

- `RESET` without a `guid` opens a new session. `level` (1-based, playable levels only) or `level_index`
  (raw index, message screens count) picks the start; a raw index with no playable level at or after it
  is a 400.
- `RESET` with a `guid` returns to the level the session started on. It replays that level's map from
  scratch (the engine's checkpoints and `norestart` are not used, by design: observations stay comparable
  with earlier runs). A `level`/`level_index` that differs from the session's start is a 400.
- After the final `WIN`, only `RESET` reaches the engine; other actions return the final board.
- An `AGAIN` chain is cut after 50 ticks; the response then carries `again_truncated: true`.
- Actions and guid RESETs may carry `seq`, the number of commands already applied on that guid. The
  response header `X-Action-Seq` gives the new count. Repeating the last `seq` with the same command
  returns the stored response without acting again, so a timed-out command can be retried; any other
  mismatch is a 409. `ArcadeEnv` does this automatically against a service that sends the header.
  The ARC service uses the same scheme towards the runtime (`/action` with `seq`).
- Scorecards keep the best `levels_completed` of each run and a run stays completed after a later RESET.

Runtime routes (internal): `GET /health`, `POST /init`, `POST /action`, `GET /observe`, `POST /snapshot`,
`POST /restore`, `POST /session/close`. `/init`, `/action`, `/restore` take `renderedFrame: false`
(`/observe`: `?renderedFrame=0`) to skip the PNG.

## Observation contract

Every game, including arbitrary submitted source, defaults to `visible-cell-v1`: one integer cell per
visible tile. IDs are assigned to the final rendered RGBA pixels, using the same
compositor and camera as the PNG. Identical textures share an ID even when hidden
engine objects differ. Visibly different textures remain distinct, including
wall variants and visible overlays; no object names or semantic wall categories
are used. IDs are stable within the session, including RESET/Undo, and range from
0 to 65,535, allocated only as textures appear. `projection.patterns` contains only textures already observed.
`max_combinations: 65536` declares this extended, nonstandard ARC range. Overflow
fails explicitly instead of merging visibly different tiles.

This replaces the title-dependent defaults, including `object-cell-v1`, which exposed
invisible state distinctions. Start fresh experiments with the new encoding;
do not replay old object-grid observations as if they were texture observations.
Existing sessions/services are not automatically restarted. Historical results
remain evidence for the older object representation, not the new one.

Validation: 145 selected maps, 52 recorded solutions, and additional probes;
largest observed session dictionary: 38 textures. This is not exhaustive coverage.
Reproduce with `node output/game-selection-20/verify-visible-128.cjs`.
The rendered Enqueue comparison and audit are in
`output/game-selection-20/visible-texture-grid/`.

There are no game-title exceptions. To explicitly select the legacy visual hex
encoding, set `PUZZLESCRIPT_GRID_ENCODING=visible-cell-hex-v2` before starting Node.
The default is `PUZZLESCRIPT_GRID_ENCODING=visible-cell-v1`; unknown modes fail at startup.
Both encodings
use visible pixels; the numbered grid still provides tile segmentation and exact
texture matching, so it is not equivalent to an image-only observation.

The `visible-cell-hex-v2` projection represents each visible tile with a 2×2 block
`[[a, b], [c, d]]` of integers from 0 to 15. Its opaque pattern ID is
`4096*a + 256*b + 16*c + d`. Grid dimensions are twice the visible board dimensions.
`projection.patterns` maps these IDs to full RGBA sprite pixels; IDs carry no object
names or game rules. This preserves up to 65,536 distinct rendered tile patterns
per session without merging them into the same value. Exceeding that limit fails
explicitly. The PNG and encoded grid use the same native flickscreen/zoomscreen
viewport. `projection.board_shape` gives the visible tile rows and columns.

Message levels are skipped without consuming a gameplay action. This includes
introductory and between-level text; agents must infer mechanics from gameplay.
Completing the final playable map reports `WIN` and all playable levels completed,
including when the source ends with a message screen.

For the full installed catalog audit, run `node scripts/audit_visible_textures.cjs`.
Results are written to `output/global-visible-texture-audit/`. It checks each map
and bounded action probes, not every reachable state. Malformed source levels and
worker timeouts are reported as failures, never silently counted as supported.
The 2026-09-09 audit passed 188 of 193 installed games, checking 1,596 maps and
10,313 frames; Snakehole reached 668 textures. See `report.md` in that output
directory for the five remaining engine/source/timeout failures. These counts
are an audit snapshot, not a guarantee for future game sources or unvisited states.
Existing running Node processes must be restarted separately to load changes.

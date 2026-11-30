# Direct player (harness `agentic`, shown as Baseline)

One agent plays one game episode, with no outer method. `driver` sets who drives the game:

- `controller` (`run.py`, `turn_based.py`, `session.py`): one persistent agent session; every turn
  we send one observation (status, available actions, integer grid in text) and the agent submits
  one action with `act`. The current picture is `frame.png` in its working folder; it is not
  attached to the message (it would stay in the conversation every turn), the agent opens it with
  its own tools when it wants to.
- `agent` (`agentic.py`): one session with one working folder that persists for the whole run; the
  agent plays through `do` (`python game.py do ACTION`) as often as it likes, answered by a small
  server in the player process that owns the game session and the action budget.

The ARC environment decides whether the game is solved.

The session runs over any agent from `agents/` (`codex`, `claude-code`, `opencode`,
`opencode-lean`, `antigravity`, `bare`, `lean-loop`), always inside one Docker container per run.
Launch it with the host launcher, never directly on the host:

```powershell
uv run python -m agents.launch --harness agentic --agent claude-code `
  --model claude-haiku-5-5 --effort low --game-id ps_modality-v1 `
  --backend-url http://host.docker.internal:8000 --max-steps 50
```

Inside the container `agents.entry` runs `harnesses.agentic.run` (controller) or
`harnesses.agentic.agentic` (agent) with the arguments `harness.py` builds from the run spec.
Without `--output-dir` the run goes to `output/agentic/<run>`. See `agents/README.md` for agents,
credentials and limits.

The model-facing prompt omits the game ID/title and does not explain what the
opaque `ACTION1`, `ACTION2`, ... controls do. The agent works in a temporary
directory outside the results tree.

## Isolation

What keeps the agent to playing through `act`/`do` is the prompt, not the sandbox. The scripts
behind those tools (`act.py`, `game.py`) live outside the agent's folder, but the agent runs in the
same container, as the same user and on the same network as the player process and the game
service: its shell could write requests into the game's folder (the `game.py` exchange is plain
files, without authentication) or open its own scorecard on the game service and play any level
there without spending its budget. It can also read the run folder (`/results`), whose
`transitions.jsonl`, `frames/` and `withheld_move.json` hold every grid and picture so far, the
unseen next level's among them. The system prompt says to learn the game only by playing it and
not to search the machine or the network for its files. Separating the agent from the game service
(another user, container or network, an authenticated exchange) is an open design decision.

## Options

`--max-steps` (default 200) and `--stop-after-levels` (default 0, play on); `--start-level k`
opens the game at level k and `--stop-after-levels` counts from it (`one_level` = stop after 1).

- Both drivers get the same prompt, word for word (`prompt.py`, since 2 Nov 2026): the same system
  prompt, the same observation text (status, available actions with `RESET` among them, grid), the
  same first message and the same final world-model report. Only one line differs: how a move is
  sent, `act` once per turn for the controller, `do` as often as it likes for the agent. Agents that
  take tools (OpenCode, lean-loop) get these as real tools that run the same scripts (`act.py`,
  `game.py`); the other agents run the scripts through their shell. Before 2 Nov the two
  prompts differed (reset, image path, notes, scripts, world model, solver).
- The controller keeps one conversation per game and deletes nothing between turns; after every
  turn `notes/` is mirrored to the run's `workspace/notes/`. `memento` (controller only) starts a
  fresh session every turn instead. `hide_budget` keeps the number of actions from the player.
- `world_model.md`, when the agent writes one, is copied to `world_model_snapshots/` every 100
  game actions, after each completed level (`a0100.md`, …, `level-<k>-a<NNNN>.md`) and at the end
  (`final.md`). Nobody asks for it during play; at the end, with the game closed, the agent gets one
  report turn (up to 600 s) to write it, saved as the run's `world_model.md`.
- `--max-wall-seconds` (0 = unlimited): the controller stops between turns, and a turn cut at the
  deadline ends the run as `wall_budget_exhausted` (not as an error); the report turn then still
  gets its own time.

With `--driver agent` (`agentic.py`) these apply too:

- `--start FOLDER`: a start folder under `studies/<study>/start/` (e.g. `studies/thursday/start/rules`)
  copied into the run as `start/` before the container starts, without `.env*`, `.git`, `.venv`,
  `node_modules` and caches; the agent's folder begins with exactly those files (an `AGENTS.md`
  there reaches OpenCode as instructions).
- `--stop-after-levels N`: the game ends once N levels are completed. The move that completes
  level N prints only `LEVEL COMPLETED (N/M). Level target reached; the game is over.`; the next
  level is never printed or saved to `frame.png`. That move's record (whose after-frame is the next
  level) is kept in `withheld_move.json` from the moment it is played and appended to
  `transitions.jsonl` after the report turn (the controller does the same). A run killed in between
  keeps the file.
- `--max-turns` (default `max(40, max_steps // 5)`): agent turns before the run ends as
  `turn_budget_exhausted`. When the agent ends a turn with actions left it is told to continue;
  two turns in a row without an action end the run as `agent_idle`.

A provider failure of a turn is followed by another turn ("The last reply failed; continue …");
an error that ends the conversation itself (NanoGPT's "Invalid request parameters" for a full
context) continues in a fresh session in the same folder. A failed turn is not counted as idle, but three
failed turns in a row without a game move (whether or not they did other work) end the run with an error;
`result.json` lists the failed turns under `failed_turns`. A run that ends in an error exits with a
non-zero code; one that fails before it can write `result.json` writes `error.json`.

Recording a move (transitions, pictures, snapshots, the notes mirror) is best effort with the agent
driver: a failure there goes to `harness_errors.log` and the player still gets the observation of a
move that was played and counted. `game.py` gives up after 900 s without an answer.

## Artifacts

`run_spec.json` (launcher), `run_config.json`, `transitions.jsonl` (every
before/action/after transition), `frames/`, `result.json`, `world_model.md` and
`world_model_snapshots/` (when the agent wrote one), `agent_files/` (every file the player wrote,
version by version; files over 2 MB are listed, not copied), `workspace/` (the folder at the end, or
the mirrored notes), `agent_events.jsonl` (normalized agent events, schema `agent-event-v1`),
`raw/turn-<n>.jsonl` (raw CLI stdout per turn), `calls/` (every model request, when the agent routes
them), `session.json`, `system_prompt.txt`; the controller also writes `transcript.jsonl` (prompts,
parsed replies, results), `turns.jsonl`, `notes_history/` and `isolation_manifest.json`.

With the controller an unusable reply gets a correction turn on the same frame, counted against the
decision budget but not the action budget.

## Continuation

`agents.launch --harness agentic --continue-from PARENT_RUN ...` starts a separate run in a fresh
output directory. Keep the same agent, model, effort, provider, game and start level (and with the
controller notes and memento); a parent that won or reached its level target is refused.

- Controller, default: after an unsolved parent exhausted its action budget or failed after
  recorded actions. The runner replays and verifies every prior transition, carries over note files
  (into `notes/`) and the action/observation history (each observation once), then allows
  `--max-steps` additional actions in a new conversation; report the two results separately.
- `carry_moves` (both drivers; the only way to continue an agent-driven run): the same board, files
  and move count in a new conversation; `--max-steps` stays the whole game's.
- `restore_context` (controller): carry on the parent's recorded conversation itself.

`run_config.json` records the parent under `continuation_from` as the run spec names it on the host.

## Batches

`uv run python -m harnesses.agentic.batch` runs a bounded matrix, one
`agents.launch` container per child run (`--agent`, repeated `--model`,
`--effort`; the player always gets a `notes/` folder). A cancelled batch removes each running
child's container: the `ps-agent-*` container Docker shows with that run's folder mounted at `/results`
(not the name in `launcher.json`, which the agent could rewrite). The maintained browser launcher is the workbench.

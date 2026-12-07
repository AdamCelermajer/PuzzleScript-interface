# Agents and the agents container

A run is one harness (from `harnesses/`: `agentic`, `planner`, `avo`, `harness2`) run by one
agent: the swappable coding CLI or in-process loop listed here. Every run is **one plain Docker
container** started by `python -m agents.launch`. Inside it, each agent role (direct player,
AVO optimizer, AVO player) is one persistent session of one agent:

| id | how a turn runs | resume | system prompt | images | web tools disabled by |
|---|---|---|---|---|---|
| `codex` | `codex exec --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox -m M -c model_reasoning_effort=E` | `codex exec ... resume -- <thread_id> <prompt>` | `-c developer_instructions=...` (every process) | `-i file` | `web_search="disabled"`, `features.browser_use/computer_use/apps/plugins=false` |
| `claude-code` | `claude -p <prompt> --output-format stream-json --verbose --model M --effort E --dangerously-skip-permissions` | `--session-id <uuid>` then `--resume <uuid>` | `--append-system-prompt` | base64 blocks via `--input-format stream-json` on stdin | `--disallowedTools WebSearch WebFetch` |
| `opencode` | `opencode run <prompt> --format json --thinking --dangerously-skip-permissions -m provider/model --variant E` | `--session <id>` | `instructions` file in a private `opencode.json` (`OPENCODE_CONFIG`) | `-f file` | `permission.webfetch/websearch/codesearch = "deny"` |
| `opencode-lean` | as `opencode` | as `opencode` | our prompt **replaces** OpenCode's own (`agent.build.prompt`); only its short environment block stays | `-f file` | as `opencode`, plus `skill`, `todowrite`, `task` = `"deny"` |
| `antigravity` | `agy -p <prompt> --output-format stream-json --dangerously-skip-permissions --model M --effort E` | `--conversation <id>` | prefixed to the first turn (no flag exists) | workspace path named in the prompt (no flag exists) | global `PreToolUse` hook in `~/.gemini/config/hooks.json` answering `{"decision":"deny"}` for `search_web`, `read_url_content`, `view_content_chunk`, `browser_*`, ... |
| `bare` | in-process chat-completions loop (OpenRouter/NanoGPT) with `shell`, `read_file`, `write_file`, `view_image` | same message list | system message | image parts | no web tools exist |
| `lean-loop` | our own in-process streamed loop (OpenRouter or vast) with OpenCode's `read`, `write`, `edit`, `bash` | same message list | system message, exactly the harness's | `read` of a PNG/JPEG, attached as OpenCode does | no web tools exist |

Effort is one of `low|medium|high|xhigh|max` (opencode, bare and lean-loop send `max` as `xhigh`).
Model ids: codex = bare OpenAI ids (`gpt-5.6-sol`); claude-code = `claude-*`;
opencode/bare = `openrouter/<vendor>/<model>` or `nanogpt/<model>` (opencode declares
the model in its config, NanoGPT as an OpenAI-compatible provider); lean-loop =
`openrouter/<vendor>/<model>` or `vast/<served-name>`; antigravity =
ids from `agy models` (`gemini-3.8-flash-high`). `--provider SLUG` pins one
OpenRouter upstream (opencode, opencode-lean, bare, lean-loop) or one NanoGPT host (opencode,
opencode-lean; sent as `provider.only`, because NanoGPT's `X-Provider` header silently falls back on
an unknown id).
opencode (and lean-loop, below) also runs `vast/<served-name>`: the self-hosted vLLM on vast.ai behind an SSH
tunnel (`VAST_LLM_BASE_URL`, default `http://host.docker.internal:18100/v1`, no key). The
session reads `/v1/models`, declares the server's context as OpenCode's `limit`, so OpenCode
compacts, asks for xhigh thinking, and records endpoint, weights, limit, thinking and sampling
in `session.json`. Setup: `docs/research/vast-setup-20261021.md`.

Images on opencode: OpenCode forwards a `-f` image only when the model's config declares
image input; otherwise it swaps the image for "ERROR: Cannot read … (this model does not
support image input)". Since 2026-10-20 the session declares it from the provider's model list
(OpenRouter `input_modalities`, NanoGPT `capabilities.vision`; an unlisted model is assumed to
take images) and records `image_input` in `session.json`. Earlier opencode runs had no image.
A provider can still drop images on its own route: NanoGPT's `qwen/qwen3.8-flash` answers "No
image is visible" even to a direct API call, while NanoGPT's `qwen/qwen3.8-27b` sees the frame.

Code: `base.py` (`CliSession.start/turn/close`, `TurnResult`, event log, subprocess
handling: stdin closed, timeout kills the process tree), one module per agent,
`lean_loop.py` (our own agent, below), `chat.py` (bare transport; helpers shared with
lean-loop), `recorder.py` (the call recorder every session sends its model calls through, and
the one view of a saved request for the workbench), `opencode_restore.py` (a recorded
conversation as an `opencode import` session), `registry.py` (ids, model validation, credentials,
`list_agents()` for the workbench), `model_provider.py` (provider-qualified model
ids and API keys), `launch.py` (host), `entry.py` (container), `smoke.py`,
`docker/Dockerfile`.

## lean-loop (ours)

`agents/lean_loop.py` is our own stripped-down coding agent: OpenCode's skeleton (one persistent
conversation, native tool calls, run the tools, repeat until the model stops calling tools) and
nothing else of OpenCode's: no persona, skills, to-do list, sub-agents, LSP or compaction prompt.
It runs `openrouter/<vendor>/<model>` (one upstream pinned with `--provider`) or `vast/<name>`
(our vLLM), not NanoGPT. Every call is streamed through the call recorder, so `calls/` holds it.
The OpenRouter body is the one OpenCode sends for Qwen: `max_tokens` 64000, `temperature` 1,
`top_p` 0.95, `top_k` 20, `reasoning.effort` (max is sent as xhigh), `usage.include`, the
provider pin, `tool_choice: auto`. vLLM gets the same without `reasoning`, `usage` and `provider`,
plus `chat_template_kwargs.reasoning_effort` and `stream_options.include_usage`.

Tools: `read` (a picture answers "Image read successfully" and is attached in a user message after
all tool results of that reply), `write`, `edit`, `bash` and the harness's game tools. Paths stay in
the workspace; commands run without any credential variable. Every tool result is cut to 50,000
characters, head and tail kept (`bash` output to 16,000), and so is an `after_tool` text, separately.
A game tool that times out has its whole process group killed, as `bash` has.

Replies: a streamed reply counts only when it ends with `[DONE]` or a finish reason; a stream that
stops without either is retried like a dropped connection. A provider error chunk with a transient
code (429, 5xx) before any content is retried; after content, or with another code, the turn ends
with the error. A reply cut at `max_tokens` (finish reason `length`) is kept as it is and an `error`
event says so (the turn goes on or ends as with any reply). The socket timeout is the request timeout
or the time left to the turn, whichever is shorter. A request refused with HTTP 400 because it is
over the model's context is followed by a summary (when `CONTEXT_LIMIT` is on), made from the newer
half of the history if the whole one is too long as well.

Usage: replies cut on our side (thinking limit, timeout, broken stream) are billed but carry no usage
(it comes in the last chunk); they are counted as `cut_replies` and `cut_reply_chars` in the turn's
usage, with their tokens when the provider had sent them. codex and claude-code report usage only in
their final event of a turn, so a turn that is killed (timeout, stop) has none.

Switches are class attributes, each also set by the variable `LEAN_LOOP_<NAME>` (a value the
caller sets on the session, such as `agentic.play`'s temperature, wins):

- `TEMPERATURE`, `TOP_P`, `TOP_K`, `MAX_TOKENS`: sampling (1, 0.95, 20, 64000).
- `KEEP_THINKING`: old thinking sent back: -1 all (default, as OpenCode), 0 none, N the last N replies.
- `KEEP_IMAGES`: -1 all pictures (default), N only the newest N; older ones become "[earlier picture omitted]".
- `SHELL`: 0 removes the `bash` tool.
- `CONTEXT_LIMIT`: 160000 prompt tokens (0 = off). Past it, the model summarizes its session
  (`summary_prompt`, or a short default about rules, goal, state and current attempt), and the
  history becomes the system prompt plus that summary. A `summary` event records each one (with its
  `reason`: `context_limit`, `context_error` or `requested`). A failed summary never ends the turn:
  an `error` event records it, it is tried again before the next call, and after 2 failures in a
  row it is dropped and the session goes on without it (a context-limit summary is next tried once
  the prompt has grown by a tenth of the limit).
- `THINKING_FAIL_LIMIT`: 0 = off. Above it (estimated at 5 characters per token, so never early) the
  reply is cut and the turn ends with an error starting `thinking_over_limit`.

`agents.launch` does not forward these variables into the container yet.

Capabilities (`CliSession.capabilities`, written to `session.json`): `after_tool` (the session's
`after_tool(name, arguments, output)` runs after every tool call and may append text to its output),
`context_summary` (it summarizes its own history when the context is full, and before its next call
when asked through `request_summary(prompt, then)`; `then()` is read just before the summary call and
its text follows the summary) and `restore_context` (it goes on from a recorded conversation of an
earlier run: `restore_conversation(messages, images)` after `start()`, with `messages` as one saved
request in `calls/NNNN.json` sent them and `images` that `calls/` folder; vLLM's `reasoning_content`
becomes `reasoning`, and the prompt size is estimated so an over-limit history is summarized before
the first call). All three are lean-loop's; other agents declare none. OpenCode has its own
`restore_context(messages, images, usage)` method (used by `harnesses/agentic/session.py` through
`hasattr`) without declaring the capability; the planner harness checks the capability and calls
`restore_conversation`.

## Run control: stop, steer, resume

Three commands (`agents/control.py`); time limits, spot GPUs and budgets are rules for when to call them.

```
uv run python -m agents.control stop            [RUN_DIR ...]
uv run python -m agents.control steer TEXT      [RUN_DIR ...]
uv run python -m agents.control resume RUN_DIR  [--message TEXT] [--max-steps N] [--endpoint URL] [--dry-run]
uv run python -m agents.control status          [RUN_DIR ...]
```

No RUN_DIR: every run whose container is running.

- **stop** writes `control.json` in the run folder; the agent's turn ends after its current step, the run with reason
  `stopped` and no end report.
- **steer** puts TEXT in the run's `steer/` folder; the player sees `[note from the operator] TEXT` once, under the
  next tool result (agents with `after_tool`: OpenCode through its after-tool plugin, lean-loop) or with the next
  turn's instruction, whichever comes first. Each shown note is logged in `steer.jsonl` (when, and where).
- **resume** continues a stopped, failed or killed run in a new folder next to it (`<name>-resumeN`, its
  `run_config.json` names the parent) through `agents.launch --continue-from`: the same harness, agent, model and
  options; the game replayed to the same board and move count; the player's files; and the conversation as the run
  left it (`harnesses/agentic/continuation.py` `resume_context`): the request of the last complete answer, that
  answer and its tool results (from OpenCode's events, pictures included), imported as OpenCode's own session in
  a folder at the same path. The first message is the usual between-turns one ("The game is not finished: ...")
  plus `--message`. `--max-steps` sets a new budget (a run that ran out of moves can go on); `--endpoint` another
  self-hosted server. Harnesses: `planner`, and `agentic` with `--driver agent`. lean-loop records no tool results
  by call id, so its last answer's results come back as "the run stopped before this tool call finished".

Also, for self-hosted models (`vast/...`) only: a streamed call that finds the server unreachable (refused, timed
out, 404/429/5xx) waits and retries every 15 s with SSE keep-alives, up to `max_outage_minutes` (default 60), then
fails and the run ends (resume it later); OpenCode's start-up check (`/v1/models`) waits the same way, which covers a
Modal cold start. Holds are logged in `outages.jsonl` and in the call's record (`held`). `pause`/`unpause` hold the
next model call; `endpoint URL` and `max-outage MINUTES` change those settings in `control.json`.

## Logs (every session)

`<analysis>/agent_events.jsonl` (schema `agent-event-v1`: message, reasoning,
command, file_change, tool, image, usage, error, turn_end, summary), `<analysis>/raw/turn-<n>.jsonl`
(raw CLI stdout) and `.stderr.txt`, `<analysis>/calls/` (every model call as sent and received,
`agents/recorder.py`; numbered `0001` on, five digits past 9999), `sent.jsonl`, `session.json`,
`system_prompt.txt`. Direct
runs use the run directory as `<analysis>`; campaigns use
`campaign/optimizer_analysis/` and `campaign/x_*/research/analysis/`.

## Launch

```powershell
docker build -t puzzlescript-agents:local agents/docker   # once, ~1.4 GB

uv run python -m agents.launch --harness agentic --agent claude-code --model claude-haiku-5-5 `
  --effort low --game-id ps_modality-v1 --backend-url http://host.docker.internal:8000 --max-steps 50
uv run python -m agents.launch --harness avo --agent opencode --model openrouter/qwen/qwen3.8-27b `
  --effort high --game-id ps_modality-v1 --backend-url http://host.docker.internal:8000 `
  --max-evaluations 8 --research-moves 400 --world-model-mode final-only
uv run python -m agents.launch check [--agent A] [--deep]       # JSON readiness
uv run python -m agents.launch smoke --agent codex --model gpt-5.6-sol     # two tiny real turns
uv run python -m agents.launch login antigravity [--tui]       # once, interactive
```

Common options (contract §3): `--harness` (harness id), `--agent` (agent id), `--model`, `--effort`,
`--game-id`, `--backend-url`, `--output-dir`, `--max-wall-seconds` (0 = unlimited),
`--provider`, `--memory`, `--cpus`, `--dry-run`. Each harness option becomes a flag
(`agentic`: `--max-steps`, `--driver`, ...; `avo`: `--max-evaluations`, `--research-moves`,
`--world-model-mode`, ...). Only harnesses with an optimizer (`avo`, `harness2`) take
`--optimizer-model`/`--optimizer-effort`; `--resume` (avo in DIR; refuses a different
agent/provider/game/condition, and archived solver-score campaigns) and `--continue-from PARENT` (agentic; new DIR)
follow the harness's restart kind.
`localhost` backend URLs are rewritten to `host.docker.internal`.

Runs default to `output/<harness>/<id>/`; AVO keeps the campaign in
`<dir>/campaign/`. Older runs stay in `avo/output/` and `studies/codex_agent/output/`
(and `output/baseline/`, `output/oc_planner/` from before the rename).
The launcher writes `<dir>/run_spec.json` (schema `run-spec-v3` with `harness` and `agent`;
v1/v2 specs said `framework` for the harness and `harness` for the agent and are still read
through `current_names` in `harnesses/registry.py`; the entry also copies it to `<dir>/campaign/` for avo) and `<dir>/launcher.json` (`{"container": ...}`), and runs
`docker rm -f <container>` on exit (also on SIGTERM, Ctrl+C and, on Windows, Ctrl+Break). A hard
kill of the launcher (Task Manager, `taskkill /F`, a closed console on Windows) skips that and leaves
the container running. Every container the launcher starts carries the labels
`puzzlescript-agents=1` and `puzzlescript-agents.launcher-pid=<pid>`: `docker ps -a --filter
label=puzzlescript-agents` lists them, and one whose launcher pid is gone is an orphan to remove with
`docker rm -f <name>` (the name is also in `launcher.json`).

## The container

Image `puzzlescript-agents:local` (`agents/docker/Dockerfile`, self-contained:
python 3.12 venv with the controller deps (pinned to the versions in `uv.lock` since 29 Nov 2026;
an image built before installed the latest of each), node 22, `@openai/codex` 0.162.1,
`@anthropic-ai/claude-code` 2.1.299, `opencode-ai` 1.19.5 (1.14.19 until 2 Nov 2026), and `agy`:
the latest at build time, since Google's installer has no version option (1.3.5 in the image built on
15 Oct 2026; `docker run --rm --entrypoint agy puzzlescript-agents:local --version` shows the one
you have)). Per run:

- controller source staged read-only at `/controller` (`game`, `harnesses`,
  `agents`; only .py/.md/.txt/.toml; no games, no `.env`, no outputs, no tests);
- the output directory bound at `/results` (and a continuation parent at `/parent`, read-only);
- non-root user `agent`, `--cap-drop ALL`, `no-new-privileges`, memory/cpu/pids
  limits, normal network;
- only the chosen agent's credentials: codex copies `~/.codex/auth.json` (ChatGPT
  login) through a temporary read-only `/credentials` mount into a writable
  `$CODEX_HOME`; claude-code gets `CLAUDE_CODE_OAUTH_TOKEN`, opencode/bare get
  `OPENROUTER_API_KEY` / `NANOGPT_API_KEY`, lean-loop `OPENROUTER_API_KEY`, and a
  `vast/...` model on opencode or lean-loop `VAST_LLM_BASE_URL` (an endpoint, not a
  secret; it has a default), all as `--env NAME` so values never
  appear in the command or `launcher.json`; antigravity mounts the volume
  `puzzlescript-agy-home` at `/home/agent/.gemini`.

Readiness (`list_agents()`, `launch check`): an API agent is ready when one of its
providers' variables is set; the vast endpoint's default alone does not count. Each API
agent also lists `providers_ready` (vast is always true there: it needs no key, and its
tunnel is not checked). The workbench's Launch page computes its own readiness
(`workbench/agent_catalog.py`).

Permission prompts are disabled in every CLI: the container is the sandbox, so
`CliSession.start` refuses to run outside a container (`HARNESS_CONTAINER=1`, set by
the launcher, or `/.dockerenv`) unless `HARNESS_ALLOW_HOST=1` is set. There
is no Codex sandbox, request proxy, request guard or ACL handling any more.

## Honest limits (accepted)

- The agent can read everything inside its container: the controller code in
  `/controller`, `/results` (its own run's outputs, including `run_spec.json`
  with the game id), and its own credentials (env vars, `~/.codex/auth.json`,
  `~/.gemini`). It never sees other runs, games sources or the host `.env`.
- Web search / fetch / browser tools are disabled **at the tool level only**. The
  shell has normal network access, so `curl` to the internet works.
- Containers can reach host services through `host.docker.internal` (on Docker
  Desktop even services bound to 127.0.0.1), e.g. the workbench API on 8010 or the
  Vite server on 5173. The workbench API's Host/Origin checks stop browser pages, not a container:
  it can still read and change the API unless `WORKBENCH_TOKEN` is set (then its changes are refused).
- `bare` and `lean-loop` keep the API key in the controller process and strip credentials from
  their shell and game-tool commands, but the same container also holds the key in the
  controller's environment, and the agent runs as the same user: `/proc/<controller pid>/environ`
  (and `/proc/<pid>/cmdline`) are readable from its shell.
- `/results` is writable by the agent, not only readable: its shell can change or delete its own
  run's outputs (events, `calls/`, the harness's result files) while the run goes on.
- The Antigravity web deny hook lives in `~/.gemini/config/hooks.json`, inside the shared
  `puzzlescript-agy-home` volume. An agent can edit or remove it, and that change reaches every
  concurrent and later Antigravity run until the next session reinstalls it (`install_web_deny_hook`
  runs at every start and only adds the hook back).
- Codex refreshes its ChatGPT token inside the container (a writable copy of `auth.json`); the copy
  is dropped when the container exits and never written back to `~/.codex/auth.json`. If OpenAI
  rotates the refresh token on use, the host copy can go stale after a run; `codex login` on the host
  fixes it. (Not fixed: writing back means overwriting the host login from inside a container, and
  the login does not live in the repo.)

## Antigravity login

`agy` stores its Google login under the user's home; on headless Linux it falls
back to file-based token storage (keyring unavailable). The image links
`~/.config/antigravity` into `~/.gemini/xdg-antigravity`, so whatever agy writes
under either path lands in the `puzzlescript-agy-home` volume.

1. `uv run python -m agents.launch login antigravity` in a real terminal.
2. agy prints a Google sign-in URL. Open it, approve, paste the code back within
   60 s (print mode's hard limit; `--tui` runs interactive agy without that limit,
   then type `/quit`).
3. The script then runs `agy models`; on success it writes
   `~/.gemini/.puzzlescript-login-ok` and prints "Antigravity login verified."
   `check --deep` re-probes it.

Runs refuse to start if the volume does not exist (so `docker run` cannot create
an empty, logged-out one). Concurrent agy runs share the volume.

Unverified until a login exists (2026-10-15): whether the token store really lands
in the volume, the exact `step_update` event fields (the normalizer is tolerant;
only the `result` event was observed), whether the deny hook fires under
`--dangerously-skip-permissions`, and agy's print-mode "terminal sandbox" (it
prints "Print mode: enabling terminal sandbox for this session") working without
capabilities. Run `smoke --agent antigravity --model gemini-3.8-flash-low` after
logging in.

## OpenCode on the host

Never install, upgrade or configure the host `opencode` (T3 Code depends on it).
Runs use the OpenCode inside the image. `OpenCodeSession` always sets private
`OPENCODE_CONFIG` and `XDG_*` directories, so even a host-side test touches no
real OpenCode state.

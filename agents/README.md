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

Effort is one of `low|medium|high|xhigh|max` (opencode/bare send `max` as `xhigh`).
Model ids: codex = bare OpenAI ids (`gpt-5.6-sol`); claude-code = `claude-*`;
opencode/bare = `openrouter/<vendor>/<model>` or `nanogpt/<model>` (opencode declares
the model in its config, NanoGPT as an OpenAI-compatible provider); antigravity =
ids from `agy models` (`gemini-3.8-flash-high`). `--provider SLUG` pins one
OpenRouter upstream (opencode/bare) or one NanoGPT host (opencode; sent as
`provider.only`, because NanoGPT's `X-Provider` header silently falls back on an unknown id).
opencode also runs `vast/<served-name>`: the self-hosted vLLM on vast.ai behind an SSH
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
`chat.py` (bare transport), `registry.py` (ids, model validation, credentials,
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
the workspace; commands run without any credential variable.

Switches are class attributes, each also set by the variable `LEAN_LOOP_<NAME>` (a value the
caller sets on the session, such as `agentic.play`'s temperature, wins):

- `TEMPERATURE`, `TOP_P`, `TOP_K`, `MAX_TOKENS`: sampling (1, 0.95, 20, 64000).
- `KEEP_THINKING`: old thinking sent back: -1 all (default, as OpenCode), 0 none, N the last N replies.
- `KEEP_IMAGES`: -1 all pictures (default), N only the newest N; older ones become "[earlier picture omitted]".
- `SHELL`: 0 removes the `bash` tool.
- `CONTEXT_LIMIT`: 160000 prompt tokens (0 = off). Past it, the model summarizes its session
  (`summary_prompt`, or a short default about rules, goal, state and current attempt), and the
  history becomes the system prompt plus that summary. A `summary` event records each one.
- `THINKING_FAIL_LIMIT`: 0 = off. Above it (estimated at 5 characters per token, so never early) the
  reply is cut and the turn ends with an error starting `thinking_over_limit`.

`agents.launch` does not forward these variables into the container yet.

Capabilities (`CliSession.capabilities`, written to `session.json`): `after_tool` (the session's
`after_tool(name, arguments, output)` runs after every tool call and may append text to its output)
and `context_summary`. Other agents have none.

## Logs (every session)

`<analysis>/agent_events.jsonl` (schema `agent-event-v1`: message, reasoning,
command, file_change, tool, image, usage, error, turn_end), `<analysis>/raw/turn-<n>.jsonl`
(raw CLI stdout) and `.stderr.txt`, `session.json`, `system_prompt.txt`. Direct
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
`docker rm -f <container>` on exit.

## The container

Image `puzzlescript-agents:local` (`agents/docker/Dockerfile`, self-contained:
python 3.12 venv with the controller deps, node 22, `@openai/codex` 0.162.1,
`@anthropic-ai/claude-code` 2.1.299, `opencode-ai` 1.19.5 (1.14.19 until 2 Nov 2026), `agy` 1.3.5). Per run:

- controller source staged read-only at `/controller` (`game`, `harnesses`,
  `agents`; only .py/.md/.txt/.toml; no games, no `.env`, no outputs, no tests);
- the output directory bound at `/results` (and a continuation parent at `/parent`, read-only);
- non-root user `agent`, `--cap-drop ALL`, `no-new-privileges`, memory/cpu/pids
  limits, normal network;
- only the chosen agent's credentials: codex copies `~/.codex/auth.json` (ChatGPT
  login) through a temporary read-only `/credentials` mount into a writable
  `$CODEX_HOME`; claude-code gets `CLAUDE_CODE_OAUTH_TOKEN`, opencode/bare get
  `OPENROUTER_API_KEY` / `NANOGPT_API_KEY`, all as `--env NAME` so values never
  appear in the command or `launcher.json`; antigravity mounts the volume
  `puzzlescript-agy-home` at `/home/agent/.gemini`.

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
  Vite server on 5173. This is accepted for simplicity; nothing blocks it.
- `bare` keeps the API key in the controller process and strips credentials from
  its shell commands, but the same container also holds the key in the
  controller's environment.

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

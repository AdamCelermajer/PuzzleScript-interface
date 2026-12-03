"""OpenCode agent: ``opencode run --format json``, resumed with ``--session <id>``.

Config is private (``OPENCODE_CONFIG`` plus throwaway XDG dirs), never the user's
``~/.config/opencode``. The system prompt is an ``instructions`` file; models
unknown to models.dev are declared under ``provider.<p>.models``.

OpenCode only forwards an attached image when the model's config declares image input;
otherwise it replaces the image with "ERROR: Cannot read ... (this model does not support
image input)". Image input is therefore declared from the provider's own model list.
"""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import threading
import time
from uuid import uuid4
import urllib.request
from pathlib import Path
from typing import Any, Sequence

from agents import control
from agents.base import CliSession, AgentError, add_usage, usage_record
from agents.lean_loop import SUMMARY_ATTEMPTS, SUMMARY_HEAD, SUMMARY_REFUSED
from agents.model_provider import VAST_BASE_URL
from agents.recorder import HOLD_RETRY_SECONDS

WEB_TOOLS = ("webfetch", "websearch", "codesearch")
# opencode-lean also removes these: skills, a to-do list and sub-agents are coding-assistant features.
LEAN_DENIED_TOOLS = ("skill", "todowrite", "task")
FILE_TOOLS = {"edit", "write", "patch", "multiedit"}
# OpenRouter's reasoning ceiling is xhigh (as in the bare agent).
VARIANT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}
NANOGPT_BASE_URL = "https://nano-gpt.com/api/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OUTPUT_TOKEN_MAX = 64_000
AFTER_TOOL_SECONDS = 300  # how long the plugin waits for the controller's after_tool answer
SUMMARY_REFUSED_TOOLS = ("do",)  # caller tools answered with SUMMARY_REFUSED during a summary turn
# @opencode-ai/plugin, which custom tools import, installed in the agents image (agents/docker/Dockerfile).
PLUGIN_DIR = Path("/opt/opencode-plugin")
MODEL_LISTS = {"openrouter": "https://openrouter.ai/api/v1/models",
               "nanogpt": f"{NANOGPT_BASE_URL}/models?detailed=true"}
# Context limits models.dev gets wrong for a host we pin. models.dev lists 1M tokens for qwen3.8-27b
# (from the Alibaba/Novita/Phala endpoints), so OpenCode would never compact, and a 262k host
# rejects the request first. Declaring the real limit makes OpenCode compact near 198k instead.
KNOWN_CONTEXT = {("openrouter", "qwen/qwen3.8-27b"): 262_144}
# Qwen3.8's maximum thinking, asked for in every vast.ai request (the server defaults to the same).
# OpenCode sends no effort for this provider, so --effort does not change it.
VAST_THINKING = {"enable_thinking": True, "reasoning_effort": "xhigh"}
# OpenCode forces temperature 0.55 and top_p 1 on any id containing "qwen" and sends no top_k (the vast
# served name has no "qwen", so vLLM used the model's own). Qwen's thinking-mode settings (model card,
# generation_config.json) replace them; top_k goes in the request body with the model options.
QWEN_SAMPLING = {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
# OpenCode sends no effort for "qwen" ids either (--variant is a no-op), so OpenRouter gets it in the body.


def vast_model(native_model: str, endpoint: str = "") -> dict[str, Any]:
    """The self-hosted endpoint and the weights behind the served name (vLLM ``/v1/models``)."""
    endpoint = (endpoint or os.environ.get("VAST_LLM_BASE_URL") or VAST_BASE_URL).rstrip("/")
    try:
        # The key OpenCode sends too ("unused"): a server started with --api-key (Modal) refuses a request without it.
        request = urllib.request.Request(f"{endpoint}/models", headers={"Authorization": "Bearer unused"})
        with urllib.request.urlopen(request, timeout=20) as response:
            served = {str(m.get("id")): m for m in json.load(response).get("data", []) if isinstance(m, dict)}
    except (OSError, ValueError) as exc:
        raise AgentError(f"The vast.ai endpoint {endpoint} is unreachable ({exc}); is the SSH tunnel up?") from None
    if native_model not in served:
        raise AgentError(f"{endpoint} serves {', '.join(served) or 'no model'}, not {native_model}")
    # OpenCode forces temperature 0.55 / top_p 1 for ids containing "qwen" and sends none otherwise;
    # vLLM's defaults are the model's generation_config.json.
    sampling = ("temperature 0.55, top_p 1 (OpenCode for qwen ids), top_k 20 (server)" if "qwen" in native_model.lower()
                else "temperature 1.0, top_p 0.95, top_k 20 (server default, generation_config.json)")
    # Declared limits make OpenCode compact near the context end instead of overflowing it.
    limit = {"context": served[native_model].get("max_model_len"), "output": OUTPUT_TOKEN_MAX}
    return {"endpoint": endpoint, "served_model": native_model, "served_weights": served[native_model].get("root"),
            "opencode_limit": limit, "thinking": VAST_THINKING, "sampling": sampling}


@functools.lru_cache(maxsize=None)
def _model_list(provider: str) -> dict[str, dict]:
    with urllib.request.urlopen(MODEL_LISTS[provider], timeout=20) as response:
        return {str(m.get("id")): m for m in json.load(response).get("data", []) if isinstance(m, dict)}


def image_input(provider: str, native_model: str) -> bool | None:
    """Whether the provider lists image input for the model; None when the list is unavailable."""
    try:
        entry = _model_list(provider).get(native_model) if provider in MODEL_LISTS else None
    except (OSError, ValueError):
        return None
    if entry is None:
        return None
    if provider == "nanogpt":
        return bool((entry.get("capabilities") or {}).get("vision"))
    return "image" in ((entry.get("architecture") or {}).get("input_modalities") or [])


def opencode_config(provider: str, native_model: str, instructions: Path, pin_provider: str = "",
                    images: bool = True, served: dict[str, Any] | None = None, effort: str = "",
                    base_url: str = "", lean: bool = False, temperature: float | None = None) -> dict[str, Any]:
    model: dict[str, Any] = {}
    options: dict[str, Any] = {}
    if images:
        model.update({"attachment": True, "modalities": {"input": ["text", "image"], "output": ["text"]}})
    if pin_provider:
        # NanoGPT rejects an unknown id in provider.only (its X-Provider header silently falls back).
        pin = {"only": [pin_provider]} if provider == "nanogpt" else {"order": [pin_provider]}
        options["provider"] = {**pin, "allow_fallbacks": False}
    qwen = "qwen" in native_model.lower() and provider != "vast"
    if qwen:
        options["top_k"] = QWEN_SAMPLING["top_k"]
        model["temperature"] = True  # OpenCode sends a temperature only for models declared to take one
    if qwen and provider == "openrouter" and effort:
        options["reasoning"] = {"effort": VARIANT[effort]}
    if options:
        model["options"] = options
    if (provider, native_model) in KNOWN_CONTEXT:
        model["limit"] = {"context": KNOWN_CONTEXT[provider, native_model], "output": OUTPUT_TOKEN_MAX}
    provider_entry: dict[str, Any] = {"models": {native_model: model}}
    if provider == "nanogpt":
        provider_entry.update({"npm": "@ai-sdk/openai-compatible", "name": "NanoGPT",
                               "options": {"baseURL": NANOGPT_BASE_URL, "apiKey": "{env:NANOGPT_API_KEY}"}})
    if provider == "vast" and served:
        # Without a limit OpenCode never compacts, and vLLM rejects prompt + max_tokens > context.
        model.update({"options": {"chat_template_kwargs": served["thinking"]}, "limit": served["opencode_limit"]})
        provider_entry.update({"npm": "@ai-sdk/openai-compatible", "name": "vast.ai vLLM",
                               "options": {"baseURL": served["endpoint"], "apiKey": "unused"}})
    if base_url:
        # The call recorder: every request goes through it to the real endpoint.
        provider_entry.setdefault("options", {})["baseURL"] = base_url
    config = {
        "$schema": "https://opencode.ai/config.json",
        "autoupdate": False,
        "share": "disabled",
        "instructions": [str(instructions)],
        "permission": {"*": "allow", **{tool: "deny" for tool in WEB_TOOLS}},
        "provider": {provider: provider_entry},
        # Each new session would otherwise ask a small model (Claude Haiku on OpenRouter) for a title.
        "agent": {"title": {"disable": True}},
    }
    if qwen:
        # An agent's own temperature/top_p override OpenCode's per-model defaults; `run` uses build,
        # the task tool general/explore.
        sampling = {"temperature": QWEN_SAMPLING["temperature"] if temperature is None else temperature,
                    "top_p": QWEN_SAMPLING["top_p"]}
        config["agent"].update({name: dict(sampling) for name in ("build", "plan", "general", "explore")})
    if lean:
        # The prompt file becomes the build agent's own prompt, which replaces OpenCode's (about 9k
        # characters); only its short environment block stays. Denied tools are not offered at all.
        config.pop("instructions")
        config["agent"].setdefault("build", {})["prompt"] = "{file:" + str(instructions) + "}"
        config["permission"].update({tool: "deny" for tool in LEAN_DENIED_TOOLS})
    return config


PLAIN_WORD = re.compile(r"[A-Za-z0-9_./:=@%+,-]+")


def _template_word(part: Any) -> str:
    """One command word for a Bun shell template literal: a plain word (letters, digits, ``_./:=@%+,-``) as it
    is; anything else interpolated as a JavaScript string (``${"..."}``), which Bun's shell passes as one
    argument, escaped, exactly as written."""
    word = str(part)
    return word if PLAIN_WORD.fullmatch(word) else "${" + json.dumps(word) + "}"


def tool_source(tool: dict[str, Any], workspace: Path, refused_while: Path | None = None) -> str:
    """An OpenCode custom tool (opencode/tools/<name>.ts) that runs ``tool["command"]`` in the workspace.
    Each command word stays one argument (see ``_template_word``); the argument is interpolated, which Bun's
    shell escapes itself. With ``refused_while``, the tool answers ``SUMMARY_REFUSED`` instead while that file
    exists (during a summary turn)."""
    words = " ".join(_template_word(part) for part in tool["command"])
    if tool.get("argument"):
        description = json.dumps(tool.get("argument_description", ""))
        args = f'{{ {tool["argument"]}: tool.schema.string().describe({description}) }}'
        command = words + f' ${{args.{tool["argument"]}}}'
    else:
        args, command = "{}", words
    refuse = (f'    if (await Bun.file({json.dumps(str(refused_while))}).exists()) return {json.dumps(SUMMARY_REFUSED)}\n'
              if refused_while is not None else "")
    return f'''import {{ tool }} from "@opencode-ai/plugin"

export default tool({{
  description: {json.dumps(tool["description"])},
  args: {args},
  async execute(args) {{
{refuse}    const result = await Bun.$`{command}`.cwd({json.dumps(str(workspace))}).nothrow().quiet()
    return (result.stdout.toString() + result.stderr.toString()).trim()
  }},
}})
'''


def after_tool_plugin(requests: Path) -> str:
    """An OpenCode plugin (opencode/plugins/after_tool.js): after every tool call it hands the call to the
    controller as ``requests/<id>.json`` and waits for ``<id>.answer``; a non-empty answer is appended to the
    tool's output after a blank line, which the model then sees (``tool.execute.after`` may change
    ``output.output``). No imports beyond Bun's built-in node:fs, so it needs no package."""
    return f'''import {{ existsSync, readFileSync, renameSync, unlinkSync, writeFileSync }} from "node:fs"

const DIR = {json.dumps(str(requests))}
let count = 0

export const AfterTool = async () => ({{
  "tool.execute.after": async (input, output) => {{
    const id = `${{Date.now()}}-${{process.pid}}-${{count++}}`
    const request = `${{DIR}}/${{id}}.json`
    writeFileSync(request + ".tmp", JSON.stringify({{tool: input.tool, args: input.args ?? {{}}, output: output.output ?? ""}}))
    renameSync(request + ".tmp", request)
    const answer = `${{DIR}}/${{id}}.answer`
    const until = Date.now() + {AFTER_TOOL_SECONDS * 1000}
    while (!existsSync(answer) && Date.now() < until) await Bun.sleep(50)
    if (!existsSync(answer)) return
    const text = readFileSync(answer, "utf8")
    unlinkSync(answer)
    if (text) output.output = (output.output ?? "") + "\\n\\n" + text
  }},
}})
'''


class OpenCodeSession(CliSession):
    """``after_tool``: a plugin (``after_tool_plugin``) hands every tool call to a thread of this session, which
    runs the caller's hook and answers; the answer is appended to the tool's output, as on lean-loop.
    ``context_summary`` (on request only; a full context stays OpenCode's own compaction): a turn during which a
    summary is requested ends at the next finished step; before the next turn the same session is asked for the
    summary with its tools (``do`` refused, see ``tool_source``), its last text is the summary, and the next turn
    opens a new OpenCode session with "Summary of the session so far: ...", ``then()``'s text, "Continue." and
    the turn's own instruction, as lean-loop's history after a summary."""
    agent_id = "opencode"
    native_tools = True
    lean = False
    capabilities = frozenset({"after_tool", "context_summary"})
    temperature: float | None = None  # set by the caller before start(); None keeps QWEN_SAMPLING

    def request_summary(self, prompt: str, then=None) -> None:
        self._summary_request = (prompt, then)

    def turn(self, instruction: str, images=(), timeout: float | None = None):
        if getattr(self, "_summary_request", None) is not None:
            instruction = self._summarized(instruction, timeout)
        caller = self.stop_check
        self.stop_check = lambda: getattr(self, "_summary_request", None) is not None or bool(caller and caller())
        try:
            return super().turn(instruction, images, timeout)
        finally:
            self.stop_check = caller

    def _summarized(self, instruction: str, timeout: float | None) -> str:
        """Ask this session for its summary (``SUMMARY_ATTEMPTS`` tries); on success the next turn starts a new
        OpenCode session from it, and the returned text is that turn's first message."""
        prompt, then = self._summary_request
        self._summary_request = None
        after = str(then() or "").strip() if then else ""
        for attempt in range(1, SUMMARY_ATTEMPTS + 1):
            self._summarizing.touch()
            try:
                result = super().turn(prompt, timeout=timeout)
            finally:
                self._summarizing.unlink(missing_ok=True)
            summary = result.text.strip()
            if summary and not result.error:
                break
            assert self.log is not None
            self.log.write(turn=self.turn_number, type="error", session=self.session_id,
                           text=f"context summary failed ({result.error or 'no text'}), try {attempt} of {SUMMARY_ATTEMPTS}")
        else:
            return instruction  # going on in the same session without a summary
        assert self.log is not None
        self.summaries = getattr(self, "summaries", 0) + 1
        self.log.write(turn=self.turn_number, type="summary", session=self.session_id, text=summary,
                       number=self.summaries, reason="requested")
        self.session_id = ""  # the next opencode run opens a new session
        return SUMMARY_HEAD + summary + (f"\n\n{after}" if after else "") + "\n\nContinue.\n\n" + instruction

    def _serve_after_tool(self) -> None:
        while not self._stop_serving.is_set():
            for request in sorted(self._requests.glob("*.json")):
                answer = ""
                try:
                    call = json.loads(request.read_text(encoding="utf-8"))
                    if self.after_tool is not None:
                        args = call.get("args") if isinstance(call.get("args"), dict) else {}
                        answer = self.after_tool(str(call.get("tool") or ""), args, str(call.get("output") or "")) or ""
                except Exception as exc:  # answer anyway, so the plugin never waits out its time limit
                    answer = f"Error: the after-tool hook failed: {type(exc).__name__}: {exc}"
                request.unlink(missing_ok=True)
                temporary = request.with_suffix(".answer.tmp")
                temporary.write_text(answer, encoding="utf-8")
                temporary.replace(request.with_suffix(".answer"))
            self._stop_serving.wait(0.05)

    def close(self) -> None:
        stop = getattr(self, "_stop_serving", None)
        if stop is not None:
            stop.set()
            self._server.join(timeout=5)
        super().close()

    def served_vast_model(self) -> dict[str, Any]:
        """``vast_model`` at the run's endpoint (control.json may name another server), waiting while the server
        is unreachable, up to the run's max outage (agents/control.py): a spot GPU may be gone, a Modal server
        may be starting."""
        since = time.monotonic()
        while True:
            settings = control.read(self.analysis_dir)
            try:
                return vast_model(self.native_model, settings["endpoint"])
            except AgentError as exc:
                if "unreachable" not in str(exc) or time.monotonic() - since > settings["max_outage_minutes"] * 60:
                    raise
            time.sleep(HOLD_RETRY_SECONDS)

    def prepare(self) -> None:
        self.binary = shutil.which("opencode") or "opencode"
        instructions = self.private / "SYSTEM_PROMPT.md"
        instructions.write_text(self.system_prompt, encoding="utf-8")
        config = self.private / "opencode.json"
        served = self.served_vast_model() if self.provider == "vast" else None
        listed = True if served else image_input(self.provider, self.native_model)
        base_url = self.record_calls(served["endpoint"] if served else {"openrouter": OPENROUTER_BASE_URL,
                                                                        "nanogpt": NANOGPT_BASE_URL}[self.provider])
        # An unlisted model is assumed to take images: a refused image fails loudly,
        # a stripped one would silently leave the agent without the frame.
        self.manifest_extra = {"image_input": listed is not False,
                               "image_input_source": "self-hosted model (images checked at setup)" if served
                               else "provider model list" if listed is not None else "assumed (model not listed)",
                               **(served or {})}
        config.write_text(json.dumps(opencode_config(self.provider, self.native_model, instructions, self.pin_provider,
                                                     images=listed is not False, served=served, effort=self.effort,
                                                     base_url=base_url, lean=self.lean, temperature=self.temperature),
                                     indent=2), encoding="utf-8")
        if "qwen" in self.native_model.lower() and self.provider != "vast":
            shown = QWEN_SAMPLING["temperature"] if self.temperature is None else self.temperature
            self.manifest_extra["sampling"] = f"temperature {shown}, top_p 0.95, top_k 20 (Qwen thinking mode, set by us)"
            if self.provider == "openrouter":
                self.manifest_extra["effort_sent"] = VARIANT[self.effort]
        self.env["OPENCODE_CONFIG"] = str(config)
        self.env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
        # OpenCode caps one reply at 32k output tokens; a thinking model can spend all of it reasoning
        # and return nothing. Harness² upstream runs every OpenCode session with 64k.
        self.env["OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"] = str(OUTPUT_TOKEN_MAX)
        self.manifest_extra["output_token_max"] = OUTPUT_TOKEN_MAX
        if self.lean:
            self.manifest_extra["system_prompt"] = "ours only, in place of OpenCode's (agent.build.prompt)"
            self.manifest_extra["denied_tools"] = list(WEB_TOOLS + LEAN_DENIED_TOOLS)
        if (self.provider, self.native_model) in KNOWN_CONTEXT:
            self.manifest_extra["opencode_limit"] = {"context": KNOWN_CONTEXT[self.provider, self.native_model],
                                                     "output": OUTPUT_TOKEN_MAX}
        # Never read or write a real OpenCode install (T3 Code depends on the host one).
        for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            path = self.private / name.lower()
            path.mkdir(exist_ok=True)
            self.env[name] = str(path)
        # The caller's tools, next to OpenCode's own: global custom tools in the private config,
        # out of the agent's folder.
        tools = self.private / "xdg_config_home" / "opencode" / "tools"
        self._summarizing = self.private / "summarizing"  # exists only during a summary turn
        for tool in self.game_tools:
            tools.mkdir(parents=True, exist_ok=True)
            refused = self._summarizing if tool["name"] in SUMMARY_REFUSED_TOOLS else None
            (tools / f"{tool['name']}.ts").write_text(tool_source(tool, self.workspace, refused), encoding="utf-8")
        if self.after_tool is not None:  # set by the caller before start()
            self._requests = self.private / "after_tool"
            self._requests.mkdir(exist_ok=True)
            plugins = self.private / "xdg_config_home" / "opencode" / "plugins"
            plugins.mkdir(parents=True, exist_ok=True)
            (plugins / "after_tool.js").write_text(after_tool_plugin(self._requests), encoding="utf-8")
            self._stop_serving = threading.Event()
            self._server = threading.Thread(target=self._serve_after_tool, daemon=True)
            self._server.start()
            self.manifest_extra["after_tool"] = "plugin tool.execute.after, answered by the controller"
        if self.game_tools and PLUGIN_DIR.is_dir():
            for name in ("package.json", "package-lock.json"):
                shutil.copyfile(PLUGIN_DIR / name, tools.parent / name)
            shutil.copytree(PLUGIN_DIR / "node_modules", tools.parent / "node_modules", symlinks=True)

    def command(self, instruction: str, images: Sequence[Path]) -> list[str]:
        command = [self.binary, "run", instruction, "--format", "json", "--thinking",
                   "--dangerously-skip-permissions", "-m", f"{self.provider}/{self.native_model}",
                   "--variant", VARIANT[self.effort]]
        if self.session_id:
            command += ["--session", self.session_id]
        for image in images:
            command += ["-f", str(image)]
        return command

    def restore_context(self, messages: list[dict], images: Path, last_usage: dict | None = None) -> None:
        """Carry on a recorded conversation: import it as this session's own, so the next turn sends
        exactly those messages and OpenCode's compaction still sees all of them."""
        from agents.opencode_restore import session_export
        self.session_id = "ses_restored" + uuid4().hex[:18]
        export = self.private / "restored_session.json"
        export.write_text(json.dumps(session_export(messages, session_id=self.session_id, directory=str(self.workspace),
                                                    provider=self.provider, model=self.native_model, images=images,
                                                    last_usage=last_usage)), encoding="utf-8")
        done = subprocess.run([self.binary, "import", str(export)], cwd=self.workspace, env=self.env, text=True,
                              capture_output=True, timeout=120)
        if done.returncode != 0 or self.session_id not in done.stdout + done.stderr:
            raise AgentError(f"opencode import failed: {(done.stdout + done.stderr)[-500:]}")

    def step_finished(self, event: dict[str, Any]) -> bool:
        # OpenCode has saved the whole step, tool results included.
        return event.get("type") == "step_finish"

    def normalize(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        if event.get("sessionID"):
            self.session_id = str(event["sessionID"])
        kind = event.get("type")
        part = event.get("part") or {}
        if kind == "text":
            if part.get("synthetic"):
                # After a compaction OpenCode streams the summary, then this synthetic "Continue ..."
                # prompt, then the answer: drop the summary and the prompt from the final text.
                self._text_parts = []
                return []
            text = str(part.get("text") or "")
            self._text_parts.append(text)
            return [{"type": "message", "text": text}]
        if kind == "reasoning":
            return [{"type": "reasoning", "text": str(part.get("text") or "")}]
        if kind == "tool_use":
            # The answer is the text after the last tool call.
            self._text_parts = []
            return [self._tool_event(part)]
        if kind == "step_finish":
            tokens = part.get("tokens") or {}
            cache = tokens.get("cache") or {}
            step = usage_record(tokens.get("input"), tokens.get("output"), tokens.get("reasoning"), cache.get("read"))
            if isinstance(part.get("cost"), (int, float)):
                step["cost_usd"] = part["cost"]
            add_usage(self._usage, step)
            return []
        if kind == "error":
            error = event.get("error") or {}
            message = str((error.get("data") or {}).get("message") or error.get("name") or error or "error")
            self._turn_errors.append(message)
            return [{"type": "error", "text": message}]
        return []

    @staticmethod
    def _tool_event(part: dict[str, Any]) -> dict[str, Any]:
        name = str(part.get("tool") or "tool")
        state = part.get("state") or {}
        arguments = state.get("input") or {}
        output = state.get("output") if state.get("output") is not None else state.get("error")
        metadata = state.get("metadata") or {}
        if name == "bash":
            return {"type": "command", "text": str(arguments.get("command") or ""), "output": str(output or ""),
                    "exit_code": metadata.get("exit")}
        if name in FILE_TOOLS:
            return {"type": "file_change", "tool": name, "text": str(arguments.get("filePath") or ""),
                    "output": str(output or "")}
        return {"type": "tool", "tool": name, "text": arguments, "output": str(output or "")}


class OpenCodeLeanSession(OpenCodeSession):
    """OpenCode with the caller's system prompt in place of its own, and without its skill, to-do and
    sub-agent tools. Its loop, its other tools (bash, read, glob, grep, edit, write), the caller's
    tools and its short environment block stay."""
    agent_id = "opencode-lean"
    lean = True

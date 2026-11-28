"""``my-agent`` harness: connects our own agent (``my_agent/``) to the session interface.

The model id picks the provider: an OpenAI id (gpt-...) uses the Codex OAuth login and the
Responses API; openrouter/..., nanogpt/... and vast/... use chat completions. Keys and logins come
only from the bank (my_agent/auth/bank.py; inside a container, the entries the launcher staged).
Tools: shell, read_file, write_file on the workspace, plus the caller's ``game_tools``.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

from harnesses.base import CREDENTIAL_ENV, CliSession, TurnResult, add_usage, usage_record
from harnesses.model_provider import API_PROVIDERS, VAST_BASE_URL
from my_agent.auth.bank import NotConnected, default_bank
from my_agent.context.compaction import Compactor
from my_agent.loop.loop import Agent, DeadlineReached
from my_agent.providers.chat import ChatProvider
from my_agent.providers.codex import URL as CODEX_URL, CodexProvider
from my_agent.tools.command import command_tool
from my_agent.tools.workspace import workspace_tools


class MyAgentSession(CliSession):
    harness_id = "my-agent"
    native_tools = True
    temperature: float | None = None  # set by the caller before start(); None sends none
    compact_at: int = 0  # set by the caller before start(): input tokens that trigger compaction; 0 = never

    def prepare(self) -> None:
        bank = default_bank()
        if self.provider == "openai":
            provider: Any = CodexProvider(self.native_model, bank, url=self.record_calls(CODEX_URL))
            api = "Codex Responses API (ChatGPT login)"
        else:
            if self.provider == "vast":
                try:  # optional entry {"type": "api", "key": ..., "url": ...}; the default needs none
                    entry = bank.get("vast")
                except NotConnected:
                    entry = {}
                url = (entry.get("url") or VAST_BASE_URL).rstrip("/") + "/chat/completions"
                key = entry.get("key") or "none"
            else:
                url = API_PROVIDERS[self.provider]["origin"] + "/api/v1/chat/completions"
                key = bank.get(self.provider)["key"]
            provider = ChatProvider(self.record_calls(url), key, self.native_model, pin=self.pin_provider or None)
            api = "chat completions"
        env = {key: value for key, value in os.environ.items()
               if key not in CREDENTIAL_ENV and not key.endswith("_KEY_FILE")}
        tools = workspace_tools(self.workspace, env=env) + [
            command_tool(tool["name"], tool["description"], tool["command"], self.workspace,
                         argument=tool.get("argument"), argument_description=tool.get("argument_description", ""),
                         env=env)
            for tool in self.game_tools]
        settings: dict[str, Any] = {"effort": self.effort}
        if self.temperature is not None:
            settings["temperature"] = self.temperature
        self.agent = Agent(provider, self.system_prompt, tools, settings, on_event=self._on_event)
        self.agent.should_stop = lambda: bool(self.stop_check is not None and self.stop_check())
        if self.compact_at:
            self.agent.view = Compactor(self.agent, limit=self.compact_at)
        self.session_id = f"my-agent-{self.private.name}"
        self.manifest_extra = {"loop": "my_agent (in-process)", "api": api, "settings": settings,
                               "tools": [tool.name for tool in tools],
                               "compaction": f"summary over {self.compact_at} input tokens" if self.compact_at else "none"}

    def turn(self, instruction: str, images: Iterable[str | Path] = (), timeout: float | None = None) -> TurnResult:
        if not self.started or self.log is None:
            raise RuntimeError("Session has not been started")
        self.turn_number += 1
        number = self.turn_number
        self._text_parts, self._final_text, self._usage, self._turn_errors = [], "", {}, []
        self._events: list[dict[str, Any]] = []
        image_paths = [Path(image).resolve() for image in images]
        self.save_input(number, instruction, image_paths)
        deadline = time.monotonic() + timeout if timeout is not None else None
        timed_out, error = False, ""
        try:
            self._final_text = self.agent.run(instruction, image_paths, deadline)
        except DeadlineReached:
            timed_out = True
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            self._turn_errors.append(error)
        return self._finish_turn(number, self._events, 1 if error else 0, timed_out, error, timeout)

    def _on_event(self, kind: str, **fields: Any) -> None:
        assert self.log is not None
        number = self.turn_number

        def emit(type: str, **values: Any) -> None:
            assert self.log is not None
            self._events.append(self.log.write(turn=number, type=type, session=self.session_id, **values))

        if kind == "reply":
            reply = fields["reply"]
            usage = reply.usage
            add_usage(self._usage, usage_record(usage.get("input"), usage.get("output"), usage.get("reasoning"),
                                                usage.get("cached"), cost_usd=usage.get("cost")))
            with self.log.raw_path(number).open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"text": reply.text, "thinking": reply.thinking,
                                         "tool_calls": reply.tool_calls, "usage": usage}, default=str) + "\n")
            if reply.thinking:
                emit("reasoning", text=reply.thinking)
            if reply.text.strip():
                emit("message", text=reply.text)
        elif kind == "compaction":
            reply = fields["reply"]
            usage = reply.usage
            add_usage(self._usage, usage_record(usage.get("input"), usage.get("output"), usage.get("reasoning"),
                                                usage.get("cached"), cost_usd=usage.get("cost")))
            emit("tool", tool="compaction", text=f"last request {fields['before']} input tokens > {self.compact_at}: "
                                                 f"{fields['summarized']} messages summarized", output=reply.text)
        elif kind == "tool":
            call = fields["call"]
            emit("tool", tool=call["name"], text=call["arguments"], output=fields["result"])

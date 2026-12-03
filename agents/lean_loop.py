"""``lean-loop`` agent: our own stripped-down coding agent.

OpenCode's skeleton and nothing else from it: one persistent conversation, native tool calls,
run the tools, repeat until the model replies without a tool call. No persona, skills, to-do
list, sub-agents, LSP or compaction prompt of OpenCode's. The system prompt is exactly the
harness's. Tools: OpenCode's ``read``, ``write``, ``edit`` and ``bash`` (same names and arguments),
plus every ``game_tools`` entry as a function tool. Paths must stay inside the workspace; shell and
game-tool commands run with every credential variable removed (as in ``bare``).

Calls are streamed chat completions (urllib), sent through the session's call recorder, so
``calls/`` holds each one. OpenRouter gets the body OpenCode sends for Qwen (``max_tokens``,
``temperature``, ``top_p``, ``top_k``, ``reasoning.effort`` with max -> xhigh, ``usage.include``,
``provider`` when pinned, ``tool_choice: auto``, ``stream``); the self-hosted vLLM (``vast/<name>``)
gets the same minus ``reasoning``/``usage``/``provider``, plus ``chat_template_kwargs.reasoning_effort``
and ``stream_options.include_usage``. Old assistant thinking goes back as ``reasoning`` and
``reasoning_details`` (OpenRouter) or ``reasoning_content`` (vLLM). A picture read with ``read``
answers "Image read successfully" and is attached, after all tool results of that reply, in a user
message "Attached media from tool result:" (as OpenCode does).

Switches (class attributes). Each may be overridden by the environment variable
``LEAN_LOOP_<NAME>`` (e.g. ``LEAN_LOOP_KEEP_THINKING=0``), read in ``prepare()``; a value the
caller sets on the session before ``start()`` (as ``agentic.play`` does with ``temperature``) wins:

- ``temperature`` (1), ``top_p`` (0.95), ``top_k`` (20), ``max_tokens`` (64000): sent in every call.
- ``keep_thinking`` (-1): old thinking sent back: -1 all (as OpenCode), 0 none, N only the last N
  assistant messages.
- ``keep_images`` (-1): pictures sent: -1 all (as OpenCode), N only the newest N; older ones become
  the text "[earlier picture omitted]".
- ``shell`` (true): offer the ``bash`` tool (``LEAN_LOOP_SHELL=0`` removes it).
- ``context_limit`` (160000; 0 = off): when the last call's prompt tokens exceed it, the history is
  summarized before the next call (``summary_prompt``, or a short default) and replaced by the system
  prompt plus "Summary of the session so far: ... Continue.". A ``summary`` event records it.
  ``request_summary(prompt, then)`` asks for the same before the next call whatever the size (e.g. the
  planner harness at a new level), with ``prompt``; the text ``then()`` returns then goes after the summary
  (``then()`` is read just before the summary call). A request that answers HTTP 400 because the prompt is
  over the model's context is followed by the same summary (only when ``context_limit`` is on); a summary
  call that is itself too long is retried on the newer half of the history. A failed summary (an error, an
  empty text, or ``then()`` raising) does not end the turn: an ``error`` event records it, it is tried again
  before the next call (not right after a failure at the turn's start), and after 2 failures in a row the
  request is dropped and the session goes on without it (a summary for ``context_limit`` is then next tried
  once the prompt has grown by a tenth of the limit). Two exceptions end the turn: a summary whose thinking
  passes ``thinking_fail_limit``, and a history over the model's context (HTTP 400) whose summary failed
  twice; there the summary, never the over-long step, is what is tried again. A summary asked for while the
  history holds only the system prompt costs no call: ``then()``'s text simply follows as a user message.
- ``summary_tools`` (true): a summary call offers the tools (tool_choice auto), so the model may update its
  files first; ``summary_refused_tools`` (``do``) are answered with a refusal, so the board does not change; the
  summary is its first reply without a tool call (at most ``SUMMARY_STEPS`` tool steps), and these steps are
  dropped with the history. Off (``LEAN_LOOP_SUMMARY_TOOLS=0``): one call with tool_choice none, as before
  2 Dec 2026, when Qwen's tool calls in that call were dropped by vLLM and left the summary empty.
- ``thinking_fail_limit`` (0 = off): stop reading a reply once its thinking exceeds this many tokens
  (estimated at 5 characters per token, so a cut is never early) and end the turn with an error that
  starts ``thinking_over_limit``.

Every tool result, and separately the text ``after_tool`` appends to it, is cut to 50,000 characters
(head and tail kept; ``bash`` output is already cut to 16,000). A reply must end with ``[DONE]`` or a finish
reason; a stream that stops without either is retried like a dropped connection. A reply cut at
``max_tokens`` (finish reason ``length``) is kept as it is, and an ``error`` event says so. A provider error
chunk with a transient code (429, 5xx) before anything else of the reply is retried too. Replies cut on our
side (thinking limit, timeout, broken stream) are counted in the turn's usage as ``cut_replies`` and
``cut_reply_chars``, with their token usage when the provider had already sent it (it usually comes last).
A caller's ``stop_check`` is asked after each step's tool results; True ends the turn there, as in base.py.

Capabilities: ``after_tool`` (``self.after_tool(name, arguments, output)`` runs after every tool
call; a returned string is appended to that tool's output), ``context_summary`` (above) and
``restore_context``: ``restore_conversation(messages, images)`` after ``start()`` goes on from a recorded
request of an earlier run (e.g. to extend a finished run); its prompt size is estimated, so an over-limit
history is summarized before the first call. (OpenCode's own ``restore_context(messages, images, usage)``
method is a different entry point; the capability name is the same.)
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable

from agents.bare import MAX_STEPS_PER_TURN, OUTPUT_HEAD, OUTPUT_TAIL, BareSession
from agents.base import (CREDENTIAL_ENV, AgentError, CliSession, TurnResult, add_usage, kill_tree, truncate,
                         usage_record)
from agents.chat import (EFFORT_SENT, TRANSIENT_STATUS, ProviderError, image_part, image_type, provider_key,
                         provider_routing)
from agents.model_provider import VAST_BASE_URL

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
CHARS_PER_TOKEN = 5
READ_LINES = 2000
BASH_DEFAULT_MS, BASH_MAX_MS = 120_000, 600_000
GAME_TOOL_SECONDS = 600
TOOL_OUTPUT_CHARS = 50_000  # every tool result, and an after_tool text, is cut to this (head and tail kept)
# An HTTP 400 whose text says the prompt is longer than the model's context (vLLM, OpenRouter wordings).
CONTEXT_FULL = re.compile(r"context length|context window|context_length_exceeded|prompt is too long|"
                          r"input is too long|too many tokens", re.IGNORECASE)
ESTIMATE_CHARS_PER_TOKEN, ESTIMATE_PICTURE_TOKENS = 4, 1_000  # a restored history's size, rather over than under
SUMMARY_ATTEMPTS = 2  # failed summaries in a row before a request is dropped
OMITTED_PICTURE = "[earlier picture omitted]"
MEDIA_NOTE = "Attached media from tool result:"
DEFAULT_SUMMARY_PROMPT = (
    "Your context is full. Write a short summary for yourself to continue from: what you have learned about "
    "the game's rules and goal, the current state, and what you were trying. No planning and no move search.")
SUMMARY_HEAD = "Summary of the session so far:\n"
SUMMARY_STEPS = 12  # tool steps a summary may take before its text (summary_tools)
SUMMARY_REFUSED = "Not during the summary: write the summary first; the game goes on after it."
SAVED_IMAGE = re.compile(r"\[image saved as ([^\]/\\]+)\]")  # agents/recorder.py IMAGE_NOTE


def _flag(value: str) -> bool:
    return value.strip().lower() not in ("0", "false", "no", "off")


SWITCHES = {"temperature": float, "top_p": float, "top_k": int, "max_tokens": int, "keep_thinking": int,
            "keep_images": int, "shell": _flag, "context_limit": int, "thinking_fail_limit": int,
            "summary_tools": _flag}


def _function(name: str, description: str, properties: dict, required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


FILE_TOOLS = [
    _function("read", "Read a file (or list a directory) in your folder. A PNG or JPEG picture is shown to you.", {
        "filePath": {"type": "string", "description": "The path of the file or directory to read"},
        "offset": {"type": "integer", "description": "The line number to start reading from (1-indexed)"},
        "limit": {"type": "integer", "description": f"The maximum number of lines to read (defaults to {READ_LINES})"},
    }, ["filePath"]),
    _function("write", "Create or overwrite a file in your folder.", {
        "filePath": {"type": "string", "description": "The path of the file to write"},
        "content": {"type": "string", "description": "The content to write to the file"},
    }, ["filePath", "content"]),
    _function("edit", "Replace oldString with newString in a file. oldString must occur exactly once unless "
                      "replaceAll is true.", {
        "filePath": {"type": "string", "description": "The path of the file to modify"},
        "oldString": {"type": "string", "description": "The text to replace"},
        "newString": {"type": "string", "description": "The text to replace it with"},
        "replaceAll": {"type": "boolean", "description": "Replace all occurrences of oldString (default false)"},
    }, ["filePath", "oldString", "newString"]),
]
BASH_TOOL = _function("bash", "Run a shell command in your folder and return its exit code and output.", {
    "command": {"type": "string", "description": "The command to execute"},
    "timeout": {"type": "integer", "description": f"Optional timeout in milliseconds (default {BASH_DEFAULT_MS})"},
}, ["command"])


def _status(error: Any) -> int | None:
    """The HTTP-like code of a provider error chunk (``{"code": 502, ...}``), if it has one."""
    try:
        return int(error.get("code")) if isinstance(error, dict) else None
    except (TypeError, ValueError):
        return None


OMITTED_HISTORY = {"role": "user", "content": "[The earlier part of this session is omitted: it did not fit the context.]"}


def _newer_half(messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The system message, a note, and the newer half of the rest, cut between whole steps (a tool call stays
    with its results); None when there is nothing left to drop. An earlier note is not counted, so halving
    always shrinks and ends."""
    groups: list[list[dict[str, Any]]] = []
    for message in messages[1:]:
        if message == OMITTED_HISTORY:
            continue
        if message.get("role") != "tool" or not groups:
            groups.append([])
        groups[-1].append(message)
    if len(groups) < 2:
        return None
    return [messages[0], dict(OMITTED_HISTORY)] + [message for group in groups[len(groups) // 2:] for message in group]


class _Transient(Exception):
    """A failure worth another attempt: nothing of the reply has been received yet."""


class _ContextFull(AgentError):
    """HTTP 400: the request is longer than the model's context."""


class _Timeout(Exception):
    pass


class ThinkingOverLimit(Exception):
    pass


class _Reply:
    """One streamed reply, accumulated chunk by chunk."""

    def __init__(self) -> None:
        self.received = False
        self.content = ""
        self.reasoning = ""
        self.details: dict[Any, dict] = {}
        self.calls: dict[Any, dict] = {}
        self.usage: dict[str, Any] | None = None
        self.provider = ""
        self.finish_reason = None
        self.done = False  # the stream ended with [DONE]

    def feed(self, chunk: dict[str, Any]) -> None:
        if chunk.get("provider"):
            self.provider = str(chunk["provider"])
        if isinstance(chunk.get("usage"), dict):
            self.usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or choice.get("message") or {}
            self.finish_reason = choice.get("finish_reason") or self.finish_reason
            self.content += delta.get("content") or ""
            reasoning = delta.get("reasoning") or delta.get("reasoning_content") or ""
            details = delta.get("reasoning_details") or []
            if not reasoning:  # thinking sent only as details still counts toward the limit
                reasoning = "".join(str(item.get("text") or "") for item in details if isinstance(item, dict))
            self.reasoning += reasoning
            for item in details:
                if not isinstance(item, dict):
                    continue
                entry = self.details.get(item.get("index", 0))
                if entry is None:
                    self.details[item.get("index", 0)] = dict(item)
                    continue
                for key, value in item.items():
                    if key == "text" and isinstance(value, str):
                        entry["text"] = str(entry.get("text") or "") + value
                    elif value is not None:
                        entry[key] = value
            for call in delta.get("tool_calls") or []:
                entry = self.calls.setdefault(call.get("index", len(self.calls)), {"id": "", "name": "", "arguments": ""})
                function = call.get("function") or {}
                entry["id"] = call.get("id") or entry["id"]
                entry["name"] += function.get("name") or ""
                entry["arguments"] += function.get("arguments") or ""

    def message(self, sequence: int) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": self.content}
        if self.calls:
            message["tool_calls"] = [{"id": call["id"] or f"call-{sequence}-{n}", "type": "function",
                                      "function": {"name": call["name"], "arguments": call["arguments"]}}
                                     for n, call in enumerate(self.calls.values())]
        if self.reasoning:
            message["reasoning"] = self.reasoning
        if self.details:
            message["reasoning_details"] = list(self.details.values())
        return message


class LeanLoopSession(CliSession):
    agent_id = "lean-loop"
    native_tools = True
    capabilities = frozenset({"after_tool", "context_summary", "restore_context"})
    temperature: float = 1
    top_p = 0.95
    top_k = 20
    max_tokens = 64_000
    keep_thinking = -1
    keep_images = -1
    shell = True
    context_limit = 160_000
    thinking_fail_limit = 0
    summary_tools = True
    summary_refused_tools = ("do",)  # answered with SUMMARY_REFUSED during a summary: the board stays as then() saw it
    max_attempts = 6
    retry_wait = 2.0  # seconds before the first retry, doubled each time (at most 30 s)
    request_timeout = 900.0

    # Shared with bare: the workspace path check and the shell used for ``bash``.
    _workspace_path = BareSession._workspace_path
    shell_command = BareSession.shell_command

    def prepare(self) -> None:
        for name, kind in SWITCHES.items():
            value = os.environ.get(f"LEAN_LOOP_{name.upper()}", "").strip()
            if value and name not in self.__dict__:  # a value the caller set wins
                try:
                    setattr(self, name, kind(value))
                except ValueError:
                    raise AgentError(f"LEAN_LOOP_{name.upper()}={value!r} is not a valid {name}") from None
        if self.provider == "openrouter":
            try:
                self._key = provider_key("openrouter")
            except ProviderError as exc:
                raise AgentError(str(exc)) from None
            upstream = OPENROUTER_URL
        elif self.provider == "vast":
            self._key = "unused"
            upstream = (os.environ.get("VAST_LLM_BASE_URL") or VAST_BASE_URL).rstrip("/") + "/chat/completions"
        elif self.provider == "anthropic":  # the Claude API directly: agents/lean_loop_anthropic.py
            from agents.lean_loop_anthropic import ANTHROPIC_URL
            try:
                self._key = provider_key("anthropic")
            except ProviderError as exc:
                raise AgentError(str(exc)) from None
            upstream = ANTHROPIC_URL
        else:
            raise AgentError(f"lean-loop runs openrouter/..., vast/... and anthropic/... models, not {self.provider}")
        self.api_url = self.record_calls(upstream)
        self.session_id = f"lean-loop-{self.private.name}"
        self.shell_env = {key: value for key, value in os.environ.items()
                          if key not in CREDENTIAL_ENV and not key.endswith("_KEY_FILE")}
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": self.system_prompt}]
        self._game = {tool["name"]: tool for tool in self.game_tools}
        self.tools = [tool for tool in FILE_TOOLS] + ([BASH_TOOL] if self.shell else []) + [
            self._game_spec(tool) for tool in self.game_tools]
        self.images = self.private / "images"
        self.images.mkdir(exist_ok=True)
        self._last_prompt_tokens = 0
        self._sequence = 0
        self.summaries = 0
        self._summary_request: tuple[str, Any] | None = None
        self._summary_failures = 0
        self._summary_after = 0  # after a dropped context_limit summary: the prompt size that tries again
        self._overflowed = False  # the last step call was refused as over the context: summarize first
        self._stream_timeout = self.request_timeout
        self._finish_reason = None
        self.manifest_extra = {
            "endpoint": upstream, "system_prompt": "the harness's, exactly as given",
            "sampling": {"temperature": self.temperature, "top_p": self.top_p, "top_k": self.top_k,
                         "max_tokens": self.max_tokens},
            "effort_sent": self.effort if self.provider == "anthropic" else EFFORT_SENT[self.effort],
            "switches": {"keep_thinking": self.keep_thinking, "keep_images": self.keep_images, "shell": self.shell,
                         "context_limit": self.context_limit, "thinking_fail_limit": self.thinking_fail_limit,
                         "summary_tools": self.summary_tools},
            "tools": [tool["function"]["name"] for tool in self.tools],
        }
        if self.provider == "anthropic":  # the API refuses sampling settings; thinking is adaptive
            self.manifest_extra["sampling"] = {"max_tokens": self.max_tokens, "thinking": "adaptive, summarized"}

    @staticmethod
    def _game_spec(tool: dict[str, Any]) -> dict[str, Any]:
        if tool.get("argument"):
            properties = {tool["argument"]: {"type": "string", "description": tool.get("argument_description", "")}}
            return _function(tool["name"], tool["description"], properties, [tool["argument"]])
        return _function(tool["name"], tool["description"], {}, [])

    # -- turns ---------------------------------------------------------------------
    def turn(self, instruction: str, images: Iterable[str | Path] = (), timeout: float | None = None) -> TurnResult:
        if not self.started or self.log is None:
            raise AgentError("Session has not been started")
        self.turn_number += 1
        number = self.turn_number
        self._text_parts, self._final_text, self._usage, self._turn_errors = [], "", {}, []
        events: list[dict[str, Any]] = []
        raw = self.log.raw_path(number)
        deadline = time.monotonic() + timeout if timeout is not None else float("inf")

        def emit(kind: str, **fields: Any) -> None:
            assert self.log is not None
            events.append(self.log.write(turn=number, type=kind, session=self.session_id, **fields))

        image_paths = [Path(image).resolve() for image in images]
        self.save_input(number, instruction, image_paths)
        timed_out, error = False, ""
        try:
            failed_at_start = self._summarize_if_full(emit, raw, deadline)  # before the new message, kept verbatim
            content: Any = instruction
            if image_paths:
                content = [{"type": "text", "text": instruction},
                           *[self._keep_picture(path.read_bytes()) for path in image_paths]]
                for path in image_paths:
                    emit("image", text=str(path))
            self.messages.append({"role": "user", "content": content})
            for step in range(MAX_STEPS_PER_TURN):
                # A summary that just failed at the turn's start waits for the next step (no paid attempt back to
                # back), unless the history is over the context: then the summary is tried again, never the step.
                if not (step == 0 and failed_at_start and not self._overflowed):
                    if self._summarize_if_full(emit, raw, deadline) and self._overflowed:
                        continue
                try:
                    reply = self._call(self._view(self.messages), deadline, raw)
                except _ContextFull:
                    if self.context_limit <= 0 or self._overflowed:
                        raise
                    self._overflowed = True  # summarized before the next call, whatever the token count
                    continue
                self._overflowed = False
                self.messages.append(reply)
                if reply.get("reasoning"):
                    emit("reasoning", text=reply["reasoning"])
                if reply["content"].strip():
                    emit("message", text=reply["content"])
                if self._finish_reason == "length":
                    emit("error", text=f"the reply reached max_tokens ({self.max_tokens}) and was cut off "
                                       "(finish reason length); it is kept as it is", finish_reason="length")
                self._final_text = reply["content"]
                if not reply.get("tool_calls"):
                    break
                media: list[dict[str, Any]] = []
                calls = reply["tool_calls"]
                try:
                    for index, call in enumerate(calls):  # every call gets its result before anything else
                        try:
                            output, picture = self._run_tool(emit, call, deadline)
                        except Exception as exc:  # e.g. a failing after_tool hook: still answer every call
                            for rest in calls[index:]:
                                self.messages.append({"role": "tool", "tool_call_id": rest["id"], "name": rest["function"]["name"],
                                                      "content": f"Error: the tool call failed: {type(exc).__name__}: {exc}"})
                            raise
                        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": output,
                                              "name": call["function"]["name"]})
                        if picture is not None:
                            media.append(picture)
                finally:
                    if media:
                        self.messages.append({"role": "user", "content": [{"type": "text", "text": MEDIA_NOTE}, *media]})
                if self.stop_check is not None and self.stop_check():  # the caller's goal is met: end here
                    break
        except _Timeout:
            timed_out = True
        except ThinkingOverLimit as exc:
            error = str(exc)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        if error:
            self._turn_errors.append(error)
        return self._finish_turn(number, events, 1 if error else 0, timed_out, error, timeout)

    def request_summary(self, prompt: str, then=None) -> None:
        self._summary_request = (prompt, then)

    def restore_conversation(self, messages: list[dict[str, Any]], images: Path) -> int:
        """Go on from a recorded conversation: ``messages`` as one recorded request sent them (calls/NNNN.json,
        thinking included), its pictures saved in ``images`` ("[image saved as NAME]"). The system prompt stays
        this session's. vLLM's ``reasoning_content`` becomes ``reasoning``, so ``keep_thinking`` applies to it.
        The prompt size is estimated, so an over-limit history is summarized before the first call. Returns how
        many messages were restored."""
        restored = []
        for message in messages[1:]:
            out = dict(message)
            if out.get("role") == "assistant" and "reasoning_content" in out:
                thinking = out.pop("reasoning_content")
                if thinking and not out.get("reasoning"):
                    out["reasoning"] = thinking
            if isinstance(out.get("content"), list):
                parts = []
                for part in out["content"]:
                    url = str((part.get("image_url") or {}).get("url", "")) if part.get("type") == "image_url" else ""
                    saved = SAVED_IMAGE.fullmatch(url)
                    if saved:
                        parts.append(self._keep_picture((Path(images) / saved[1]).read_bytes()))
                    elif url.startswith("data:") and ";base64," in url:
                        parts.append(self._keep_picture(base64.b64decode(url.split(";base64,", 1)[1])))
                    else:
                        parts.append(part)
                out["content"] = parts
            restored.append(out)
        self.messages = [self.messages[0]] + restored
        self._last_prompt_tokens = self._estimate_tokens(self.messages)
        return len(restored)

    def _estimate_tokens(self, messages: list[dict[str, Any]]) -> int:
        """The prompt size of ``messages`` as sent, estimated rather over than under (4 characters per token,
        1000 tokens per picture)."""
        size = pictures = 0
        for message in self._view(messages):
            out = dict(message)
            if isinstance(out.get("content"), list):
                pictures += sum(1 for part in out["content"] if part.get("type") == "image_url")
                out["content"] = [part for part in out["content"] if part.get("type") != "image_url"]
            if out.get("reasoning"):
                out.pop("reasoning_details", None)  # the same thinking twice
            size += len(json.dumps(out, ensure_ascii=False))
        return size // ESTIMATE_CHARS_PER_TOKEN + ESTIMATE_PICTURE_TOKENS * pictures

    def _summarize_if_full(self, emit, raw: Path, deadline: float) -> bool:
        """Replace the history by a summary once the last call's prompt passed ``context_limit``, when the last
        call was refused as over the context, or when one was requested (``request_summary``). Returns True when
        a summary was tried and failed. A failure is recorded, not raised, except the turn's timeout, a summary
        over ``thinking_fail_limit``, and a history over the context whose summary failed ``SUMMARY_ATTEMPTS``
        times (then the turn ends with that error): see the module docstring."""
        before = self._last_prompt_tokens
        request = self._summary_request
        overflowed = self._overflowed
        limit = max(self.context_limit, self._summary_after)  # raised after a dropped summary
        if request is None and not overflowed and (self.context_limit <= 0 or before <= limit):
            return False
        reason = "requested" if request else "context_error" if overflowed else "context_limit"
        prompt = request[0] if request else (self.summary_prompt or DEFAULT_SUMMARY_PROMPT)
        try:
            after = str(request[1]() or "").strip() if request and request[1] else ""  # before the paid call
            if len(self.messages) == 1:  # nothing to summarize yet: no paid call; then()'s text still follows
                if after:
                    self.messages.append({"role": "user", "content": after})
                self._summary_request, self._summary_failures, self._last_prompt_tokens = None, 0, 0
                return False
            history = self.messages
            while True:
                try:
                    summary = self._summary_reply(emit, history, prompt, deadline, raw)
                    break
                except _ContextFull:
                    history = _newer_half(history)
                    if history is None:
                        raise
            if not summary:
                raise AgentError("the context summary came back without text")
        except (_Timeout, ThinkingOverLimit):
            raise
        except Exception as exc:
            self._summary_failures += 1
            dropped = self._summary_failures >= SUMMARY_ATTEMPTS
            failure = f"context summary failed ({type(exc).__name__}: {exc})"
            if dropped:
                self._summary_request, self._summary_failures, self._overflowed = None, 0, False
                if reason == "context_limit":  # not again until the prompt has grown by a tenth of the limit
                    self._summary_after = before + max(1, self.context_limit // 10)
            if dropped and reason == "context_error":  # the step cannot be sent without it: the turn ends
                emit("error", text=f"{failure}; the history is over the model's context, so the turn ends",
                     reason=reason)
                raise AgentError(f"the request is over the model's context and its summary failed "
                                 f"{SUMMARY_ATTEMPTS} times: {type(exc).__name__}: {exc}") from None
            emit("error", text=failure + ("; going on without it" if dropped else
                                          "; it is tried again before the next call"), reason=reason)
            return True
        replaced = len(self.messages) - 1
        self.messages = [self.messages[0], {"role": "user", "content": SUMMARY_HEAD + summary
                                            + (f"\n\n{after}" if after else "") + "\n\nContinue."}]
        self._summary_request, self._summary_failures, self._overflowed = None, 0, False
        self._last_prompt_tokens = self._summary_after = 0
        self.summaries += 1
        emit("summary", text=summary, prompt_tokens=before, messages_replaced=replaced, number=self.summaries,
             reason=reason)
        return False

    def _summary_reply(self, emit, history: list[dict[str, Any]], prompt: str, deadline: float, raw: Path) -> str:
        """The summary's text. With ``summary_tools`` the model may use its tools first (e.g. to update its files;
        ``summary_refused_tools`` are answered with a refusal) and the summary is its first reply without a tool
        call; these steps are not kept, as the history is replaced. Without it, one call with tool_choice none."""
        messages = history + [{"role": "user", "content": prompt}]
        if not self.summary_tools:
            return self._call(self._view(messages), deadline, raw, tool_choice="none", kind="summary")["content"].strip()
        for _ in range(SUMMARY_STEPS):
            reply = self._call(self._view(messages), deadline, raw, kind="summary")
            messages.append(reply)
            if not reply.get("tool_calls"):
                return reply["content"].strip()
            media: list[dict[str, Any]] = []
            for call in reply["tool_calls"]:
                name = str(call["function"].get("name") or "")
                output, picture = ((SUMMARY_REFUSED, None) if name in self.summary_refused_tools
                                   else self._run_tool(emit, call, deadline))
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": output, "name": name})
                if picture is not None:
                    media.append(picture)
            if media:
                messages.append({"role": "user", "content": [{"type": "text", "text": MEDIA_NOTE}, *media]})
        raise AgentError(f"the context summary took {SUMMARY_STEPS} tool steps without its text")

    # -- what is sent --------------------------------------------------------------
    def _view(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The history as sent: old thinking and pictures kept per ``keep_thinking``/``keep_images``."""
        assistants = [i for i, message in enumerate(messages) if message.get("role") == "assistant"]
        thinking = set(assistants if self.keep_thinking < 0 else assistants[-self.keep_thinking:] if self.keep_thinking else [])
        pictures = [(i, j) for i, message in enumerate(messages) if isinstance(message.get("content"), list)
                    for j, part in enumerate(message["content"]) if part.get("type") == "image_path"]
        shown = set(pictures if self.keep_images < 0 else pictures[-self.keep_images:] if self.keep_images else [])
        view = []
        for i, message in enumerate(messages):
            out = dict(message)
            if out.get("role") == "assistant":
                reasoning = out.pop("reasoning", None)
                reasoning = out.pop("reasoning_content", None) or reasoning  # a vLLM recording
                details = out.pop("reasoning_details", None)
                if i in thinking and reasoning and self.provider == "vast":
                    out["reasoning_content"] = reasoning
                elif i in thinking:
                    if reasoning:
                        out["reasoning"] = reasoning
                    if details:
                        out["reasoning_details"] = details
            if isinstance(out.get("content"), list):
                out["content"] = [part if part.get("type") != "image_path"
                                  else self._image_url(part["path"]) if (i, j) in shown
                                  else {"type": "text", "text": OMITTED_PICTURE}
                                  for j, part in enumerate(out["content"])]
            view.append(out)
        return view

    @staticmethod
    def _image_url(path: str) -> dict[str, Any]:
        data = Path(path).read_bytes()
        mime = (image_type(data) or ("image/png", ""))[0]
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(data).decode("ascii")}}

    def _keep_picture(self, data: bytes) -> dict[str, Any]:
        """A copy of the picture as it is now (frame.png changes after every move), as a history placeholder."""
        suffix = (image_type(data) or ("", ".png"))[1]
        path = self.images / f"{len(list(self.images.iterdir())) + 1:04d}{suffix}"
        path.write_bytes(data)
        return image_part(path)

    def _body(self, messages: list[dict[str, Any]], tool_choice: str) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.native_model, "max_tokens": self.max_tokens,
                                "temperature": self.temperature, "top_p": self.top_p, "top_k": self.top_k,
                                "messages": messages}
        effort = EFFORT_SENT[self.effort]
        if self.provider == "openrouter":
            body["reasoning"] = {"effort": effort}
            body["usage"] = {"include": True}
            if self.pin_provider:
                body["provider"] = provider_routing(self.pin_provider)
        body.update(tools=self.tools, tool_choice=tool_choice, stream=True)
        if self.provider == "vast":
            body["stream_options"] = {"include_usage": True}
            body["chat_template_kwargs"] = {"reasoning_effort": effort}
        return body

    # -- calls ---------------------------------------------------------------------
    def _open_stream(self, payload: bytes):
        """POST one request; the open response yields the reply's lines (tests replace this). The socket timeout
        is ``_stream_timeout``: ``request_timeout``, or less when the turn's deadline is nearer."""
        request = urllib.request.Request(self.api_url, data=payload, method="POST", headers={
            "Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
            "Accept": "text/event-stream", "X-Title": "lean-loop"})
        return urllib.request.urlopen(request, timeout=self._stream_timeout)

    def _call(self, messages: list[dict[str, Any]], deadline: float, raw: Path, tool_choice: str = "auto",
              kind: str = "step") -> dict[str, Any]:
        """One model call, streamed; transient failures are retried while nothing has been received."""
        if self.provider == "anthropic":
            from agents import lean_loop_anthropic
            return lean_loop_anthropic.call(self, messages, deadline, raw, tool_choice, kind)
        self._sequence += 1
        payload = json.dumps(self._body(messages, tool_choice)).encode("utf-8")
        retries: list[str] = []
        for attempt in range(1, self.max_attempts + 1):
            if time.monotonic() >= deadline:
                raise _Timeout()
            reply = _Reply()
            self._stream_timeout = max(1.0, min(self.request_timeout, deadline - time.monotonic()))
            try:
                stream = self._open_stream(payload)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:1000]
                if exc.code == 400 and CONTEXT_FULL.search(detail):
                    raise _ContextFull(f"HTTP {exc.code}: {detail}") from None
                if exc.code not in TRANSIENT_STATUS:
                    raise AgentError(f"HTTP {exc.code}: {detail}") from None
                retries.append(f"HTTP {exc.code}: {detail[:300]}")
            except OSError as exc:  # connection refused/reset, DNS, socket timeout (URLError is an OSError)
                if time.monotonic() >= deadline:
                    raise _Timeout() from None
                retries.append(f"{type(exc).__name__}: {exc}")
            else:
                try:
                    self._read(stream, reply, deadline)
                    if not reply.received:
                        retries.append("empty reply")
                    elif reply.done or reply.finish_reason:
                        break
                    else:  # billed, but incomplete: as a dropped connection before the end
                        self._count_cut(reply)
                        retries.append("the reply broke off: the stream ended without [DONE] or a finish reason")
                except _Transient as exc:
                    retries.append(str(exc))
                except (_Timeout, ThinkingOverLimit, AgentError):
                    self._count_cut(reply)
                    raise
                except (OSError, http.client.HTTPException, ValueError) as exc:
                    self._count_cut(reply)
                    if time.monotonic() >= deadline:
                        raise _Timeout() from None
                    if reply.received:
                        raise AgentError(f"the reply broke off: {type(exc).__name__}: {exc}") from None
                    retries.append(f"{type(exc).__name__}: {exc}")
                finally:
                    close = getattr(stream, "close", None)
                    if close is not None:
                        close()
            if attempt == self.max_attempts:
                raise AgentError(f"model call failed after {attempt} attempts: {retries[-1]}")
            time.sleep(max(0.0, min(30.0, self.retry_wait * 2 ** (attempt - 1), deadline - time.monotonic())))
        message = reply.message(self._sequence)
        usage = reply.usage or {}
        self._add_usage(usage)
        if usage.get("prompt_tokens"):
            self._last_prompt_tokens = int(usage["prompt_tokens"])
        self._finish_reason = reply.finish_reason
        with raw.open("a", encoding="utf-8") as stream_log:
            stream_log.write(json.dumps({"call": kind, "reply": message, "usage": reply.usage, "provider": reply.provider,
                                         "finish_reason": reply.finish_reason, "retries": retries}, default=str) + "\n")
        return message

    def _add_usage(self, usage: dict[str, Any]) -> None:
        details = usage.get("completion_tokens_details") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        add_usage(self._usage, usage_record(usage.get("prompt_tokens"), usage.get("completion_tokens"),
                                            details.get("reasoning_tokens"), prompt_details.get("cached_tokens"),
                                            cost_usd=usage.get("cost")))

    def _count_cut(self, reply: _Reply) -> None:
        """A reply that was received in part is billed: count it, with its usage if the provider sent it."""
        if not reply.received:
            return
        add_usage(self._usage, {"cut_replies": 1, "cut_reply_chars": len(reply.reasoning) + len(reply.content)})
        if reply.usage:
            self._add_usage(reply.usage)

    def _read(self, stream, reply: _Reply, deadline: float) -> None:
        for raw_line in stream:
            if time.monotonic() >= deadline:
                raise _Timeout()
            line = (raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)).strip()
            if not line.startswith("data:"):  # blank lines and ": OPENROUTER PROCESSING" comments
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                reply.done = True
                break
            chunk = json.loads(data)
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                error = chunk["error"]
                text = f"provider error: {json.dumps(error)[:1000]}"
                if not reply.received and _status(error) in TRANSIENT_STATUS:  # e.g. 429/502 before any content
                    raise _Transient(text)
                raise AgentError(text)
            reply.received = True
            reply.feed(chunk)
            if self.thinking_fail_limit and len(reply.reasoning) / CHARS_PER_TOKEN > self.thinking_fail_limit:
                raise ThinkingOverLimit(
                    f"thinking_over_limit: the reply's thinking passed {self.thinking_fail_limit} tokens "
                    f"(about {len(reply.reasoning)} characters at {CHARS_PER_TOKEN} per token); the reply was cut")

    # -- tools ---------------------------------------------------------------------
    def _run_tool(self, emit, call: dict[str, Any], deadline: float) -> tuple[str, dict | None]:
        name = str(call["function"].get("name") or "")
        raw_arguments = call["function"].get("arguments") or ""
        arguments: dict[str, Any] = {}
        picture, failed, exit_code = None, False, None
        try:
            parsed = json.loads(raw_arguments) if raw_arguments.strip() else {}
            if not isinstance(parsed, dict):
                raise ValueError("the arguments must be a JSON object")
            arguments = parsed
            if name in self._game:
                output = self._game_tool(self._game[name], arguments, deadline)
            elif name == "read":
                output, picture = self._read_file(arguments)
            elif name == "write":
                output = self._write_file(arguments)
            elif name == "edit":
                output = self._edit_file(arguments)
            elif name == "bash" and self.shell:
                output, exit_code = self._bash(str(arguments["command"]), arguments.get("timeout"), deadline)
            else:
                raise ValueError(f"unknown tool {name!r}")
        except KeyError as exc:
            output, failed = f"Error: missing argument {exc}", True
        except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
            output, failed = f"Error: {exc}", True
        output = truncate(output, TOOL_OUTPUT_CHARS)
        if self.after_tool is not None:
            extra = self.after_tool(name, arguments, output)
            if extra:
                output = f"{output}\n\n{truncate(str(extra), TOOL_OUTPUT_CHARS)}"
        if name == "bash" and not failed:
            emit("command", text=str(arguments.get("command", "")), output=output, exit_code=exit_code)
        elif name in ("write", "edit") and not failed:
            emit("file_change", tool=name, text=str(arguments.get("filePath", "")), output=output)
        else:
            emit("tool", tool=name or "unknown", text=arguments or raw_arguments[:2000], output=output,
                 exit_code=1 if failed else None)
        if picture is not None:
            emit("image", tool="read", text=str(arguments.get("filePath", "")))
        return output, picture

    def _game_tool(self, tool: dict[str, Any], arguments: dict[str, Any], deadline: float) -> str:
        command = [str(part) for part in tool["command"]]
        if tool.get("argument"):
            command.append(str(arguments[tool["argument"]]))
        seconds = max(1.0, min(GAME_TOOL_SECONDS, deadline - time.monotonic()))
        # Its own process group, so a timeout kills everything it started (as bash does).
        process = subprocess.Popen(command, cwd=self.workspace, env=self.shell_env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=os.name != "nt")
        try:
            stdout, stderr = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            kill_tree(process)
            try:
                process.communicate(timeout=30)
            except subprocess.TimeoutExpired:  # a pipe still held open somewhere: give up on its output
                pass
            raise subprocess.TimeoutExpired(command, seconds) from None
        return (stdout.decode("utf-8", errors="replace") + stderr.decode("utf-8", errors="replace")).strip()

    def _read_file(self, arguments: dict[str, Any]) -> tuple[str, dict | None]:
        path = self._workspace_path(str(arguments["filePath"]))
        if path.is_dir():
            return "\n".join(sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir())), None
        data = path.read_bytes()
        if image_type(data):
            return "Image read successfully", self._keep_picture(data)
        lines = data.decode("utf-8", errors="replace").splitlines(keepends=True)
        start = max(1, int(arguments.get("offset") or 1)) - 1
        count = int(arguments.get("limit") or READ_LINES)
        text = "".join(lines[start:start + count])
        if start + count < len(lines):
            text += f"\n(lines {start + 1}-{start + count} of {len(lines)}; read more with offset)"
        return text, None

    def _write_file(self, arguments: dict[str, Any]) -> str:
        path = self._workspace_path(str(arguments["filePath"]))
        content = str(arguments["content"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return "Wrote file successfully."

    def _edit_file(self, arguments: dict[str, Any]) -> str:
        path = self._workspace_path(str(arguments["filePath"]))
        old, new = str(arguments["oldString"]), str(arguments["newString"])
        if not old:
            raise ValueError("oldString is empty")
        if old == new:
            raise ValueError("oldString and newString are the same")
        text = path.read_text(encoding="utf-8")
        found = text.count(old)
        if not found:
            raise ValueError("oldString not found in the file")
        if found > 1 and not arguments.get("replaceAll"):
            raise ValueError(f"oldString occurs {found} times; give more context or set replaceAll")
        path.write_text(text.replace(old, new) if arguments.get("replaceAll") else text.replace(old, new, 1),
                        encoding="utf-8")
        return "Edit applied successfully."

    def _bash(self, command: str, timeout_ms: Any, deadline: float) -> tuple[str, int | None]:
        try:
            limit = min(float(timeout_ms or BASH_DEFAULT_MS), BASH_MAX_MS) / 1000
        except (TypeError, ValueError):
            limit = BASH_DEFAULT_MS / 1000
        limit = max(1.0, min(limit, deadline - time.monotonic()))
        process = subprocess.Popen(self.shell_command(command), cwd=self.workspace, env=self.shell_env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=os.name != "nt")
        timed_out = False
        try:
            output, _ = process.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(process)
            output, _ = process.communicate()
        text = output.decode("utf-8", errors="replace")
        if len(text) > OUTPUT_HEAD + OUTPUT_TAIL:
            text = (text[:OUTPUT_HEAD] + f"\n[... {len(text) - OUTPUT_HEAD - OUTPUT_TAIL} characters omitted ...]\n"
                    + text[-OUTPUT_TAIL:])
        status = f"timed out after {int(limit)} s" if timed_out else f"exit code {process.returncode}"
        return f"[{status}]\n{text}", None if timed_out else process.returncode

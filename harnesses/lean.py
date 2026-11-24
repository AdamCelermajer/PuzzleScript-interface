"""``lean`` harness: one model reply per turn, with a thinking cap the server enforces.

Made for one model, Qwen 3.8-27B, and for the ``lean`` framework (frameworks/lean/), which builds
the whole prompt itself on every turn: this session keeps no conversation. A turn sends the system
prompt and one user message and returns one reply. Every call goes through the recorder
(``calls/``), every reply is one line in ``raw/turn-<n>.jsonl`` and its thinking, text and usage
are events, as in the other harnesses.

Providers: ``openrouter/<vendor>/<model>`` (key ``OPENROUTER_API_KEY``; ``--provider chutes`` pins
one upstream with no fallbacks, and a reply from any other upstream stops the run) and
``vast/<served-name>``, any OpenAI-compatible vLLM server at ``VAST_LLM_BASE_URL``.

The thinking cap (``thinking_cap``, set by the caller before ``start``):

- ``unlimited``: no cap (output limit ``OUTPUT_MAX``).
- ``4k`` / ``1k``: at most 4,000 / 1,000 thinking tokens per reply. ``cap_method`` picks how:
  ``server`` sends the cap with the request (vLLM: ``thinking_token_budget``; OpenRouter:
  ``reasoning.max_tokens``) and leaves room for the answer; ``forcing`` (budget forcing) sets the
  output limit to the cap itself, and when a reply is cut there, a second call with thinking off gets
  the thinking so far as context and writes the answer; ``auto`` = ``server`` on vLLM, ``forcing``
  on OpenRouter (``CAP_METHODS``, from the probe of 24 Nov 2026, scripts/lean_cap_probe.py). Every
  reply records its thinking tokens and whether the cap held.
- ``off``: thinking disabled (vLLM ``enable_thinking: false``; OpenRouter ``reasoning.enabled: false``).

The request code follows ``my_agent/providers/chat.py`` (Adam's agent loop), without its key bank.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable

from harnesses.base import CliSession, HarnessError, TurnResult, add_usage, usage_record
from harnesses.model_provider import API_PROVIDERS, VAST_BASE_URL, api_key

CAPS = {"unlimited": None, "4k": 4000, "1k": 1000, "off": 0}
CAP_METHOD_CHOICES = ("auto", "server", "forcing")
# What ``auto`` means per provider (see the module docstring and docs/board/2026-11-24-lean-harness.md).
CAP_METHODS = {"vast": "server", "openrouter": "forcing"}
OUTPUT_MAX = 64_000        # output limit with no cap (OpenCode's setting in the 5 Nov runs)
ANSWER_ROOM = 8_000        # with a server cap: room for the answer on top of the thinking
FORCED_ANSWER_MAX = 8_000  # the answer call after budget forcing (thinking off)
# Thinking tokens may exceed the cap by this much before a reply counts as over it (the server
# closes the thinking with a few tokens of its own).
CAP_SLACK = 64
# When a provider reports no reasoning-token count: characters per token of Qwen thinking
# (2.1-3.0 in our runs, thinking-audit context/thinking-per-call.md).
CHARS_PER_TOKEN = 2.4
# Qwen 3.8's recommended sampling (model card): thinking mode, and non-thinking mode.
SAMPLING_THINKING = {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
SAMPLING_PLAIN = {"temperature": 0.7, "top_p": 0.8, "top_k": 20}
EFFORT_SENT = {"max": "xhigh"}
TRANSIENT = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}
FORCED_NOTE = ("\n\n[Your thinking for this reply so far, cut at the limit of {cap} thinking tokens:]\n{thinking}\n"
               "[End of your thinking. Do not think further: write your reply now, in the required format.]")


class ProviderError(HarnessError):
    """A call failed in a way that retrying will not fix."""


class WrongProvider(ProviderError):
    """The reply came from another upstream than the pinned one: the run stops at once."""


class ChatClient:
    """Chat completions, not streamed, with retries; checks the upstream when one is pinned."""

    def __init__(self, url: str, key: str, model: str, *, provider: str, pin: str = "",
                 timeout: float = 900, attempts: int = 6) -> None:
        self.url, self.key, self.model, self.provider, self.pin = url, key, model, provider, pin
        self.timeout, self.attempts = timeout, attempts

    def body(self, messages: list[dict], *, thinking: bool, budget: int | None, max_tokens: int,
             effort: str, temperature: float | None) -> dict[str, Any]:
        """``budget``: a thinking cap sent with the request (server method), else None."""
        body: dict[str, Any] = {"model": self.model, "messages": messages, "max_tokens": max_tokens,
                                **(SAMPLING_THINKING if thinking else SAMPLING_PLAIN)}
        if temperature is not None:
            body["temperature"] = temperature
        sent_effort = EFFORT_SENT.get(effort, effort)
        if self.provider == "vast":
            kwargs: dict[str, Any] = {"enable_thinking": thinking}
            if thinking and effort:
                kwargs["reasoning_effort"] = sent_effort
            body["chat_template_kwargs"] = kwargs
            if thinking and budget is not None:
                body["thinking_token_budget"] = budget
        else:
            body["usage"] = {"include": True}
            if not thinking:
                body["reasoning"] = {"enabled": False}
            elif budget is not None:  # OpenRouter takes max_tokens or effort, not both
                body["reasoning"] = {"max_tokens": budget}
            elif effort:
                body["reasoning"] = {"effort": sent_effort}
            if self.pin:
                body["provider"] = {"order": [self.pin], "allow_fallbacks": False}
        return body

    def call(self, body: dict[str, Any]) -> dict[str, Any]:
        """The reply as {text, thinking, finish, usage, provider, raw}."""
        payload = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        data: dict[str, Any] = {}
        for attempt in range(1, self.attempts + 1):
            request = urllib.request.Request(self.url, data=payload, method="POST", headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                if data.get("choices") and isinstance(data["choices"][0].get("message"), dict):
                    break
                problem = f"no message in reply: {json.dumps(data.get('error') or data)[:500]}"
            except urllib.error.HTTPError as exc:
                problem = f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:1000]}"
                if exc.code not in TRANSIENT:
                    raise ProviderError(problem) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as exc:
                problem = f"{type(exc).__name__}: {exc}"
            if attempt == self.attempts:
                raise ProviderError(f"failed after {attempt} attempts: {problem}")
            time.sleep(min(60, 2 ** attempt))
        upstream = str(data.get("provider") or "")
        if self.pin and upstream.lower() != self.pin.lower():
            raise WrongProvider(f"reply came from provider {upstream or '(none named)'!r}, not the pinned {self.pin!r}")
        choice = data["choices"][0]
        message = choice["message"]
        usage = data.get("usage") or {}
        return {"text": message.get("content") or "",
                "thinking": message.get("reasoning") or message.get("reasoning_content") or "",
                "finish": choice.get("finish_reason") or "", "usage": usage, "provider": upstream, "raw": data}


def thinking_tokens(reply: dict[str, Any]) -> tuple[int, bool]:
    """(thinking tokens of one call, whether the count is an estimate from characters)."""
    details = (reply.get("usage") or {}).get("completion_tokens_details") or {}
    if details.get("reasoning_tokens") is not None:
        return int(details["reasoning_tokens"]), False
    return round(len(reply.get("thinking") or "") / CHARS_PER_TOKEN), True


class LeanSession(CliSession):
    harness_id = "lean"
    native_tools = False
    thinking_cap: str = "unlimited"  # set by the caller before start(): a key of CAPS
    cap_method: str = "auto"         # set by the caller before start(): one of CAP_METHOD_CHOICES
    temperature: float | None = None  # set by the caller before start(); None keeps Qwen's own
    driver: str = ""                  # set to "lean" by frameworks/lean/run.py; other frameworks cannot use it

    def prepare(self) -> None:
        if self.driver != "lean":
            raise HarnessError("the lean harness runs only under --framework lean (it plays the moves its replies "
                               "name; it has no tools for other frameworks)")
        if self.thinking_cap not in CAPS:
            raise HarnessError(f"thinking_cap must be one of {', '.join(CAPS)}")
        if self.cap_method not in CAP_METHOD_CHOICES:
            raise HarnessError(f"cap_method must be one of {', '.join(CAP_METHOD_CHOICES)}")
        if self.provider == "vast":
            endpoint = (os.environ.get("VAST_LLM_BASE_URL") or VAST_BASE_URL).rstrip("/")
            key = os.environ.get("VAST_LLM_API_KEY", "")
        elif self.provider == "openrouter":
            endpoint = API_PROVIDERS["openrouter"]["origin"] + "/api/v1"
            try:
                key = api_key("openrouter", env_file=Path(__file__).resolve().parents[1] / ".env")
            except RuntimeError as exc:
                raise HarnessError(str(exc)) from None
        else:
            raise HarnessError("lean runs openrouter/<vendor>/<model> or vast/<served-name> models")
        self.client = ChatClient(self.record_calls(endpoint + "/chat/completions"), key, self.native_model,
                                 provider=self.provider, pin=self.pin_provider)
        self.cap = CAPS[self.thinking_cap]
        self.method = (self.cap_method if self.cap_method != "auto" else CAP_METHODS[self.provider]) if self.cap else "none"
        self.session_id = f"lean-{self.private.name}"
        self.replies: list[dict[str, Any]] = []  # one record per turn: thinking, calls, cap
        self.manifest_extra = {"loop": "frameworks/lean (prompt rebuilt every turn; no conversation kept)",
                               "api": "chat completions", "endpoint": endpoint, "thinking_cap": self.thinking_cap,
                               "cap_method": self.method, "temperature": self.temperature,
                               "sampling": {"thinking": SAMPLING_THINKING, "plain": SAMPLING_PLAIN}}

    # -- one reply ---------------------------------------------------------------------
    def turn(self, instruction: str, images: Iterable[str | Path] = (), timeout: float | None = None, *,
             thinking: bool = True) -> TurnResult:
        """One reply to ``instruction`` (with the system prompt, nothing else). ``thinking=False``
        asks for an answer with thinking off (the caller's forced action)."""
        if not self.started or self.log is None:
            raise HarnessError("Session has not been started")
        self.turn_number += 1
        number = self.turn_number
        self._text_parts, self._final_text, self._usage, self._turn_errors = [], "", {}, []
        events: list[dict[str, Any]] = []
        self.save_input(number, instruction, [])
        think = thinking and self.cap != 0
        record: dict[str, Any] = {"turn": number, "thinking_on": think, "cap": self.cap, "method": self.method,
                                  "calls": 0, "thinking_tokens": 0, "estimated": False, "forced": False}
        error = ""
        try:
            first = self._call(number, events, instruction, think=think, record=record)
            reply = first
            if think and self.method == "forcing" and first["finish"] == "length":
                # Budget forcing: the thinking stops at the cap; the answer is written with thinking off.
                record["forced"] = True
                reply = self._call(number, events, instruction + FORCED_NOTE.format(cap=self.cap,
                                                                                     thinking=first["thinking"]),
                                   think=False, record=record)
            self._final_text = reply["text"]
            record["finish"] = reply["finish"]
        except WrongProvider as exc:  # never retried: the run stops on the first such reply
            self.replies.append({**record, "error": str(exc)})
            self._finish_turn(number, events, 1, False, f"{type(exc).__name__}: {exc}", timeout)
            raise
        except Exception as exc:  # the caller decides whether to retry
            error = f"{type(exc).__name__}: {exc}"
            self._turn_errors.append(error)
        if self.cap:
            record["over_cap"] = record["thinking_tokens"] > self.cap + CAP_SLACK
        self.replies.append(record)
        return self._finish_turn(number, events, 1 if error else 0, False, error, timeout)

    def _call(self, number: int, events: list, instruction: str, *, think: bool, record: dict) -> dict[str, Any]:
        assert self.log is not None
        messages = [{"role": "system", "content": self.system_prompt}, {"role": "user", "content": instruction}]
        if not think:
            limit = FORCED_ANSWER_MAX if record["calls"] else OUTPUT_MAX
            budget = None
        elif self.method == "server":
            limit, budget = self.cap + ANSWER_ROOM, self.cap
        elif self.method == "forcing":
            limit, budget = self.cap, None
        else:
            limit, budget = OUTPUT_MAX, None
        body = self.client.body(messages, thinking=think, budget=budget, max_tokens=limit, effort=self.effort,
                                temperature=self.temperature)
        reply = self.client.call(body)
        record["calls"] += 1
        tokens, estimated = thinking_tokens(reply) if think else (0, False)
        record["thinking_tokens"] += tokens
        record["estimated"] = record["estimated"] or estimated
        usage = reply["usage"]
        prompt_details = usage.get("prompt_tokens_details") or {}
        part = usage_record(usage.get("prompt_tokens"), usage.get("completion_tokens"), tokens,
                            prompt_details.get("cached_tokens"), cost_usd=usage.get("cost"))
        add_usage(self._usage, part)
        for key in ("input", "output", "cached"):
            record[key] = record.get(key, 0) + part[key]
        if usage.get("cost") is not None:
            record["cost_usd"] = record.get("cost_usd", 0) + float(usage["cost"])
        with self.log.raw_path(number).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"thinking": reply["thinking"], "text": reply["text"], "finish": reply["finish"],
                                     "thinking_on": think, "max_tokens": limit, "thinking_budget": budget,
                                     "provider": reply["provider"], "usage": usage}, default=str) + "\n")
        if reply["thinking"]:
            events.append(self.log.write(turn=number, type="reasoning", session=self.session_id, text=reply["thinking"]))
        if reply["text"].strip():
            events.append(self.log.write(turn=number, type="message", session=self.session_id, text=reply["text"]))
        return reply

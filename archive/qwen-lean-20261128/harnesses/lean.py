"""``lean`` harness: one model reply per turn, streamed, with a 15k thinking limit and a thinking cap.

Made for one model, Qwen 3.8-27B, and for the ``lean`` framework (frameworks/lean/), which builds
the whole prompt itself on every turn: this session keeps no conversation. A turn sends the system
prompt and one user message (plus the board picture when the caller passes one) and returns one
reply. Every call goes through the recorder (``calls/``), every reply is one line in
``raw/turn-<n>.jsonl`` (thinking at full length) and its thinking, text and usage are events.

Providers: ``openrouter/<vendor>/<model>`` (key ``OPENROUTER_API_KEY``; ``--provider chutes`` pins
one upstream with no fallbacks, and a reply from any other upstream stops the run at once) and
``vast/<served-name>``, any OpenAI-compatible vLLM server at ``VAST_LLM_BASE_URL``.

Every call is streamed. Three things can end it early, and each closes the connection so the rest
is not paid for:

- **The 15k thinking limit** (``thinking_fail_limit``, default 15,000 tokens, 0 = off; Adam, 24 Nov):
  a reply whose thinking passes it is a FAIL and the caller ends the run. While streaming, the
  thinking is counted with ``fail_counter``: ``both`` (the default: whichever comes first),
  ``chunks`` (cut above limit x ``FAIL_CHUNKS_PER_TOKEN`` thinking chunks, about 7,100 for 15k: Chutes
  streams 2.1-3.6 tokens per chunk, at most 0.470 chunks per token in the 161 replies and calls recorded
  on 24 Nov, frameworks/lean/tests/data/stage1-chunks.json) or ``chars`` (cut above
  ``FAIL_CHARS_PER_TOKEN`` characters per token). Both are set so that a cut is never early.
  A reply that ends by itself fails when the server's ``reasoning_tokens`` is over the limit. A cut
  reply has no usage in its stream: on OpenRouter its billed count is read afterwards from the
  generation record (no model call); a character cut that turns out to be under the limit is a failed
  call, not a FAIL. The belt: ``max_tokens`` = limit + ``ANSWER_ROOM`` on every uncapped call, so no reply
  runs past 23,000 tokens even if the cut comes late or does not stop the upstream. The limit is never
  sent to the server (that would make it a cap).
- **The wall-clock deadline** (``deadline``, set by the caller): checked at every streamed line.
- **A reply from an upstream other than the pinned one.**

The thinking cap (``thinking_cap``) is separate from the limit: ``unlimited`` (no cap), ``4k`` /
``1k`` (``cap_method``: ``server`` sends ``thinking_token_budget`` to vLLM or ``reasoning.max_tokens``
to OpenRouter; ``forcing`` sets the output limit to the cap and, when a reply is cut there, a second
call with thinking off gets what was written so far and writes the answer; ``auto`` = ``server`` on
vLLM, ``forcing`` on OpenRouter, from the probe of 24 Nov, scripts/lean_cap_probe.py), ``off``
(thinking disabled).

The request code follows ``my_agent/providers/chat.py`` (Adam's agent loop), without its key bank.
"""
from __future__ import annotations

import base64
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
FAIL_LIMIT = 15_000        # Adam's rule: a reply that thinks more than this ends the run as a FAIL
FAIL_COUNTERS = ("both", "chunks", "chars")
FAIL_COUNTER = "both"
# The chunks counter cuts above limit x this many chunks (7,110 for 15k). Calibrated on the 24 Nov Stage 1
# records: at most 0.470 thinking chunks per token in any reply or call of 500+ tokens, 0.34-0.40 in every
# reply of 5,000+ tokens, so no recorded reply would have been cut before 15,000 tokens.
FAIL_CHUNKS_PER_TOKEN = 0.474
# The chars counter cuts only above this many characters per token: Qwen's thinking had 2.3-3.9 in the
# smoke run and 4.21 on prose in the probe; a later cut costs at most the belt, an early one a false FAIL.
FAIL_CHARS_PER_TOKEN = 5.0
OUTPUT_MAX = 64_000        # output limit when the 15k limit is off (OpenCode's setting in the old runs)
ANSWER_ROOM = 8_000        # room for the answer on top of the thinking limit or a server cap
FORCED_ANSWER_MAX = 8_000  # an answer written with thinking off (budget forcing, or the player's forced reply)
# Thinking tokens may exceed the cap by this much before a reply counts as over it (the server
# closes the thinking with a few tokens of its own).
CAP_SLACK = 64
# When a provider reports no reasoning-token count: characters per token of Qwen thinking
# (2.1-3.0 in our runs, thinking-audit context/thinking-per-call.md).
CHARS_PER_TOKEN = 2.4
READ_TIMEOUT = 300         # seconds without a streamed line before a call counts as failed
# Qwen 3.8's recommended sampling (model card): thinking mode, and non-thinking mode.
SAMPLING_THINKING = {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
SAMPLING_PLAIN = {"temperature": 0.7, "top_p": 0.8, "top_k": 20}
EFFORT_SENT = {"max": "xhigh"}
TRANSIENT = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}
FORCED_NOTE = ("\n\n[Your thinking for this reply so far, cut at the limit of {cap} thinking tokens:]\n{thinking}\n"
               "[End of your thinking. Do not think further: write your reply now, in the required format.]")
FORCED_ANSWER_NOTE = ("\n\n[Your thinking for this reply was complete:]\n{thinking}\n[Your answer was cut at the "
                      "output limit while you were writing it. What you had written:]\n{text}\n[Do not think "
                      "further: write your whole reply again now, in the required format.]")


class ProviderError(HarnessError):
    """A call failed in a way that retrying will not fix."""


class WrongProvider(ProviderError):
    """The reply came from another upstream than the pinned one: the run stops at once."""


class _BeforeFirstChunk(Exception):
    """The stream failed before any data arrived: the call may be retried."""


def data_url(path: str | Path) -> str:
    return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode("ascii")


class ChatClient:
    """Streamed chat completions; retries only failures before the first chunk; checks the pinned upstream."""

    def __init__(self, url: str, key: str, model: str, *, provider: str, pin: str = "",
                 timeout: float = READ_TIMEOUT, attempts: int = 6, stats_url: str = "") -> None:
        self.url, self.key, self.model, self.provider, self.pin = url, key, model, provider, pin
        self.timeout, self.attempts = timeout, attempts
        self.stats_url = stats_url  # OpenRouter's generation record, for what a cut call was billed

    def billed(self, generation: str, attempts: int = 6) -> dict[str, Any]:
        """What OpenRouter billed for one generation (it appears a few seconds after the call); {} when unknown."""
        if not (self.stats_url and generation):
            return {}
        request = urllib.request.Request(f"{self.stats_url}?id={generation}", headers={"Authorization": f"Bearer {self.key}"})
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    data = json.loads(response.read().decode("utf-8")).get("data") or {}
                return {key: data.get(key) for key in ("native_tokens_prompt", "native_tokens_completion",
                                                       "native_tokens_reasoning", "total_cost", "cancelled")}
            except Exception:  # not there yet, or a hiccup
                time.sleep(2 + 2 * attempt)
        return {}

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

    def call(self, body: dict[str, Any], *, cut_chunks: int | None = None, cut_chars: int | None = None,
             deadline: float | None = None) -> dict[str, Any]:
        """Stream one reply. Returns {text, thinking, finish, usage, provider, id, cut, chunks, chars}:
        ``cut`` is "" (the reply ended by itself), "thinking_limit" or "deadline"; ``chunks`` and
        ``chars`` count the thinking received."""
        payload = json.dumps({**body, "stream": True, "stream_options": {"include_usage": True}}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        problem = ""
        for attempt in range(1, self.attempts + 1):
            if deadline is not None and time.monotonic() >= deadline:
                return {"text": "", "thinking": "", "finish": "", "usage": {}, "provider": "", "id": "",
                        "cut": "deadline", "chunks": 0, "chars": 0}
            request = urllib.request.Request(self.url, data=payload, method="POST", headers=headers)
            try:
                response = urllib.request.urlopen(request, timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                problem = f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:1000]}"
                if exc.code not in TRANSIENT:
                    raise ProviderError(problem) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                problem = f"{type(exc).__name__}: {exc}"
            else:
                try:
                    return self._read(response, cut_chunks, cut_chars, deadline)
                except _BeforeFirstChunk as exc:
                    problem = str(exc)
                finally:
                    response.close()  # also the early cut: closing the stream stops the upstream
            if attempt == self.attempts:
                raise ProviderError(f"failed after {attempt} attempts: {problem}")
            time.sleep(min(60, 2 ** attempt))
        raise ProviderError("no attempt made")

    def _read(self, response, cut_chunks: int | None, cut_chars: int | None, deadline: float | None) -> dict[str, Any]:
        thinking: list[str] = []
        text: list[str] = []
        finish, provider, generation, cut = "", "", "", ""
        usage: dict = {}
        chunks = chars = 0
        data_seen = False
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                cut = "deadline"
                break
            try:
                raw = response.readline()
            except (TimeoutError, ConnectionError, OSError) as exc:
                if not data_seen:
                    raise _BeforeFirstChunk(f"{type(exc).__name__}: {exc}") from None
                raise ProviderError(f"the stream broke after {chunks} thinking chunks: {type(exc).__name__}: {exc}") from None
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue  # blank lines and comments (": OPENROUTER PROCESSING")
            content = line[5:].strip()
            if content == "[DONE]":
                break
            try:
                event = json.loads(content)
            except ValueError:
                continue
            if event.get("error"):
                message = json.dumps(event["error"])[:500]
                if not data_seen:
                    raise _BeforeFirstChunk(f"error before the first chunk: {message}")
                raise ProviderError(f"error in the stream: {message}")
            data_seen = True
            provider = str(event.get("provider") or provider)
            generation = str(event.get("id") or generation)
            if event.get("usage"):
                usage = event["usage"]
            if self.pin and provider and provider.lower() != self.pin.lower():
                raise WrongProvider(f"reply came from provider {provider!r}, not the pinned {self.pin!r}")
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or choice.get("message") or {}
                piece = delta.get("reasoning") or delta.get("reasoning_content") or ""
                if piece:
                    thinking.append(piece)
                    chunks += 1
                    chars += len(piece)
                if delta.get("content"):
                    text.append(delta["content"])
                finish = choice.get("finish_reason") or finish
            if (cut_chunks and chunks > cut_chunks) or (cut_chars and chars > cut_chars):
                cut = "thinking_limit"
                break
        if not data_seen and not cut:
            raise _BeforeFirstChunk("the stream ended without data")
        if self.pin and data_seen and not provider:
            raise WrongProvider(f"reply named no provider, not the pinned {self.pin!r}")
        return {"text": "".join(text), "thinking": "".join(thinking), "finish": finish, "usage": usage,
                "provider": provider, "id": generation, "cut": cut, "chunks": chunks, "chars": chars}


def server_thinking(reply: dict[str, Any]) -> int | None:
    """The server's thinking-token count of one call, or None when it gave none."""
    details = (reply.get("usage") or {}).get("completion_tokens_details") or {}
    value = details.get("reasoning_tokens")
    return int(value) if value is not None else None


def thinking_tokens(reply: dict[str, Any], counter: str = FAIL_COUNTER) -> tuple[int, bool]:
    """(thinking tokens of one call, whether the count is an estimate). A call without a server count
    (cut early) is estimated from characters / ``CHARS_PER_TOKEN`` and, for the chunk counters, from
    chunks / ``FAIL_CHUNKS_PER_TOKEN``, whichever is larger."""
    counted = server_thinking(reply)
    if counted is not None and not reply.get("cut"):
        return counted, False
    estimate = round(len(reply.get("thinking") or "") / CHARS_PER_TOKEN)
    if counter in ("both", "chunks") and reply.get("chunks"):
        estimate = max(estimate, round(int(reply["chunks"]) / FAIL_CHUNKS_PER_TOKEN))
    return estimate, True


class LeanSession(CliSession):
    harness_id = "lean"
    native_tools = False
    thinking_cap: str = "unlimited"  # set by the caller before start(): a key of CAPS
    cap_method: str = "auto"         # set by the caller before start(): one of CAP_METHOD_CHOICES
    temperature: float | None = None  # set by the caller before start(); None keeps Qwen's own
    thinking_fail_limit: int = FAIL_LIMIT  # set by the caller before start(); 0 = off
    fail_counter: str = FAIL_COUNTER  # set by the caller before start(): one of FAIL_COUNTERS
    driver: str = ""                  # set to "lean" by frameworks/lean/run.py; other frameworks cannot use it
    deadline: float | None = None     # time.monotonic() at which every call stops (the run's wall limit)

    def prepare(self) -> None:
        if self.driver != "lean":
            raise HarnessError("the lean harness runs only under --framework lean (it plays the moves its replies "
                               "name; it has no tools for other frameworks)")
        if self.thinking_cap not in CAPS:
            raise HarnessError(f"thinking_cap must be one of {', '.join(CAPS)}")
        if self.cap_method not in CAP_METHOD_CHOICES:
            raise HarnessError(f"cap_method must be one of {', '.join(CAP_METHOD_CHOICES)}")
        if self.fail_counter not in FAIL_COUNTERS:
            raise HarnessError(f"fail_counter must be one of {', '.join(FAIL_COUNTERS)}")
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
                                 provider=self.provider, pin=self.pin_provider,
                                 stats_url=endpoint + "/generation" if self.provider == "openrouter" else "")
        self.cap = CAPS[self.thinking_cap]
        self.method = (self.cap_method if self.cap_method != "auto" else CAP_METHODS[self.provider]) if self.cap else "none"
        self.session_id = f"lean-{self.private.name}"
        self.replies: list[dict[str, Any]] = []  # one record per turn: thinking, calls, cap, limit
        self.last_request: dict[str, Any] = {}   # the last turn as sent: system, user text, picture
        self.last_thinking = ""                  # the last turn's thinking at full length
        self.manifest_extra = {"loop": "frameworks/lean (prompt rebuilt every turn; no conversation kept)",
                               "api": "chat completions, streamed", "endpoint": endpoint,
                               "thinking_cap": self.thinking_cap, "cap_method": self.method,
                               "thinking_fail_limit": self.thinking_fail_limit, "fail_counter": self.fail_counter,
                               "temperature": self.temperature,
                               "sampling": {"thinking": SAMPLING_THINKING, "plain": SAMPLING_PLAIN}}

    @property
    def belt(self) -> int:
        """The output limit of an uncapped call."""
        return self.thinking_fail_limit + ANSWER_ROOM if self.thinking_fail_limit else OUTPUT_MAX

    # -- one reply ---------------------------------------------------------------------
    def turn(self, instruction: str, images: Iterable[str | Path] = (), timeout: float | None = None, *,
             thinking: bool = True) -> TurnResult:
        """One reply to ``instruction`` (with the system prompt, nothing else). ``images``: PNG files
        sent with it. ``thinking=False`` asks for an answer with thinking off (the caller's forced action).
        The record of the reply is ``replies[-1]``; ``thinking_fail`` there means the 15k limit was passed."""
        if not self.started or self.log is None:
            raise HarnessError("Session has not been started")
        self.turn_number += 1
        number = self.turn_number
        self._text_parts, self._final_text, self._usage, self._turn_errors = [], "", {}, []
        events: list[dict[str, Any]] = []
        pictures = [Path(image).resolve() for image in images if Path(image).is_file()]
        self.save_input(number, instruction, pictures)
        self.last_request = {"system": self.system_prompt, "user": instruction,
                             "images": [str(path) for path in pictures]}
        self.last_thinking = ""
        think = thinking and self.cap != 0
        record: dict[str, Any] = {"turn": number, "thinking_on": think, "cap": self.cap, "method": self.method,
                                  "fail_limit": self.thinking_fail_limit, "calls": 0, "thinking_tokens": 0,
                                  "estimated": False, "forced": False, "picture": bool(pictures),
                                  "player_forced": not thinking}
        error, timed_out = "", False
        try:
            first = self._call(number, events, instruction, pictures, think=think, record=record, player_forced=not thinking)
            self.last_thinking = first["thinking"]
            reply = first
            if first["cut"] == "deadline":
                timed_out, error = True, "the run's wall-clock limit passed during the reply; nothing was played"
                reply = {**first, "text": ""}
            elif (think and first["cut"] == "thinking_limit" and str(record.get("thinking_source", "")).startswith("billed")
                  and record["thinking_tokens"] <= self.thinking_fail_limit):
                # an early cut that the billed count shows came below the limit: a failed call, not a FAIL
                error = (f"the reply was cut at {first['chunks']:,} thinking chunks ({first['chars']:,} characters), but "
                         f"it had only {record['thinking_tokens']:,} tokens; the call is lost")
                reply = {**first, "text": ""}
            elif think and self.thinking_fail_limit and (first["cut"] == "thinking_limit"
                                                         or record["thinking_tokens"] > self.thinking_fail_limit):
                record["thinking_fail"] = True  # the caller ends the run; the reply is not played
                reply = {**first, "text": ""}
            elif think and self.method == "forcing" and first["finish"] == "length":
                # Budget forcing: the answer is written with thinking off, from what was written so far.
                record["forced"] = True
                note = (FORCED_ANSWER_NOTE.format(thinking=first["thinking"], text=first["text"]) if first["text"].strip()
                        else FORCED_NOTE.format(cap=self.cap, thinking=first["thinking"]))
                record["forced_answer_was_cut"] = bool(first["text"].strip())
                reply = self._call(number, events, instruction + note, pictures, think=False, record=record,
                                   player_forced=False)
                if reply["cut"] == "deadline":
                    timed_out, error = True, "the run's wall-clock limit passed during the reply; nothing was played"
                    reply = {**reply, "text": ""}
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
        if error:
            record["error"] = error
        self.replies.append(record)
        result = self._finish_turn(number, events, 1 if error and not timed_out else 0, timed_out, error, timeout)
        if timed_out:
            result.error = error  # the base class would say "turn timed out after 0 s"
        return result

    def _call(self, number: int, events: list, instruction: str, pictures: list[Path], *, think: bool,
              record: dict, player_forced: bool) -> dict[str, Any]:
        assert self.log is not None
        content: Any = instruction
        if pictures:  # as OpenCode sent it: a text part and one image part
            content = [{"type": "text", "text": instruction},
                       *[{"type": "image_url", "image_url": {"url": data_url(path)}} for path in pictures]]
        messages = [{"role": "system", "content": self.system_prompt}, {"role": "user", "content": content}]
        cut = think and bool(self.thinking_fail_limit)
        if not think:
            # the answer of a budget-forced reply, or the player's forced reply: answer room only;
            # with thinking switched off for the whole run, a normal reply keeps the belt
            limit, budget, cut = (FORCED_ANSWER_MAX if record["calls"] or player_forced else self.belt), None, False
        elif self.method == "server":
            limit, budget = self.cap + ANSWER_ROOM, self.cap
        elif self.method == "forcing":
            limit, budget, cut = self.cap, None, False  # its thinking cannot pass the cap
        else:
            limit, budget = self.belt, None
        body = self.client.body(messages, thinking=think, budget=budget, max_tokens=limit, effort=self.effort,
                                temperature=self.temperature)
        limit_chunks = (int(self.thinking_fail_limit * FAIL_CHUNKS_PER_TOKEN)
                        if cut and self.fail_counter in ("both", "chunks") else None)
        limit_chars = (int(self.thinking_fail_limit * FAIL_CHARS_PER_TOKEN)
                       if cut and self.fail_counter in ("both", "chars") else None)
        reply = self.client.call(body, cut_chunks=limit_chunks, cut_chars=limit_chars, deadline=self.deadline)
        record["calls"] += 1
        usage = reply["usage"]
        counted = server_thinking(reply)
        if reply["cut"]:  # no usage in a cut stream: what was billed, from the generation record
            billed = self.client.billed(reply["id"])
            if billed:
                record["billed"] = billed
                usage = {"prompt_tokens": billed.get("native_tokens_prompt"),
                         "completion_tokens": billed.get("native_tokens_completion"),
                         "completion_tokens_details": {"reasoning_tokens": billed.get("native_tokens_reasoning")},
                         "cost": billed.get("total_cost")}
        if think:
            tokens, estimated = thinking_tokens(reply, self.fail_counter)
            if reply["cut"] and record.get("billed", {}).get("native_tokens_reasoning") is not None:
                # all the thinking generated, the tokens after the cut included: not an estimate
                tokens, estimated = int(record["billed"]["native_tokens_reasoning"]), False
                record["thinking_source"] = "billed (includes tokens generated after the cut)"
            record["thinking_tokens"] += tokens
            record["estimated"] = record["estimated"] or estimated
            record["thinking_chunks"] = record.get("thinking_chunks", 0) + reply["chunks"]
            record["thinking_chars"] = record.get("thinking_chars", 0) + reply["chars"]
            if reply["cut"]:
                record["cut"] = reply["cut"]
        else:  # thinking was switched off: whatever the server still counts is kept apart
            tokens = 0
            record["thinking_off_tokens"] = record.get("thinking_off_tokens", 0) + (counted or 0)
            if record["calls"] > 1:  # the answer call of budget forcing
                record["forced_answer_tokens"] = record.get("forced_answer_tokens", 0) + int(usage.get("completion_tokens") or 0)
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
                                     "cut": reply["cut"], "thinking_chunks": reply["chunks"],
                                     "thinking_chars": reply["chars"], "thinking_on": think, "max_tokens": limit,
                                     "thinking_budget": budget, "provider": reply["provider"], "id": reply["id"],
                                     "usage": usage}, default=str) + "\n")
        if reply["thinking"]:
            events.append(self.log.write(turn=number, type="reasoning", session=self.session_id, text=reply["thinking"]))
        if reply["text"].strip():
            events.append(self.log.write(turn=number, type="message", session=self.session_id, text=reply["text"]))
        return reply


class StreamWatch:
    """The 15k rule on a stream that another client reads (an OpenCode call passing through the recorder).

    One object per call (``CallRecorder.watch``). The thinking is forwarded as it arrives and counted
    as the lean client counts it (chunks and characters); once a counter passes its threshold the reply
    is cut. From the first part of the reply that is not thinking (answer text, a tool call, the finish
    reason) the rest is held back until the server's usage arrives: a reply whose ``reasoning_tokens`` is
    over the limit is then stopped before its answer reaches the client, so none of it is played.
    ``on_stop(record)`` is called once, with the count, the thinking and the request body.
    """

    def __init__(self, limit: int, on_stop, body: bytes | None = None) -> None:
        self.limit, self.on_stop, self.body = limit, on_stop, body
        self.max_chunks = int(limit * FAIL_CHUNKS_PER_TOKEN)
        self.max_chars = int(limit * FAIL_CHARS_PER_TOKEN)
        self.pending = b""          # an incomplete event
        self.held = bytearray()     # events held back after the thinking ended
        self.holding = False
        self.thinking: list[str] = []
        self.chunks = self.chars = 0
        self.usage: dict = {}
        self.provider = self.generation = self.stopped = ""

    def _event(self, raw: bytes) -> None:
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if not line.startswith("data:") or line[5:].strip() in ("", "[DONE]"):
                continue
            try:
                event = json.loads(line[5:])
            except ValueError:
                continue
            self.provider = str(event.get("provider") or self.provider)
            self.generation = str(event.get("id") or self.generation)
            if event.get("usage"):
                self.usage = event["usage"]
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or choice.get("message") or {}
                piece = delta.get("reasoning") or delta.get("reasoning_content") or ""
                if piece:
                    self.thinking.append(piece)
                    self.chunks += 1
                    self.chars += len(piece)
                if delta.get("content") or delta.get("tool_calls") or choice.get("finish_reason"):
                    self.holding = True

    def _stop(self, kind: str) -> str:
        counted = server_thinking({"usage": self.usage}) if kind == "over_limit_at_end" else None
        estimate = max(round(self.chars / CHARS_PER_TOKEN), round(self.chunks / FAIL_CHUNKS_PER_TOKEN))
        self.stopped = f"thinking over {self.limit:,} tokens ({kind})"
        self.on_stop({"kind": kind, "thinking_tokens": counted if counted is not None else estimate,
                      "estimated": counted is None, "thinking_chunks": self.chunks, "thinking_chars": self.chars,
                      "thinking": "".join(self.thinking), "provider": self.provider, "generation": self.generation,
                      "usage": self.usage, "body": self.body, "limit": self.limit})
        return self.stopped

    def _over_at_end(self) -> bool:
        counted = server_thinking({"usage": self.usage})
        return counted is not None and counted > self.limit

    def feed(self, chunk: bytes) -> tuple[bytes, str | None]:
        if self.stopped:
            return b"", self.stopped
        self.pending += chunk
        out = bytearray()
        while True:
            cut = min((i for i in (self.pending.find(b"\n\n"), self.pending.find(b"\r\n\r\n")) if i >= 0), default=-1)
            if cut < 0:
                break
            size = 4 if self.pending[cut:cut + 4] == b"\r\n\r\n" else 2
            raw, self.pending = self.pending[:cut + size], self.pending[cut + size:]
            self._event(raw)
            (self.held if self.holding else out).extend(raw)
            if self.chunks > self.max_chunks or self.chars > self.max_chars:
                return bytes(out), self._stop("thinking_limit")
            if self.usage:
                if self._over_at_end():
                    return bytes(out), self._stop("over_limit_at_end")
                if self.held:  # the count is in and under the limit: release what was held
                    out.extend(self.held)
                    self.held.clear()
                self.holding = False
        return bytes(out), None

    def finish(self) -> tuple[bytes, str | None]:
        if self.stopped:
            return b"", self.stopped
        if self.pending:  # a last event without its blank line
            self._event(self.pending)
            self.held.extend(self.pending)
            self.pending = b""
        if self._over_at_end():
            return b"", self._stop("over_limit_at_end")
        out, self.held = bytes(self.held), bytearray()
        return out, None

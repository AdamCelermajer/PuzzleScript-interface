"""Plain chat-completions transport (OpenRouter or NanoGPT) for the ``bare`` agent.

Retry policy and the context-window policy live here; the tool-calling loop lives in
``agents/bare.py``. Requests are recorded by the session's call recorder (agents/recorder.py),
which ``bare`` points ``api_url`` at. Also shared with ``lean-loop``: effort mapping, transient
HTTP codes, provider pinning, image placeholders and image types.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from agents.model_provider import API_PROVIDERS, api_key

API_URL = "https://openrouter.ai/api/v1/chat/completions"
# OpenRouter's unified reasoning parameter has no "max"; xhigh is its ceiling.
EFFORT_SENT = {"none": "none", "minimal": "minimal", "low": "low", "medium": "medium",
               "high": "high", "xhigh": "xhigh", "max": "xhigh"}
TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}
DEFAULT_CONTEXT_CHARS = int(os.environ.get("HARNESS_CONTEXT_CHARS", "240000"))
IMAGE_TYPES = ((b"\x89PNG\r\n\x1a\n", "image/png", ".png"), (b"\xff\xd8\xff", "image/jpeg", ".jpg"))


class ProviderError(RuntimeError):
    """Non-retryable provider failure (auth, credits, invalid request)."""


class ChatTimeout(RuntimeError):
    """The turn deadline passed before the call could complete."""


def provider_routing(provider: str) -> dict[str, Any] | None:
    """Pin one OpenRouter provider (no fallback) so quantization stays fixed."""
    return {"order": [provider], "allow_fallbacks": False} if provider else None


def provider_key(provider: str) -> str:
    """The API key of ``provider`` (``AVO_<P>_KEY_FILE``, the project .env, then the environment)."""
    try:
        return api_key(provider, env_file=Path(__file__).resolve().parents[1] / ".env")
    except RuntimeError as exc:
        raise ProviderError(str(exc)) from None


def image_part(path: str | Path) -> dict[str, Any]:
    """History placeholder; only the newest image is materialized when sending."""
    return {"type": "image_path", "path": str(Path(path).resolve())}


def image_type(data: bytes) -> tuple[str, str] | None:
    """(mime type, suffix) of a PNG or JPEG, else None."""
    for magic, mime, suffix in IMAGE_TYPES:
        if data.startswith(magic):
            return mime, suffix
    return None


class OpenRouterChat:
    def __init__(self, model: str, effort: str, *,
                 context_chars: int = DEFAULT_CONTEXT_CHARS, max_attempts: int = 8, provider: str = "",
                 request_timeout: float = 900.0, model_provider: str = "openrouter") -> None:
        details = API_PROVIDERS[model_provider]
        self.model_provider = model_provider
        self.label = details["label"]
        self.api_url = details["origin"] + "/api/v1/chat/completions"
        if model_provider != "openrouter" and provider:
            raise ValueError("Provider pinning is only supported for OpenRouter")
        if effort not in EFFORT_SENT:
            raise ValueError(f"Unsupported reasoning effort: {effort}")
        self.model = model
        self.effort = effort
        self.effort_sent = EFFORT_SENT[effort] if model_provider == "openrouter" else effort
        self.provider = provider
        self.context_chars = context_chars
        self.max_attempts = max_attempts
        self.request_timeout = request_timeout
        self._key = provider_key(model_provider)
        self._sequence = 0
        self.usage_totals: dict[str, float] = {}
        self.elided_messages = 0

    def complete(self, messages: list[dict[str, Any]], tools: list[dict] | None = None,
                 tool_choice: str | None = None, *, deadline: float | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return (assistant_message, call_record). Retries transient failures. ``deadline`` (time.monotonic())
        bounds each request and the waits between retries; past it ``ChatTimeout`` is raised."""
        view = self._view(messages)
        body: dict[str, Any] = {"model": self.model, "messages": view,
                                "reasoning": {"effort": self.effort_sent}}
        if self.model_provider == "openrouter":
            body["usage"] = {"include": True}
        if self.provider:
            body["provider"] = provider_routing(self.provider)
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
        payload = json.dumps(body).encode("utf-8")
        self._sequence += 1
        started = time.time()
        attempts: list[str] = []
        response: dict[str, Any] | None = None
        for attempt in range(1, self.max_attempts + 1):
            remaining = float("inf") if deadline is None else deadline - time.monotonic()
            if remaining <= 0:
                self._record(body, None, attempts, started)
                raise ChatTimeout(f"{self.label} call stopped at the turn deadline after {attempt - 1} attempts")
            try:
                response = self._post(payload, min(self.request_timeout, max(1.0, remaining)))
                choices = response.get("choices") or []
                if response.get("error") or not choices or not isinstance(choices[0].get("message"), dict):
                    raise _Transient(f"provider returned no message: {json.dumps(response.get('error') or response)[:500]}")
                break
            except _Transient as exc:
                attempts.append(str(exc))
                if attempt == self.max_attempts:
                    self._record(body, None, attempts, started)
                    raise RuntimeError(f"{self.label} failed after {attempt} attempts: {exc}") from None
                time.sleep(max(0.0, min(60.0, 2.0 ** attempt,
                                        float("inf") if deadline is None else deadline - time.monotonic())))
            except ProviderError as exc:
                attempts.append(str(exc))
                self._record(body, None, attempts, started)
                raise
        assert response is not None
        message = response["choices"][0]["message"]
        assistant: dict[str, Any] = {"role": "assistant", "content": message.get("content") or ""}
        if message.get("tool_calls"):
            assistant["tool_calls"] = message["tool_calls"]
        if message.get("reasoning_details"):
            # Returned unchanged so reasoning models keep continuity across tool calls.
            assistant["reasoning_details"] = message["reasoning_details"]
        for key, value in (response.get("usage") or {}).items():
            if isinstance(value, (int, float)):
                self.usage_totals[key] = self.usage_totals.get(key, 0) + value
        record = self._record(body, response, attempts, started)
        record["reasoning"] = message.get("reasoning") or ""
        return assistant, record

    def _post(self, payload: bytes, timeout: float | None = None) -> dict[str, Any]:
        request = urllib.request.Request(self.api_url, data=payload, method="POST", headers={
            "Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
            "X-Title": "PuzzleScript harness ladder"})
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.request_timeout) as stream:
                return json.loads(stream.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            if exc.code in TRANSIENT_STATUS:
                raise _Transient(f"HTTP {exc.code}: {detail}") from None
            raise ProviderError(f"{self.label} HTTP {exc.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise _Transient(f"{type(exc).__name__}: {exc}") from None
        except json.JSONDecodeError as exc:
            raise _Transient(f"invalid JSON response: {exc}") from None

    def _view(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Materialize the newest image, then drop the oldest exchanges over budget.

        Messages 0 (system) and 1 (first instruction) are always kept. Removal happens
        in whole groups: a user message, or an assistant message with the tool results
        answering it, so tool calls are never separated from their results.
        """
        latest_image = None
        for index, message in enumerate(messages):
            if isinstance(message.get("content"), list) and any(
                    part.get("type") == "image_path" for part in message["content"]):
                latest_image = index
        view = []
        for index, message in enumerate(messages):
            content = message.get("content")
            if isinstance(content, list):
                parts = []
                for part in content:
                    if part.get("type") != "image_path":
                        parts.append(part)
                    elif index == latest_image:
                        raw = Path(part["path"]).read_bytes()
                        mime = (image_type(raw) or ("image/png", ""))[0]
                        data = base64.b64encode(raw).decode("ascii")
                        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64," + data}})
                    else:
                        parts.append({"type": "text", "text": "[earlier frame image omitted]"})
                message = {**message, "content": parts}
            view.append(message)
        head, groups = view[:2], []
        for message in view[2:]:
            if message.get("role") in {"user", "assistant"} or not groups:
                groups.append([])
            groups[-1].append(message)
        size = lambda items: sum(_chars(item) for item in items)
        dropped = 0
        while len(groups) > 1 and size(head) + sum(size(group) for group in groups) > self.context_chars:
            dropped += len(groups.pop(0))
        self.elided_messages = dropped
        if dropped:
            head = head + [{"role": "user", "content": (
                f"[{dropped} earlier messages were removed to fit the context budget. "
                "Rely on your saved notes, files and the current state.]")}]
        return head + [message for group in groups for message in group]

    def _record(self, body: dict, response: dict | None, attempts: list[str], started: float) -> dict[str, Any]:
        record = {
            "sequence": self._sequence, "model": self.model, "model_provider": self.model_provider,
            "effort_requested": self.effort,
            "effort_sent": self.effort_sent, "duration_s": round(time.time() - started, 3),
            "retries": attempts, "elided_messages": self.elided_messages,
            "usage": (response or {}).get("usage"), "provider": (response or {}).get("provider"),
        }
        return record


class _Transient(Exception):
    pass


def _chars(message: dict[str, Any]) -> int:
    content = message.get("content")
    if isinstance(content, list):
        total = sum(len(part.get("text", "")) for part in content) + 1000 * sum(
            1 for part in content if part.get("type") == "image_url")
    else:
        total = len(str(content or ""))
    return (total + len(json.dumps(message.get("tool_calls") or ""))
            + len(json.dumps(message.get("reasoning_details") or "")))


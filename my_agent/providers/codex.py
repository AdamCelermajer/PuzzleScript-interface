"""Codex provider: OpenAI's Responses API on the ChatGPT Codex backend, with the Codex OAuth login.

The login is the bank's "codex" entry (my_agent/auth/bank.py). The access token is refreshed when it
is about to expire or a call returns 401, and the new tokens are saved back in the bank. The Codex
backend is not a documented public API: it can change.
"""
import json
import uuid

from my_agent.auth import codex_login
from my_agent.auth.bank import Bank
from my_agent.messages import Reply, Request
from my_agent.providers.common import AuthExpired, ProviderError, data_url, post

URL = "https://chatgpt.com/backend-api/codex/responses"
EFFORT = {"max": "xhigh"}


class CodexProvider:
    def __init__(self, model: str, bank: Bank, *, name: str = "codex", url: str = URL,
                 headers: dict | None = None, timeout: float = 600, attempts: int = 6) -> None:
        self.model, self.url, self.timeout, self.attempts = model, url, timeout, attempts
        self.bank, self.name = bank, name
        self.entry = bank.get(name)
        self.extra_headers = dict(headers or {})
        self.session = str(uuid.uuid4())

    # -- login ---------------------------------------------------------------------
    def _refresh(self) -> None:
        self.entry = codex_login.refresh(self.entry)
        self.bank.set(self.name, self.entry)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.entry['access']}", "chatgpt-account-id": self.entry["account_id"],
                "accept": "text/event-stream", "session-id": self.session, **self.extra_headers}

    # -- one call ------------------------------------------------------------------
    def call(self, request: Request) -> Reply:
        if codex_login.expires_soon(self.entry):
            self._refresh()
        body = self.body(request)
        try:
            raw = post(self.url, body, self._headers(), timeout=self.timeout, attempts=self.attempts)
        except AuthExpired:
            self._refresh()
            raw = post(self.url, body, self._headers(), timeout=self.timeout, attempts=self.attempts)
        return self.reply(raw)

    def body(self, request: Request) -> dict:
        settings = request.settings
        items: list[dict] = []
        if request.system:
            items.append({"type": "message", "role": "developer",
                          "content": [{"type": "input_text", "text": request.system}]})
        for message in request.messages:
            role = message["role"]
            if role == "user":
                items.append({"type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": message["content"]},
                    *[{"type": "input_image", "image_url": data_url(path)} for path in message.get("images") or []]]})
            elif role == "assistant":
                for reasoning in (message.get("extra") or {}).get("reasoning_items") or []:
                    items.append(reasoning)
                if message.get("content"):
                    items.append({"type": "message", "role": "assistant",
                                  "content": [{"type": "output_text", "text": message["content"]}]})
                for call in message.get("tool_calls") or []:
                    items.append({"type": "function_call", "call_id": call["id"], "name": call["name"],
                                  "arguments": call["arguments"]})
            elif role == "tool":
                items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                              "output": message["content"]})
        body: dict = {"model": self.model, "input": items,
                      "tools": [{"type": "function", **tool, "strict": False} for tool in request.tools],
                      "tool_choice": "auto", "parallel_tool_calls": False, "store": False, "stream": True,
                      "include": ["reasoning.encrypted_content"], "prompt_cache_key": self.session}
        if settings.get("effort"):
            body["reasoning"] = {"effort": EFFORT.get(settings["effort"], settings["effort"])}
        if settings.get("summary"):
            body.setdefault("reasoning", {})["summary"] = settings["summary"]
        body.update(settings.get("extra") or {})
        return body

    @staticmethod
    def reply(raw: bytes) -> Reply:
        """Read the event stream: keep each finished output item and the final usage."""
        items, usage, failure = [], {}, None
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if not line.startswith("data:"):
                continue
            try:
                event = json.loads(line[5:].strip())
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "response.output_item.done":
                items.append(event["item"])
            elif kind == "response.completed":
                usage = (event.get("response") or {}).get("usage") or {}
            elif kind in ("response.failed", "response.incomplete", "error"):
                failure = event
        if failure is not None and not items:
            raise ProviderError(f"Codex call failed: {json.dumps(failure)[:1000]}")
        text, thinking, calls, reasoning = [], [], [], []
        for item in items:
            if item.get("type") == "message":
                text += [part.get("text", "") for part in item.get("content") or [] if part.get("type") == "output_text"]
            elif item.get("type") == "reasoning":
                thinking += [part.get("text", "") for part in item.get("summary") or []]
                if item.get("encrypted_content"):
                    # Sent back without its id: with store=false the server keeps nothing to point at.
                    reasoning.append({"type": "reasoning", "summary": item.get("summary") or [],
                                      "encrypted_content": item["encrypted_content"]})
            elif item.get("type") == "function_call":
                calls.append({"id": item["call_id"], "name": item["name"], "arguments": item.get("arguments") or "{}"})
        return Reply(
            text="".join(text),
            thinking="\n".join(thinking),
            tool_calls=calls,
            usage={"input": usage.get("input_tokens") or 0, "output": usage.get("output_tokens") or 0,
                   "reasoning": (usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0,
                   "cached": (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0, "cost": None},
            raw={"items": items, "usage": usage},
            extra={"reasoning_items": reasoning} if reasoning else {},
        )

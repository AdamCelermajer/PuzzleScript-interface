"""Chat-completions provider: OpenRouter, NanoGPT, vLLM or any compatible server, with an API key."""
import json

from my_agent.messages import Reply, Request
from my_agent.providers.common import ProviderError, data_url, post

# OpenRouter's reasoning parameter has no "max"; xhigh is its ceiling.
EFFORT = {"max": "xhigh"}
SAMPLING = ("max_tokens", "temperature", "top_p", "top_k")


class ChatProvider:
    def __init__(self, url: str, key: str, model: str, *, pin: str | None = None,
                 timeout: float = 600, attempts: int = 6) -> None:
        self.url, self.key, self.model, self.pin = url, key, model, pin
        self.timeout, self.attempts = timeout, attempts

    def call(self, request: Request) -> Reply:
        settings = request.settings
        body: dict = {"model": self.model, "messages": self.messages(request), "usage": {"include": True}}
        if request.tools:
            body["tools"] = [{"type": "function", "function": tool} for tool in request.tools]
        if self.pin:
            body["provider"] = {"order": [self.pin], "allow_fallbacks": False}
        if settings.get("effort"):
            body["reasoning"] = {"effort": EFFORT.get(settings["effort"], settings["effort"])}
        for name in SAMPLING:
            if settings.get(name) is not None:
                body[name] = settings[name]
        body.update(settings.get("extra") or {})
        for attempt in range(3):  # a 200 with no message is an upstream hiccup
            data = json.loads(post(self.url, body, {"Authorization": f"Bearer {self.key}"},
                                   timeout=self.timeout, attempts=self.attempts))
            if data.get("choices") and isinstance(data["choices"][0].get("message"), dict):
                return self.reply(data)
        raise ProviderError(f"no message in reply: {json.dumps(data.get('error') or data)[:500]}")

    def messages(self, request: Request) -> list[dict]:
        out = [{"role": "system", "content": request.system}] if request.system else []
        for message in request.messages:
            role = message["role"]
            if role == "user":
                images = message.get("images") or []
                content = message["content"] if not images else [
                    {"type": "text", "text": message["content"]},
                    *[{"type": "image_url", "image_url": {"url": data_url(path)}} for path in images]]
                out.append({"role": "user", "content": content})
            elif role == "assistant":
                item: dict = {"role": "assistant", "content": message.get("content") or ""}
                if message.get("tool_calls"):
                    item["tool_calls"] = [{"id": call["id"], "type": "function",
                                           "function": {"name": call["name"], "arguments": call["arguments"]}}
                                          for call in message["tool_calls"]]
                details = (message.get("extra") or {}).get("reasoning_details")
                if details:
                    item["reasoning_details"] = details
                out.append(item)
            elif role == "tool":
                out.append({"role": "tool", "tool_call_id": message["tool_call_id"], "content": message["content"]})
        return out

    @staticmethod
    def reply(data: dict) -> Reply:
        message = data["choices"][0]["message"]
        calls = []
        for index, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            arguments = function.get("arguments") or "{}"
            calls.append({"id": call.get("id") or f"call_{index}", "name": function.get("name", ""),
                          "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments)})
        usage = data.get("usage") or {}
        return Reply(
            text=message.get("content") or "",
            thinking=message.get("reasoning") or "",
            tool_calls=calls,
            usage={"input": usage.get("prompt_tokens") or 0, "output": usage.get("completion_tokens") or 0,
                   "reasoning": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
                   "cached": (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
                   "cost": usage.get("cost")},
            raw=data,
            extra={"reasoning_details": message["reasoning_details"]} if message.get("reasoning_details") else {},
        )

"""Our own conversation format, the same whichever provider is used.

One message is a plain dict:
  {"role": "user", "content": "...", "images": ["path.png"]}            (images optional)
  {"role": "assistant", "content": "...", "thinking": "...", "tool_calls": [...], "extra": {...}}
  {"role": "tool", "tool_call_id": "...", "content": "..."}
A tool call is {"id", "name", "arguments"}; arguments is the JSON string the model wrote.
"thinking" is for logs only. "extra" is provider data that may be sent back on the next call
(OpenRouter reasoning_details, Codex encrypted reasoning); drop it and it is never sent again.
"""
from dataclasses import dataclass, field


@dataclass
class Request:
    system: str                                   # system prompt
    messages: list[dict]                          # what the model sees this call
    tools: list[dict]                             # tools offered this call: {"name", "description", "parameters"}
    settings: dict = field(default_factory=dict)  # model, max_tokens, temperature, effort...


@dataclass
class Reply:
    text: str
    thinking: str
    tool_calls: list[dict]   # each: {"id", "name", "arguments"}
    usage: dict              # tokens and cost: {"input", "output", "reasoning", "cached", "cost"}
    raw: dict                # the provider's full answer, untouched
    extra: dict = field(default_factory=dict)  # provider data to send back next call (see above)

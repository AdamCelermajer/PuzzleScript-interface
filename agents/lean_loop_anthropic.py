"""lean-loop's connection to the Claude API directly (``anthropic/<model>``, e.g. ``anthropic/claude-haiku-5-5``).

lean-loop keeps its conversation in the chat-completions shape it uses for OpenRouter and vLLM. For an
``anthropic/`` model, ``LeanLoopSession._call`` hands each call to ``call`` here, which:

- turns the history into a Messages API request: the system message becomes ``system``; a ``tool`` message
  becomes a ``tool_result`` block; a picture (a ``data:`` URL) becomes a base64 ``image`` block; consecutive
  messages of one role are merged; an assistant message sent before goes back as the content blocks the API
  returned (``CONTENT``: thinking blocks with their signatures, unchanged, as the API requires);
- sends it with the official SDK, streamed, through the session's call recorder; thinking is adaptive with a
  readable summary (``display: "summarized"``), the depth is ``output_config.effort`` (the run's effort, as
  given), and the whole prompt is cached (top-level ``cache_control``). No temperature/top_p/top_k: the API
  refuses them;
- turns the reply back into a chat-completions assistant message (text, ``tool_calls``, ``reasoning`` = the
  thinking summary) with the original blocks kept under ``CONTENT``, and its usage into the usage fields
  lean-loop counts (cost estimated from ``PRICES``).

The SDK retries connection errors, 408/409/429 and 5xx itself (``max_retries``). A 400 saying the prompt is
over the context is raised as lean-loop's context-full error, so lean-loop summarizes and tries again.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import anthropic

from agents.base import AgentError
from agents.lean_loop import CHARS_PER_TOKEN, CONTEXT_FULL, ThinkingOverLimit, _ContextFull, _Timeout

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
CONTENT = "anthropic_content"  # the reply's content blocks, kept on the assistant message to send back
STOP_REASONS = {"end_turn": "stop", "tool_use": "tool_calls", "max_tokens": "length", "stop_sequence": "stop"}
# $ per million tokens (input, output), from the Claude API price list: (up to LONG prompt tokens, beyond).
# Cache writes cost 1.25x input and cache reads 0.1x input; the cost is an estimate (the API sends none).
LONG = 100_000
PRICES = {"claude-haiku-5-5": ((0.10, 0.50), (0.50, 2.50)),
          "claude-sonnet-5-5": ((2.00, 10.00), (2.00, 10.00)),
          "claude-opus-5-5": ((4.00, 20.00), (4.00, 20.00))}


def blocks(content: Any) -> list[dict[str, Any]]:
    """Chat-completions message content as Messages API content blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    out: list[dict[str, Any]] = []
    for part in content or []:
        if part.get("type") == "text":
            if part.get("text"):
                out.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "image_url":
            url = str((part.get("image_url") or {}).get("url", ""))
            if url.startswith("data:") and ";base64," in url:
                media, data = url[5:].split(";base64,", 1)
                out.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
    return out


def assistant_blocks(message: dict[str, Any]) -> list[dict[str, Any]]:
    """An assistant message as sent back: the API's own blocks when it has them."""
    if message.get(CONTENT):
        return list(message[CONTENT])
    out = blocks(message.get("content"))
    for call in message.get("tool_calls") or []:
        try:
            arguments = json.loads(call["function"].get("arguments") or "{}")
        except ValueError:
            arguments = {}
        out.append({"type": "tool_use", "id": call["id"], "name": call["function"]["name"],
                    "input": arguments if isinstance(arguments, dict) else {}})
    return out


def request(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> tuple[str, list[dict], list[dict]]:
    """(system, messages, tools) for the Messages API from lean-loop's history (as ``_view`` sends it)."""
    system = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
    out: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            continue
        if role == "tool":
            role, content = "user", [{"type": "tool_result", "tool_use_id": message["tool_call_id"],
                                      "content": str(message.get("content") or "(no output)")}]
        elif role == "assistant":
            content = assistant_blocks(message)
        else:
            role, content = "user", blocks(message.get("content"))
        if not content:
            content = [{"type": "text", "text": "(empty)"}]
        if out and out[-1]["role"] == role:  # one turn per role, e.g. all tool results of a reply together
            out[-1]["content"] += content
        else:
            out.append({"role": role, "content": content})
    specs = [{"name": tool["function"]["name"], "description": tool["function"].get("description", ""),
              "input_schema": tool["function"].get("parameters") or {"type": "object", "properties": {}}}
             for tool in tools]
    return system, out, specs


def usage_fields(usage: Any, model: str) -> dict[str, Any]:
    """The reply's usage in the fields lean-loop counts (prompt/completion tokens, cached tokens, cost)."""
    fresh = int(getattr(usage, "input_tokens", 0) or 0)
    written = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    output = int(getattr(usage, "output_tokens", 0) or 0)
    prompt = fresh + written + read
    fields: dict[str, Any] = {"prompt_tokens": prompt, "completion_tokens": output,
                              "prompt_tokens_details": {"cached_tokens": read, "cache_write_tokens": written}}
    price = PRICES.get(model)
    if price:
        per_in, per_out = price[1] if prompt > LONG else price[0]
        fields["cost"] = (fresh * per_in + written * per_in * 1.25 + read * per_in * 0.1 + output * per_out) / 1e6
    return fields


def call(session, messages: list[dict[str, Any]], deadline: float, raw: Path, tool_choice: str, kind: str) -> dict[str, Any]:
    """One streamed Messages API call for ``session`` (a LeanLoopSession); returns the assistant message."""
    session._sequence += 1
    system, history, tools = request(messages, session.tools)
    seconds = max(1.0, min(session.request_timeout, deadline - time.monotonic()))
    client = anthropic.Anthropic(api_key=session._key, base_url=session.api_url.removesuffix("/v1/messages"),
                                 max_retries=session.max_attempts - 1, timeout=seconds)
    body = {"model": session.native_model, "max_tokens": session.max_tokens, "system": system,
            "messages": history, "tools": tools, "tool_choice": {"type": tool_choice},
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": session.effort}, "cache_control": {"type": "ephemeral"}}
    thinking = 0
    try:
        with client.messages.stream(**body) as stream:
            for event in stream:
                if time.monotonic() >= deadline:
                    raise _Timeout()
                delta = getattr(event, "delta", None) if event.type == "content_block_delta" else None
                if delta is not None and delta.type == "thinking_delta":
                    thinking += len(delta.thinking)
                    if session.thinking_fail_limit and thinking / CHARS_PER_TOKEN > session.thinking_fail_limit:
                        raise ThinkingOverLimit(f"thinking_over_limit: the reply's thinking passed {session.thinking_fail_limit} "
                                         f"tokens (about {thinking} characters of its summary); the reply was cut")
            final = stream.get_final_message()
    except anthropic.APITimeoutError:
        raise _Timeout() from None
    except anthropic.BadRequestError as exc:
        text = str(exc)
        if CONTEXT_FULL.search(text):
            raise _ContextFull(f"HTTP 400: {text[:1000]}") from None
        raise AgentError(f"HTTP 400: {text[:1000]}") from None
    except anthropic.APIStatusError as exc:
        raise AgentError(f"HTTP {exc.status_code}: {str(exc)[:1000]}") from None
    except anthropic.APIConnectionError as exc:
        raise AgentError(f"model call failed: {type(exc).__name__}: {exc}") from None
    content = [block.to_dict() for block in final.content]
    text = "".join(block.get("text", "") for block in content if block.get("type") == "text")
    reasoning = "\n".join(block.get("thinking", "") for block in content if block.get("type") == "thinking"
                          and block.get("thinking"))
    message: dict[str, Any] = {"role": "assistant", "content": text, CONTENT: content}
    uses = [block for block in content if block.get("type") == "tool_use"]
    if uses:
        message["tool_calls"] = [{"id": block["id"], "type": "function",
                                  "function": {"name": block["name"], "arguments": json.dumps(block.get("input") or {})}}
                                 for block in uses]
    if reasoning:
        message["reasoning"] = reasoning
    usage = usage_fields(final.usage, session.native_model)
    session._add_usage(usage)
    session._last_prompt_tokens = usage["prompt_tokens"]
    session._finish_reason = STOP_REASONS.get(str(final.stop_reason), str(final.stop_reason))
    with raw.open("a", encoding="utf-8") as stream_log:
        stream_log.write(json.dumps({"call": kind, "reply": message, "usage": usage, "provider": "anthropic",
                                     "finish_reason": session._finish_reason, "stop_reason": final.stop_reason,
                                     "retries": []}, default=str) + "\n")
    return message


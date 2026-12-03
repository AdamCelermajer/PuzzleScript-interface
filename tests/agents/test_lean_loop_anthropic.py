"""lean-loop on the Claude API directly (agents/lean_loop_anthropic.py), with a fake SDK client (no real call):
the request built from the history, a tool loop with the reply's own blocks sent back, usage and cost."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agents import lean_loop, lean_loop_anthropic
from agents.base import AgentError
from agents.lean_loop_anthropic import CONTENT, request, usage_fields
from agents.registry import create_session, resolve_model_for


@pytest.fixture(autouse=True)
def private_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_PRIVATE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setenv("AVO_ANTHROPIC_KEY_FILE", str(key))
    for name in lean_loop.SWITCHES:
        monkeypatch.delenv(f"LEAN_LOOP_{name.upper()}", raising=False)


class Block(dict):
    def to_dict(self):
        return dict(self)


def reply(*content: dict, stop: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(content=[Block(block) for block in content], stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=50, cache_creation_input_tokens=1000,
                                                 cache_read_input_tokens=2000, output_tokens=200))


class FakeClient:
    """Stands in for anthropic.Anthropic: replays scripted replies, records each request body."""
    bodies: list[dict] = []
    script: list[SimpleNamespace] = []
    options: list[dict] = []

    def __init__(self, **options) -> None:
        FakeClient.options.append(options)
        self.messages = self

    def stream(self, **body):
        FakeClient.bodies.append(json.loads(json.dumps(body)))
        final = FakeClient.script.pop(0)
        events = [SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="thinking_delta", thinking="hm"))]

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def __iter__(self):
                return iter(events)

            def get_final_message(self):
                return final

        return Stream()


def test_anthropic_models_run_on_lean_loop_only():
    assert resolve_model_for("lean-loop", "anthropic/claude-haiku-5-5") == ("anthropic", "claude-haiku-5-5")
    for agent in ("bare", "opencode"):
        with pytest.raises(AgentError, match="lean-loop agent only"):
            resolve_model_for(agent, "anthropic/claude-haiku-5-5")


def test_the_request_merges_tool_results_and_sends_pictures_and_the_replys_own_blocks():
    blocks = [{"type": "thinking", "thinking": "t", "signature": "sig"},
              {"type": "tool_use", "id": "a", "name": "do", "input": {"action": "ACTION1"}}]
    history = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "go"},
               {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function",
                "function": {"name": "do", "arguments": "{}"}}], CONTENT: blocks},
               {"role": "tool", "tool_call_id": "a", "content": "moved"},
               {"role": "user", "content": [{"type": "text", "text": "Attached media from tool result:"},
                                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
    tools = [{"type": "function", "function": {"name": "do", "description": "act", "parameters": {"type": "object"}}}]
    system, messages, specs = request(history, tools)
    assert system == "SYS" and specs == [{"name": "do", "description": "act", "input_schema": {"type": "object"}}]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[1]["content"] == blocks  # thinking with its signature, unchanged
    assert messages[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "a", "content": "moved"},
        {"type": "text", "text": "Attached media from tool result:"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}]


def test_usage_and_cost():
    fields = usage_fields(reply().usage, "claude-haiku-5-5")
    assert fields["prompt_tokens"] == 3050 and fields["completion_tokens"] == 200
    assert fields["cost"] == pytest.approx((50 * 0.10 + 1000 * 0.125 + 2000 * 0.01 + 200 * 0.50) / 1e6)
    assert "cost" not in usage_fields(reply().usage, "claude-unknown")


def test_a_tool_loop_on_the_claude_api(tmp_path, monkeypatch):
    monkeypatch.setattr(lean_loop_anthropic.anthropic, "Anthropic", FakeClient)
    FakeClient.bodies, FakeClient.options = [], []
    FakeClient.script = [
        reply({"type": "thinking", "thinking": "look first", "signature": "s1"},
              {"type": "tool_use", "id": "t1", "name": "write", "input": {"filePath": "a.txt", "content": "x"}},
              stop="tool_use"),
        reply({"type": "text", "text": "done"})]
    session = create_session("lean-loop")
    session.start(tmp_path / "ws", "SYSTEM PROMPT", "anthropic/claude-haiku-5-5", "low", "player", tmp_path / "analysis")
    session.turn("play")
    assert (tmp_path / "ws" / "a.txt").read_text(encoding="utf-8") == "x"
    first, second = FakeClient.bodies
    assert first["model"] == "claude-haiku-5-5" and first["system"] == "SYSTEM PROMPT"
    assert first["output_config"] == {"effort": "low"} and first["thinking"]["type"] == "adaptive"
    assert not {"temperature", "top_p", "top_k"} & set(first)
    assert second["messages"][1]["content"][0] == {"type": "thinking", "thinking": "look first", "signature": "s1"}
    assert second["messages"][2]["content"][0]["type"] == "tool_result"
    assert FakeClient.options[0]["base_url"].startswith("http://127.0.0.1") and FakeClient.options[0]["api_key"] == "test-key"
    assert session.messages[2]["reasoning"] == "look first" and session._finish_reason == "stop"

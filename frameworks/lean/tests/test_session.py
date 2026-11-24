"""The lean harness session against the fake model server: request fields per cap, budget forcing,
the pinned-provider check, and recording (calls/, raw/, events)."""
from __future__ import annotations

import json

import pytest

from frameworks.lean.tests.fake_model import FakeModel
from harnesses.base import HarnessError
from harnesses.lean import ChatClient, LeanSession, ProviderError


@pytest.fixture
def fake(monkeypatch):
    model = FakeModel([]).start()
    monkeypatch.setenv("VAST_LLM_BASE_URL", model.url)
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    yield model
    model.stop()


def session(tmp_path, cap="unlimited", method="auto"):
    new = LeanSession()
    new.thinking_cap, new.cap_method, new.driver = cap, method, "lean"
    return new.start(tmp_path / "work", "SYSTEM", "vast/fake", "xhigh", "player", tmp_path / "out")


def test_unlimited_sends_no_budget_and_records(fake, tmp_path):
    fake.replies = [{"thinking": "let me look", "text": "<act>ACTION1</act>", "reasoning_tokens": 120}]
    lean = session(tmp_path)
    result = lean.turn("STATE")
    lean.close()
    body = fake.requests[0]
    assert body["messages"] == [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": "STATE"}]
    assert body["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "xhigh"}
    assert "thinking_token_budget" not in body and body["max_tokens"] == 64_000
    assert body["temperature"] == 1.0 and body["top_k"] == 20
    assert result.text == "<act>ACTION1</act>" and result.usage["reasoning"] == 120
    assert lean.replies[0]["thinking_tokens"] == 120 and lean.replies[0]["calls"] == 1
    out = tmp_path / "out"
    assert json.loads((out / "calls" / "0001.json").read_text(encoding="utf-8"))["request"]["max_tokens"] == 64_000
    assert (out / "raw" / "turn-1.jsonl").is_file()
    kinds = [json.loads(line)["type"] for line in (out / "agent_events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["reasoning", "message", "usage", "turn_end"]
    assert json.loads((out / "session.json").read_text(encoding="utf-8"))["thinking_cap"] == "unlimited"


def test_server_cap_on_vllm(fake, tmp_path):
    fake.replies = [{"thinking": "short", "text": "<act>ACTION2</act>", "reasoning_tokens": 3900}]
    lean = session(tmp_path, "4k")
    lean.turn("STATE")
    lean.close()
    body = fake.requests[0]
    assert body["thinking_token_budget"] == 4000 and body["max_tokens"] == 12_000
    assert lean.replies[0]["over_cap"] is False and lean.method == "server"


def test_server_cap_violation_is_recorded(fake, tmp_path):
    fake.replies = [{"thinking": "long", "text": "<act>ACTION2</act>", "reasoning_tokens": 9000}]
    lean = session(tmp_path, "4k", "server")
    lean.turn("STATE")
    lean.close()
    assert lean.replies[0]["over_cap"] is True


def test_budget_forcing_cuts_and_answers_with_thinking_off(fake, tmp_path):
    fake.replies = [{"thinking": "searching " * 500, "text": "", "finish": "length", "reasoning_tokens": 1000},
                    {"thinking": "", "text": "<act>ACTION3</act>", "reasoning_tokens": 0}]
    lean = session(tmp_path, "1k", "forcing")
    result = lean.turn("STATE")
    lean.close()
    first, second = fake.requests
    assert first["max_tokens"] == 1000 and "thinking_token_budget" not in first
    assert second["chat_template_kwargs"]["enable_thinking"] is False
    assert "cut at the limit of 1000 thinking tokens" in second["messages"][1]["content"]
    assert "searching searching" in second["messages"][1]["content"]
    assert result.text == "<act>ACTION3</act>"
    record = lean.replies[0]
    assert record["forced"] and record["calls"] == 2 and record["thinking_tokens"] == 1000 and not record["over_cap"]


def test_thinking_off_and_forced_action_turn(fake, tmp_path):
    fake.replies = [{"text": "<act>ACTION4</act>", "reasoning_tokens": 0}]
    lean = session(tmp_path, "off")
    lean.turn("STATE")
    lean.close()
    assert fake.requests[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert fake.requests[0]["temperature"] == 0.7
    assert lean.replies[0]["thinking_on"] is False
    lean2 = session(tmp_path / "b")
    lean2.turn("STATE", thinking=False)  # the player's forced action
    lean2.close()
    assert fake.requests[1]["chat_template_kwargs"] == {"enable_thinking": False}


def test_openrouter_body_and_pinned_provider(fake):
    client = ChatClient(fake.url + "/chat/completions", "k", "qwen/qwen3.8-27b", provider="openrouter", pin="chutes")
    body = client.body([{"role": "user", "content": "x"}], thinking=True, budget=None, max_tokens=100, effort="xhigh",
                       temperature=None)
    assert body["provider"] == {"order": ["chutes"], "allow_fallbacks": False}
    assert body["reasoning"] == {"effort": "xhigh"} and body["usage"] == {"include": True}
    capped = client.body([], thinking=True, budget=4000, max_tokens=100, effort="xhigh", temperature=None)
    assert capped["reasoning"] == {"max_tokens": 4000}
    assert client.body([], thinking=False, budget=None, max_tokens=100, effort="xhigh",
                       temperature=None)["reasoning"] == {"enabled": False}
    fake.replies = [{"text": "ok", "provider": "Chutes"}, {"text": "ok", "provider": "SomeoneElse"}]
    assert client.call(body)["text"] == "ok"
    with pytest.raises(ProviderError, match="SomeoneElse"):
        client.call(body)


def test_bad_cap_value(fake, tmp_path):
    with pytest.raises(HarnessError):
        session(tmp_path, "2k")


def openrouter_session(tmp_path, fake, monkeypatch, cap):
    """An OpenRouter session pinned to Chutes whose calls go to the fake server instead (no network)."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    new = LeanSession()
    new.thinking_cap, new.driver = cap, "lean"
    new.start(tmp_path / "work", "SYSTEM", "openrouter/qwen/qwen3.8-27b", "xhigh", "player", tmp_path / "out",
              provider="chutes")
    new.client.url = fake.url + "/chat/completions"
    return new


def test_openrouter_4k_auto_is_budget_forcing(fake, tmp_path, monkeypatch):
    fake.replies = [{"thinking": "x " * 100, "text": "", "finish": "length", "reasoning_tokens": 4000, "provider": "Chutes"},
                    {"text": "<act>ACTION1</act>", "reasoning_tokens": 0, "provider": "Chutes"}]
    lean = openrouter_session(tmp_path, fake, monkeypatch, "4k")
    result = lean.turn("STATE")
    lean.close()
    assert lean.method == "forcing" and result.text == "<act>ACTION1</act>"
    first, second = fake.requests
    assert first["max_tokens"] == 4000 and first["reasoning"] == {"effort": "xhigh"}
    assert first["provider"] == {"order": ["chutes"], "allow_fallbacks": False}
    assert second["reasoning"] == {"enabled": False}
    assert lean.replies[0]["forced"] and not lean.replies[0]["over_cap"]


def test_wrong_provider_stops_the_run_on_the_first_reply(fake, tmp_path, monkeypatch):
    from frameworks.lean import prompt
    from frameworks.lean.player import LeanPlayer
    from frameworks.lean.tests.test_recorded import RecordedServer, load
    from harnesses.lean import WrongProvider

    fake.replies = [{"text": "<act>ACTION3</act>", "provider": "SomeoneElse"}]
    lean = openrouter_session(tmp_path, fake, monkeypatch, "unlimited")
    player = LeanPlayer(RecordedServer(load("modality-0001-first60.jsonl")), lean, prompt.Tools(), tmp_path,
                        tmp_path, max_replies=10)
    with pytest.raises(WrongProvider):
        player.run()
    lean.close()
    assert len(fake.requests) == 1 and player.server.actions == []


def test_lean_harness_refuses_other_frameworks(fake, tmp_path):
    new = LeanSession()  # a baseline run would create it without driver = "lean"
    with pytest.raises(HarnessError, match="only under --framework lean"):
        new.start(tmp_path / "work", "SYSTEM", "vast/fake", "xhigh", "player", tmp_path / "out")

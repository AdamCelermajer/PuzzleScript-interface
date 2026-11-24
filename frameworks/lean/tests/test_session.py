"""The lean harness session against the fake model server (streamed): request fields per cap, the 15k
thinking limit, the wall deadline, the picture, budget forcing, the pinned-provider check, and recording
(calls/, raw/, events)."""
from __future__ import annotations

import base64
import json
import time

import pytest

from pathlib import Path

from frameworks.lean import prompt
from frameworks.lean.player import LeanPlayer
from frameworks.lean.tests.fake_model import FakeModel
from frameworks.lean.tests.test_recorded import RecordedServer, load
from harnesses.base import HarnessError
from harnesses.lean import ChatClient, LeanSession, ProviderError, WrongProvider

# A valid 1x1 PNG.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


@pytest.fixture
def fake(monkeypatch):
    model = FakeModel([]).start()
    monkeypatch.setenv("VAST_LLM_BASE_URL", model.url)
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    yield model
    model.stop()


def session(tmp_path, cap="unlimited", method="auto", limit=15_000, deadline=None, counter="chars"):
    new = LeanSession()
    new.thinking_cap, new.cap_method, new.driver, new.thinking_fail_limit = cap, method, "lean", limit
    new.deadline, new.fail_counter = deadline, counter
    return new.start(tmp_path / "work", "SYSTEM", "vast/fake", "xhigh", "player", tmp_path / "out")


def player_for(lean, tmp_path, **tools) -> LeanPlayer:
    """A player on recorded Modality moves (the first recorded action is ACTION1)."""
    return LeanPlayer(RecordedServer(load("modality-0001-first60.jsonl")), lean, prompt.Tools(**tools), tmp_path / "work",
                      tmp_path / "out", max_replies=1)


def test_unlimited_streams_with_the_belt_and_records(fake, tmp_path):
    fake.replies = [{"thinking": "let me look", "text": "<act>ACTION1</act>", "reasoning_tokens": 120}]
    lean = session(tmp_path)
    result = lean.turn("STATE")
    lean.close()
    body = fake.requests[0]
    assert body["messages"] == [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": "STATE"}]
    assert body["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "xhigh"}
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
    assert "thinking_token_budget" not in body and body["max_tokens"] == 23_000  # 15k limit + 8k answer
    assert body["temperature"] == 1.0 and body["top_k"] == 20
    assert result.text == "<act>ACTION1</act>" and result.usage["reasoning"] == 120
    record = lean.replies[0]
    assert record["thinking_tokens"] == 120 and not record["estimated"] and record["thinking_chunks"] == 120
    assert record["calls"] == 1 and not record.get("thinking_fail")
    out = tmp_path / "out"
    assert json.loads((out / "calls" / "0001.json").read_text(encoding="utf-8"))["request"]["max_tokens"] == 23_000
    assert (out / "raw" / "turn-1.jsonl").is_file()
    kinds = [json.loads(line)["type"] for line in (out / "agent_events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["reasoning", "message", "usage", "turn_end"]
    manifest = json.loads((out / "session.json").read_text(encoding="utf-8"))
    assert manifest["thinking_cap"] == "unlimited" and manifest["thinking_fail_limit"] == 15_000


def test_limit_off_keeps_the_old_output_limit(fake, tmp_path):
    fake.replies = [{"thinking": "a", "text": "<act>ACTION1</act>", "reasoning_tokens": 1}]
    lean = session(tmp_path, limit=0)
    lean.turn("STATE")
    lean.close()
    assert fake.requests[0]["max_tokens"] == 64_000


# -- item 1: the 15k thinking limit ------------------------------------------------------
def test_20k_thinking_is_cut_early_and_ends_the_run_as_a_fail(fake, tmp_path):
    fake.replies = [{"thinking": "step " * 20_000, "text": "<act>ACTION3</act>", "reasoning_tokens": 20_000,
                     "pause": 0.001}]
    lean = session(tmp_path)
    player = player_for(lean, tmp_path)
    reason = player.run()
    closed = time.monotonic()
    lean.close()
    assert reason == "thinking_over_15k"
    assert player.server.actions == []  # no move played after it
    stream = fake.streams[0]
    for _ in range(40):  # the server notices the hang-up at its next write
        if stream["hung_up"] is not None:
            break
        time.sleep(0.05)
    assert stream["hung_up"] is not None and stream["hung_up"] - closed < 2
    assert stream["sent"] < stream["planned"] == 20_000
    record = lean.replies[0]
    assert record["thinking_fail"] and record["cut"] == "thinking_limit" and record["estimated"]
    assert record["thinking_chars"] > 75_000  # the character counter cuts above 5 characters per token
    assert record["thinking_tokens"] == round(record["thinking_chars"] / 2.4)  # no billed count on vLLM: estimate
    out = tmp_path / "out"
    for name in ("prompt.md", "thinking.txt", "why.md"):
        assert (out / "fail" / name).is_file()
    thinking = (out / "fail" / "thinking.txt").read_text(encoding="utf-8")
    assert len(thinking) == record["thinking_chars"] > 16_000  # all of it, not the 16,000-character event text
    assert "# State message (reply 1)" in (out / "fail" / "prompt.md").read_text(encoding="utf-8")
    why = (out / "fail" / "why.md").read_text(encoding="utf-8")
    assert "no model was called" in why and "| Section | Characters | About tokens |" in why
    assert "Most repeated 6-word phrases" in why and "First paragraph" in why
    assert player.fail["reply"] == 1 and player.fail["thinking_tokens"] > 15_000 and player.fail["estimated"]
    rows = [json.loads(line) for line in (out / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["error"] == "thinking_over_15k" and rows[-1]["played"] == 0
    # the recorder saved the cut call
    assert (out / "calls" / "0001.json").is_file()


def test_the_chunk_counter_cuts_after_7110_chunks(fake, tmp_path):
    fake.replies = [{"thinking": "step " * 20_000, "text": "<act>ACTION1</act>", "reasoning_tokens": 20_000}]
    lean = session(tmp_path, counter="chunks")
    player = player_for(lean, tmp_path)
    assert player.run() == "thinking_over_15k"
    lean.close()
    record = lean.replies[0]
    assert record["thinking_chunks"] == 7_111 and record["thinking_tokens"] == round(7_111 / 0.474) > 15_000


def test_the_default_counter_cuts_at_whichever_comes_first(fake, tmp_path):
    from harnesses.lean import FAIL_COUNTER
    assert FAIL_COUNTER == "both"
    # long words: the character count passes 75,000 before the chunks reach 7,110
    fake.replies = [{"thinking": "x" * 200_000, "chunks": 10_000, "text": "<act>ACTION1</act>", "reasoning_tokens": 30_000}]
    lean = session(tmp_path, counter="both")
    player = player_for(lean, tmp_path)
    assert player.run() == "thinking_over_15k"
    lean.close()
    record = lean.replies[0]
    assert record["thinking_chars"] == 75_020 and record["thinking_chunks"] == 3_751  # 20 characters a chunk


def test_no_recorded_reply_would_have_been_cut_early():
    from harnesses.lean import FAIL_CHUNKS_PER_TOKEN
    data = json.loads((Path(__file__).with_name("data") / "stage1-chunks.json").read_text(encoding="utf-8"))["points"]
    assert len(data) == 161
    threshold = int(15_000 * FAIL_CHUNKS_PER_TOKEN)
    assert threshold == 7_110
    early = [p for p in data if p["tokens"] <= 15_000 and p["chunks"] > threshold]
    assert early == []
    cut = sorted((p["run"], p["reply"]) for p in data if p["tokens"] > 15_000 and p["chunks"] > threshold)
    assert cut == [("A1", 9), ("A2", 6), ("C1", 3)]  # A3's reply 6 (15,562 tokens, 5,707 chunks) ended by itself


def test_a_character_cut_under_the_limit_by_the_billed_count_is_a_failed_call(fake, tmp_path):
    # prose of 6 characters per token: the character cut comes at 12,500 tokens
    fake.replies = [{"thinking": "abcdef" * 20_000, "chunks": 20_000, "text": "<act>ACTION1</act>", "reasoning_tokens": 20_000}]
    fake.generation = {"native_tokens_reasoning": 12_600, "native_tokens_completion": 12_600, "total_cost": 0.016,
                       "cancelled": True}
    lean = session(tmp_path)
    lean.client.stats_url = fake.url + "/generation"
    result = lean.turn("STATE")
    lean.close()
    record = lean.replies[0]
    assert not record.get("thinking_fail") and record["thinking_tokens"] == 12_600 and not record["estimated"]
    assert "the call is lost" in result.error and record["cost_usd"] == 0.016


def test_a_cut_reply_is_counted_by_its_billed_record(fake, tmp_path):
    fake.replies = [{"thinking": "step " * 20_000, "text": "<act>ACTION1</act>", "reasoning_tokens": 20_000}]
    fake.generation = {"native_tokens_reasoning": 15_400, "native_tokens_completion": 15_400, "total_cost": 0.019,
                       "cancelled": True}
    lean = session(tmp_path)
    lean.client.stats_url = fake.url + "/generation"
    player = player_for(lean, tmp_path)
    assert player.run() == "thinking_over_15k"
    lean.close()
    record = lean.replies[0]
    assert record["thinking_tokens"] == 15_400 and not record["estimated"] and record["billed"]["cancelled"]
    assert record["thinking_source"].startswith("billed")


def test_14k_thinking_is_not_a_fail(fake, tmp_path):
    fake.replies = [{"thinking": "step " * 14_000, "text": "<act>ACTION1</act>", "reasoning_tokens": 14_000, "pause": 0}]
    lean = session(tmp_path)
    player = player_for(lean, tmp_path)
    reason = player.run()
    lean.close()
    assert reason == "reply_budget_exhausted" and player.server.actions == ["ACTION1"]
    assert not lean.replies[0].get("thinking_fail") and lean.replies[0]["thinking_tokens"] == 14_000


def test_a_finished_reply_over_the_limit_by_the_server_count_fails(fake, tmp_path):
    fake.replies = [{"thinking": "short thinking", "chunks": 100, "text": "<act>ACTION3</act>", "reasoning_tokens": 15_001}]
    lean = session(tmp_path)
    player = player_for(lean, tmp_path)
    assert player.run() == "thinking_over_15k"
    lean.close()
    record = lean.replies[0]
    assert record["thinking_tokens"] == 15_001 and not record["estimated"] and not record.get("cut")
    assert player.server.actions == []


def test_the_wall_deadline_holds_inside_a_reply(fake, tmp_path):
    fake.replies = [{"thinking": "slow " * 5_000, "text": "<act>ACTION3</act>", "reasoning_tokens": 5_000, "pause": 0.05}]
    lean = session(tmp_path, deadline=time.monotonic() + 0.5)
    player = player_for(lean, tmp_path)
    started = time.monotonic()
    reason = player.run()
    lean.close()
    assert reason == "wall_budget_exhausted" and time.monotonic() - started < 5
    assert player.server.actions == []
    rows = [json.loads(line) for line in (tmp_path / "out" / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "wall-clock limit passed during the reply" in rows[-1]["error"]
    assert rows[-1]["stops"] and "nothing was played" in rows[-1]["stops"][0]


# -- item 2: the picture -----------------------------------------------------------------
def test_the_picture_is_sent_as_one_image_part_and_saved_as_a_file(fake, tmp_path):
    picture = tmp_path / "frame.png"
    picture.write_bytes(PNG)
    fake.replies = [{"thinking": "I see it", "text": "<act>ACTION1</act>", "reasoning_tokens": 3}]
    lean = session(tmp_path)
    lean.turn("STATE", [picture])
    lean.close()
    content = fake.requests[0]["messages"][1]["content"]
    assert content[0] == {"type": "text", "text": "STATE"}
    assert len(content) == 2 and content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    saved = json.loads((tmp_path / "out" / "calls" / "0001.json").read_text(encoding="utf-8"))
    assert saved["request"]["messages"][1]["content"][1]["image_url"]["url"] == "[image saved as 0001-image-1.png]"
    assert (tmp_path / "out" / "calls" / "0001-image-1.png").read_bytes() == PNG
    assert lean.replies[0]["picture"] is True


def test_the_player_sends_frame_png_unless_switched_off(fake, tmp_path):
    fake.replies = [{"thinking": "a", "text": "<act>ACTION3</act>", "reasoning_tokens": 1}]
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "frame.png").write_bytes(PNG)
    lean = session(tmp_path)
    player_for(lean, tmp_path).run()
    lean.close()
    assert isinstance(fake.requests[0]["messages"][1]["content"], list)
    lean = session(tmp_path / "b")
    player = LeanPlayer(RecordedServer(load("modality-0001-first60.jsonl")), lean, prompt.Tools(picture=False),
                        tmp_path / "work", tmp_path / "b" / "out", max_replies=1)
    player.run()
    lean.close()
    assert isinstance(fake.requests[1]["messages"][1]["content"], str)  # --no-picture: the plain text message


def test_picture_sentence_only_when_on():
    assert "A picture of the current board is attached" in prompt.system_prompt(prompt.Tools())
    assert "picture" not in prompt.system_prompt(prompt.Tools(picture=False))


# -- caps ----------------------------------------------------------------------------------
def test_server_cap_on_vllm(fake, tmp_path):
    fake.replies = [{"thinking": "short", "text": "<act>ACTION2</act>", "reasoning_tokens": 3900, "pause": 0}]
    lean = session(tmp_path, "4k")
    lean.turn("STATE")
    lean.close()
    body = fake.requests[0]
    assert body["thinking_token_budget"] == 4000 and body["max_tokens"] == 12_000
    assert lean.replies[0]["over_cap"] is False and lean.method == "server"


def test_server_cap_violation_is_recorded(fake, tmp_path):
    fake.replies = [{"thinking": "long", "text": "<act>ACTION2</act>", "reasoning_tokens": 9000, "pause": 0}]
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
    assert second["chat_template_kwargs"]["enable_thinking"] is False and second["max_tokens"] == 8000
    assert "cut at the limit of 1000 thinking tokens" in second["messages"][1]["content"]
    assert "searching searching" in second["messages"][1]["content"]
    assert result.text == "<act>ACTION3</act>"
    record = lean.replies[0]
    assert record["forced"] and record["calls"] == 2 and record["thinking_tokens"] == 1000 and not record["over_cap"]
    assert not record["forced_answer_was_cut"]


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
    new.client.stats_url = ""  # never ask the real OpenRouter for a generation record in a test
    return new


def test_openrouter_uncapped_has_the_belt(fake, tmp_path, monkeypatch):
    fake.replies = [{"thinking": "a", "text": "<act>ACTION1</act>", "reasoning_tokens": 1, "provider": "Chutes"}]
    lean = openrouter_session(tmp_path, fake, monkeypatch, "unlimited")
    lean.turn("STATE")
    lean.close()
    assert fake.requests[0]["max_tokens"] == 23_000 and fake.requests[0]["reasoning"] == {"effort": "xhigh"}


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


# -- item 8 in the harness -------------------------------------------------------------------
def test_forcing_passes_a_cut_answer_on(fake, tmp_path):
    fake.replies = [{"thinking": "done thinking", "text": "<notes>half an ans", "finish": "length", "reasoning_tokens": 900},
                    {"text": "<act>ACTION1</act>", "reasoning_tokens": 0}]
    lean = session(tmp_path, "1k", "forcing")
    lean.turn("STATE")
    lean.close()
    note = fake.requests[1]["messages"][1]["content"]
    assert "Your answer was cut at the output limit" in note and "<notes>half an ans" in note
    assert "cut at the limit of 1000 thinking tokens" not in note
    assert lean.replies[0]["forced_answer_was_cut"]


def test_the_players_forced_reply_gets_answer_room_only(fake, tmp_path):
    fake.replies = [{"text": "<act>ACTION1</act>", "reasoning_tokens": 0}]
    lean = session(tmp_path)
    lean.turn("STATE", thinking=False)
    lean.close()
    assert fake.requests[0]["max_tokens"] == 8000 and lean.replies[0]["player_forced"]

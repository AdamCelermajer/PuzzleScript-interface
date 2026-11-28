"""lean-loop with a fake streaming model (no real API call): the request body, stream parsing, tools,
history views, the after_tool hook, context summaries, the thinking cut, timeouts and retries."""
from __future__ import annotations

import io
import json
import sys
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agents import lean_loop
from agents.lean_loop import MEDIA_NOTE, OMITTED_PICTURE, LeanLoopSession
from agents.registry import create_session
from harnesses.agentic import agentic

PNG_A = b"\x89PNG\r\n\x1a\n" + b"A" * 20
PNG_B = b"\x89PNG\r\n\x1a\n" + b"B" * 20


@pytest.fixture(autouse=True)
def private_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_PRIVATE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setenv("AVO_OPENROUTER_KEY_FILE", str(key))
    for name in lean_loop.SWITCHES:
        monkeypatch.delenv(f"LEAN_LOOP_{name.upper()}", raising=False)


# ---------------------------------------------------------------- the fake model
def chunk(delta: dict | None = None, finish: str | None = None, usage: dict | None = None) -> dict:
    data = {"id": "gen-1", "object": "chat.completion.chunk", "model": "qwen/qwen3.8-27b", "provider": "DeepInfra",
            "choices": [{"index": 0, "delta": {"role": "assistant", **(delta or {})}, "finish_reason": finish}]}
    if usage:
        data["usage"] = usage
    return data


def usage(prompt: int = 100, completion: int = 10) -> dict:
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion,
            "cost": 0.001, "prompt_tokens_details": {"cached_tokens": 0},
            "completion_tokens_details": {"reasoning_tokens": 5}}


def sse(chunks: list[dict]) -> list[bytes]:
    lines = [b": OPENROUTER PROCESSING\n", b"\n"]
    for item in chunks:
        lines += [b"data: " + json.dumps(item).encode() + b"\n", b"\n"]
    return lines + [b"data: [DONE]\n", b"\n"]


def thinking(text: str) -> list[dict]:
    """Thinking in pieces, as OpenRouter streams it (reasoning plus reasoning_details by index)."""
    return [chunk({"content": "", "reasoning": piece,
                   "reasoning_details": [{"type": "reasoning.text", "text": piece, "format": "unknown", "index": 0}]})
            for piece in (text[: len(text) // 2], text[len(text) // 2:]) if piece]


def text_reply(text: str, reason: str = "", prompt: int = 100) -> list[bytes]:
    return sse(thinking(reason) + [chunk({"content": text}), chunk({"content": ""}, "stop", usage(prompt))])


def tool_reply(*calls: tuple[str, dict | str], reason: str = "", prompt: int = 100) -> list[bytes]:
    """Each call's arguments arrive split across chunks: id and name first, then the JSON in pieces."""
    chunks = thinking(reason)
    for index, (name, arguments) in enumerate(calls):
        raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
        chunks.append(chunk({"content": None, "tool_calls": [
            {"index": index, "id": f"call-{name}-{index}", "type": "function", "function": {"name": name, "arguments": ""}}]}))
        for start in range(0, len(raw), 7):
            chunks.append(chunk({"content": None, "tool_calls": [{"index": index, "function": {"arguments": raw[start:start + 7]}}]}))
    chunks.append(chunk({"content": ""}, "tool_calls", usage(prompt)))
    return sse(chunks)


class Stream:
    def __init__(self, lines: list[bytes]) -> None:
        self.lines, self.read, self.closed = lines, 0, False

    def __iter__(self):
        for line in self.lines:
            self.read += 1
            yield line

    def close(self) -> None:
        self.closed = True


class FakeModel:
    """Replays scripted replies (lines, an exception, or a function of the body); records every body."""

    def __init__(self, monkeypatch, *script) -> None:
        self.script, self.bodies, self.streams = list(script), [], []
        model = self

        def open_stream(session, payload: bytes):
            model.bodies.append(json.loads(payload))
            item = model.script.pop(0) if model.script else text_reply("done")
            if callable(item) and not isinstance(item, type):
                item = item(model.bodies[-1])
            if isinstance(item, BaseException):
                raise item
            model.streams.append(item if isinstance(item, Stream) else Stream(item))
            return model.streams[-1]

        monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)


def started(tmp_path, model="openrouter/qwen/qwen3.8-27b", effort="max", provider="deepinfra", game_tools=(), **attributes):
    session = create_session("lean-loop")
    assert isinstance(session, LeanLoopSession)
    session.game_tools = list(game_tools)
    for name, value in attributes.items():
        setattr(session, name, value)
    return session.start(tmp_path / "ws", "SYSTEM PROMPT", model, effort, "player", tmp_path / "analysis", provider=provider)


def no_split(messages: list[dict]) -> None:
    """Every assistant tool call is followed at once by its tool results."""
    for i, message in enumerate(messages):
        if message.get("role") == "assistant" and message.get("tool_calls"):
            ids = [call["id"] for call in message["tool_calls"]]
            following = [m.get("tool_call_id") for m in messages[i + 1:i + 1 + len(ids)]]
            assert following == ids, (i, ids, following)


def game_script(tmp_path: Path) -> str:
    script = tmp_path / "game.py"
    script.write_text("import sys\nprint('game:' + ' '.join(sys.argv[1:]))\nprint('note', file=sys.stderr)\n",
                      encoding="utf-8")
    return str(script)


# ---------------------------------------------------------------- body and parsing
def test_a_plain_reply_sends_the_recorded_opencode_body(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, text_reply("Hello.", reason="Thinking about it."))
    session = started(tmp_path)
    result = session.turn("Play.")
    body = model.bodies[0]
    assert list(body) == ["model", "max_tokens", "temperature", "top_p", "top_k", "messages", "reasoning", "usage",
                          "provider", "tools", "tool_choice", "stream"]
    assert (body["model"], body["max_tokens"], body["temperature"], body["top_p"], body["top_k"]) == \
        ("qwen/qwen3.8-27b", 64000, 1, 0.95, 20)
    assert body["reasoning"] == {"effort": "xhigh"} and body["usage"] == {"include": True}
    assert body["provider"] == {"order": ["deepinfra"], "allow_fallbacks": False}
    assert (body["tool_choice"], body["stream"]) == ("auto", True)
    assert [tool["function"]["name"] for tool in body["tools"]] == ["read", "write", "edit", "bash"]
    assert body["messages"] == [{"role": "system", "content": "SYSTEM PROMPT"}, {"role": "user", "content": "Play."}]
    assert (result.text, result.error, result.timed_out) == ("Hello.", "", False)
    assert result.usage["input"] == 100 and result.usage["cost_usd"] == 0.001
    kinds = [event["type"] for event in result.events]
    assert kinds[:2] == ["reasoning", "message"] and kinds[-1] == "turn_end"
    reply = session.messages[-1]
    assert reply["reasoning"] == "Thinking about it."
    assert reply["reasoning_details"] == [{"type": "reasoning.text", "text": "Thinking about it.", "format": "unknown",
                                           "index": 0}]
    manifest = json.loads((session.analysis_dir / "session.json").read_text(encoding="utf-8"))
    assert manifest["capabilities"] == ["after_tool", "context_summary"] and manifest["harness"] == "lean-loop"
    assert (session.analysis_dir / "system_prompt.txt").read_text(encoding="utf-8") == "SYSTEM PROMPT"
    assert session.api_url.startswith(session.recorder_url) and session.recorder.upstream == "https://openrouter.ai"
    session.close()


def test_two_tool_calls_with_split_arguments_and_game_tools(tmp_path, monkeypatch):
    script = game_script(tmp_path)
    tools = [{"name": "do", "description": "Take one action.", "argument": "action",
              "argument_description": "one of the available actions", "command": [sys.executable, script, "do"]},
             {"name": "plan", "description": "Plan.", "command": [sys.executable, script, "plan"]}]
    model = FakeModel(monkeypatch, tool_reply(("do", {"action": "ACTION1"}), ("plan", ""), reason="Try."),
                      text_reply("Done."))
    session = started(tmp_path, game_tools=tools)
    result = session.turn("Play.")
    specs = {tool["function"]["name"]: tool["function"] for tool in model.bodies[0]["tools"]}
    assert specs["do"]["parameters"]["properties"] == {"action": {"type": "string",
                                                                  "description": "one of the available actions"}}
    assert specs["plan"]["parameters"] == {"type": "object", "properties": {}, "required": []}
    sent = json.loads(json.dumps(model.bodies[1]["messages"]).replace("\\r\\n", "\\n"))  # Windows line ends
    assert sent[2]["tool_calls"] == [
        {"id": "call-do-0", "type": "function", "function": {"name": "do", "arguments": '{"action": "ACTION1"}'}},
        {"id": "call-plan-1", "type": "function", "function": {"name": "plan", "arguments": ""}}]
    assert sent[3] == {"role": "tool", "tool_call_id": "call-do-0", "content": "game:do ACTION1\nnote", "name": "do"}
    assert sent[4] == {"role": "tool", "tool_call_id": "call-plan-1", "content": "game:plan\nnote", "name": "plan"}
    assert result.text == "Done." and agentic._worked(result)
    assert [e["tool"] for e in result.events if e["type"] == "tool"] == ["do", "plan"]
    session.close()


def test_read_a_picture_attaches_it_after_all_tool_results(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("read", {"filePath": "frame.png"}), ("bash", {"command": "echo hi"})),
                      text_reply("Seen."))
    session = started(tmp_path)
    (session.workspace / "frame.png").write_bytes(PNG_A)
    original = session._read_file

    def read_then_move(arguments):  # the game redraws frame.png right after the read
        answer = original(arguments)
        (session.workspace / "frame.png").write_bytes(PNG_B)
        return answer

    monkeypatch.setattr(session, "_read_file", read_then_move)
    result = session.turn("Look.")
    sent = model.bodies[1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert sent[3]["content"] == "Image read successfully" and sent[3]["name"] == "read"
    assert "hi" in sent[4]["content"]
    assert sent[5]["content"][0] == {"type": "text", "text": MEDIA_NOTE}
    url = sent[5]["content"][1]["image_url"]["url"]
    import base64
    assert url == "data:image/png;base64," + base64.b64encode(PNG_A).decode()  # the picture as it was read
    assert "image" in [e["type"] for e in result.events]
    session.close()


def test_write_edit_and_bash(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(
        ("write", {"filePath": "notes/a.txt", "content": "one two two"}),
        ("edit", {"filePath": "notes/a.txt", "oldString": "one", "newString": "ONE"}),
        ("edit", {"filePath": "notes/a.txt", "oldString": "two", "newString": "2"}),
        ("edit", {"filePath": "notes/a.txt", "oldString": "two", "newString": "2", "replaceAll": True}),
        ("edit", {"filePath": "notes/a.txt", "oldString": "zzz", "newString": "y"}),
        ("write", {"filePath": "../outside.txt", "content": "x"}),
        ("bash", {"command": "echo shell-ok"}),
        ("read", {"filePath": "notes/a.txt"})), text_reply("ok"))
    session = started(tmp_path)
    result = session.turn("Work.")
    outputs = [m["content"] for m in model.bodies[1]["messages"] if m["role"] == "tool"]
    assert outputs[0] == "Wrote file successfully." and outputs[1] == "Edit applied successfully."
    assert outputs[2].startswith("Error:") and "2 times" in outputs[2]
    assert outputs[3] == "Edit applied successfully."
    assert outputs[4].startswith("Error:") and "not found" in outputs[4]
    assert outputs[5].startswith("Error:") and "inside the workspace" in outputs[5]
    assert outputs[6].startswith("[exit code 0]") and "shell-ok" in outputs[6]
    assert outputs[7] == "ONE 2 2"
    assert (session.workspace / "notes/a.txt").read_text(encoding="utf-8") == "ONE 2 2"
    assert not (tmp_path / "outside.txt").exists()
    kinds = [e["type"] for e in result.events]
    assert kinds.count("file_change") == 3 and kinds.count("command") == 1
    session.close()


def test_without_shell_there_is_no_bash(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("bash", {"command": "echo hi"})), text_reply("ok"))
    session = started(tmp_path, shell=False)
    session.turn("Work.")
    assert "bash" not in [tool["function"]["name"] for tool in model.bodies[0]["tools"]]
    assert model.bodies[1]["messages"][3]["content"].startswith("Error: unknown tool")
    session.close()


# ---------------------------------------------------------------- history views
def history(session) -> None:
    session.messages = [session.messages[0], {"role": "user", "content": [
        {"type": "text", "text": "first"}, lean_loop.image_part(session.workspace / "p1.png")]}]
    for n in (1, 2, 3):
        session.messages.append({"role": "assistant", "content": f"a{n}", "reasoning": f"r{n}",
                                 "reasoning_details": [{"type": "reasoning.text", "text": f"r{n}", "index": 0}]})
        if n < 3:
            session.messages.append({"role": "user", "content": [
                {"type": "text", "text": MEDIA_NOTE}, lean_loop.image_part(session.workspace / f"p{n + 1}.png")]})


@pytest.mark.parametrize("keep, kept", [(-1, ["r1", "r2", "r3"]), (0, []), (2, ["r2", "r3"])])
def test_keep_thinking(tmp_path, keep, kept):
    session = started(tmp_path, keep_thinking=keep)
    for n in (1, 2, 3):
        (session.workspace / f"p{n}.png").write_bytes(PNG_A)
    history(session)
    view = session._view(session.messages)
    assistants = [m for m in view if m["role"] == "assistant"]
    assert [m["reasoning"] for m in assistants if "reasoning" in m] == kept
    assert [m["reasoning_details"][0]["text"] for m in assistants if "reasoning_details" in m] == kept
    assert all(m["content"] for m in assistants) and "reasoning" in session.messages[2]  # history keeps it all
    session.close()


@pytest.mark.parametrize("keep, shown", [(-1, 3), (1, 1), (2, 2)])
def test_keep_images(tmp_path, keep, shown):
    session = started(tmp_path, keep_images=keep)
    for n in (1, 2, 3):
        (session.workspace / f"p{n}.png").write_bytes(PNG_A)
    history(session)
    parts = [part for m in session._view(session.messages) if isinstance(m["content"], list) for part in m["content"]]
    pictures = [part["type"] == "image_url" for part in parts if part["type"] == "image_url" or part.get("text") == OMITTED_PICTURE]
    assert pictures == [False] * (3 - shown) + [True] * shown  # the newest are kept
    session.close()


def test_vast_body_and_returned_thinking(tmp_path, monkeypatch):
    monkeypatch.setenv("VAST_LLM_BASE_URL", "http://host.docker.internal:18100/v1/")
    vllm = sse([chunk({"reasoning_content": "Hmm."}), chunk({"content": "Hi."}, "stop"), {"choices": [], "usage": usage()}])
    model = FakeModel(monkeypatch, vllm, text_reply("Again."))
    session = started(tmp_path, model="vast/q3.8-27b-fp8", effort="high", provider="")
    assert session.recorder.upstream == "http://host.docker.internal:18100"
    assert session.api_url.endswith("/v1/chat/completions")
    session.turn("Play.")
    session.turn("More.")
    body = model.bodies[0]
    assert not {"reasoning", "usage", "provider"} & set(body)
    assert body["chat_template_kwargs"] == {"reasoning_effort": "high"}
    assert body["stream_options"] == {"include_usage": True} and body["model"] == "q3.8-27b-fp8"
    assert model.bodies[1]["messages"][2] == {"role": "assistant", "content": "Hi.", "reasoning_content": "Hmm."}
    session.close()


def test_nanogpt_is_refused(tmp_path):
    from agents.base import AgentError
    with pytest.raises(AgentError):
        started(tmp_path, model="nanogpt/qwen/qwen3.8-27b", provider="")


def test_env_switches_and_a_caller_set_temperature_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("LEAN_LOOP_KEEP_THINKING", "0")
    monkeypatch.setenv("LEAN_LOOP_TEMPERATURE", "0.3")
    monkeypatch.setenv("LEAN_LOOP_SHELL", "0")
    session = create_session("lean-loop")
    session.temperature = 0.7  # as agentic.play does
    session.start(tmp_path / "ws", "S", "openrouter/qwen/qwen3.8-27b", "low", "player", tmp_path / "analysis")
    assert (session.keep_thinking, session.temperature, session.shell) == (0, 0.7, False)
    manifest = json.loads((session.analysis_dir / "session.json").read_text(encoding="utf-8"))
    assert manifest["switches"]["keep_thinking"] == 0 and manifest["sampling"]["temperature"] == 0.7
    other = started(tmp_path / "b")
    assert other.temperature == 0.3
    session.close()
    other.close()


# ---------------------------------------------------------------- hooks
def test_after_tool_appends_its_text(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("write", {"filePath": "x.txt", "content": "1"}),
                                              ("bash", {"command": "echo hi"})), text_reply("ok"))
    session = started(tmp_path)
    seen = []
    session.after_tool = lambda name, arguments, output: seen.append((name, arguments)) or ("EXTRA" if name == "write" else None)
    result = session.turn("Work.")
    outputs = [m["content"] for m in model.bodies[1]["messages"] if m["role"] == "tool"]
    assert outputs[0] == "Wrote file successfully.\n\nEXTRA" and "EXTRA" not in outputs[1]
    assert seen == [("write", {"filePath": "x.txt", "content": "1"}), ("bash", {"command": "echo hi"})]
    assert [e["output"] for e in result.events if e["type"] == "file_change"] == ["Wrote file successfully.\n\nEXTRA"]
    session.close()


def test_a_failing_hook_still_answers_every_tool_call(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("bash", {"command": "echo a"}), ("bash", {"command": "echo b"})),
                      text_reply("next"))
    session = started(tmp_path)

    def broken(name, arguments, output):
        raise RuntimeError("hook bug")

    session.after_tool = broken
    result = session.turn("Work.")
    assert "hook bug" in result.error
    no_split(session.messages)
    assert [m["role"] for m in session.messages[-3:]] == ["assistant", "tool", "tool"]
    session.after_tool = None
    assert session.turn("Go on.").text == "next"
    no_split(model.bodies[-1]["messages"])
    assert model.bodies[-1]["messages"][-1] == {"role": "user", "content": "Go on."}
    session.close()


def test_context_summary_twice_in_one_session(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch,
                      tool_reply(("bash", {"command": "echo a"}), ("bash", {"command": "echo b"}), prompt=2000),
                      text_reply("SUMMARY ONE", reason="(dropped)", prompt=2100),
                      tool_reply(("write", {"filePath": "x.txt", "content": "1"}), prompt=50),
                      text_reply("first turn done", prompt=1500),
                      text_reply("SUMMARY TWO", prompt=1600),
                      text_reply("second turn done", prompt=60))
    session = started(tmp_path, context_limit=1000)
    session.summary_prompt = "SUMMARIZE NOW"
    first = session.turn("Turn one.")
    second = session.turn("Turn two.")
    summary_bodies = [body for body in model.bodies if body["tool_choice"] == "none"]
    assert len(summary_bodies) == 2 and [e["type"] for e in first.events + second.events].count("summary") == 2
    for body in summary_bodies:
        assert body["messages"][-1] == {"role": "user", "content": "SUMMARIZE NOW"}
        assert [tool["function"]["name"] for tool in body["tools"]] == ["read", "write", "edit", "bash"]
        no_split(body["messages"])
    assert [m["role"] for m in summary_bodies[0]["messages"]] == ["system", "user", "assistant", "tool", "tool", "user"]
    # after the first summary the turn goes on from the summary alone
    assert model.bodies[2]["messages"] == [{"role": "system", "content": "SYSTEM PROMPT"}, {
        "role": "user", "content": "Summary of the session so far:\nSUMMARY ONE\n\nContinue."}]
    # the second comes at the start of turn two, before its message, which stays verbatim
    assert model.bodies[5]["messages"][1:] == [
        {"role": "user", "content": "Summary of the session so far:\nSUMMARY TWO\n\nContinue."},
        {"role": "user", "content": "Turn two."}]
    assert (first.text, second.text) == ("first turn done", "second turn done")
    assert first.usage["input"] == 2000 + 2100 + 50 + 1500  # the summary call is counted too
    assert session.summaries == 2
    session.close()


# ---------------------------------------------------------------- thinking cut, timeout, steps, retries
def long_thinking() -> list[bytes]:
    pieces = [chunk({"reasoning": "x" * 20}) for _ in range(20)]
    return sse(pieces + [chunk({"content": "answer"}, "stop", usage())])


def test_thinking_cut_when_the_limit_is_set(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, long_thinking(), long_thinking())
    session = started(tmp_path, thinking_fail_limit=10)  # 10 tokens = 50 characters at 5 per token
    result = session.turn("Play.")
    assert result.error.startswith("thinking_over_limit") and not result.timed_out
    stream = model.streams[0]
    assert stream.closed and stream.read < len(stream.lines) // 2  # stopped reading early
    assert [m["role"] for m in session.messages] == ["system", "user"]  # the cut reply is not kept
    assert agentic._turn(session, "Again.", None).error.startswith("thinking_over_limit")  # not retried as transient
    session.close()


def test_no_thinking_cut_when_off(tmp_path, monkeypatch):
    FakeModel(monkeypatch, long_thinking())
    session = started(tmp_path)
    result = session.turn("Play.")
    assert (result.error, result.text) == ("", "answer") and len(session.messages[-1]["reasoning"]) == 400
    session.close()


def test_timeout_returns_a_timed_out_turn(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch)
    session = started(tmp_path)
    result = agentic._turn(session, "Play.", 0)
    assert result.timed_out and result.error.startswith("turn timed out") and not model.bodies
    assert not agentic._worked(result)
    session.close()


def test_step_cap_ends_the_turn_quietly(tmp_path, monkeypatch):
    monkeypatch.setattr(lean_loop, "MAX_STEPS_PER_TURN", 2)
    model = FakeModel(monkeypatch, *[tool_reply(("bash", {"command": "echo hi"})) for _ in range(3)])
    session = started(tmp_path)
    result = agentic._turn(session, "Play.", None)
    assert len(model.bodies) == 2 and not result.error and not result.timed_out and agentic._worked(result)
    no_split(session.messages)
    session.close()


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://x", code, "error", {}, io.BytesIO(b'{"error": "busy"}'))


def test_transient_failures_are_retried_before_the_first_chunk(tmp_path, monkeypatch):
    class Dropped(Stream):  # only comment lines, then the connection breaks
        def __iter__(self):
            yield from self.lines
            raise ConnectionResetError("reset")

    model = FakeModel(monkeypatch, http_error(503), urllib.error.URLError("refused"),
                      Dropped([b": OPENROUTER PROCESSING\n", b"\n"]), [b": OPENROUTER PROCESSING\n"],
                      text_reply("finally"))
    session = started(tmp_path, retry_wait=0)
    result = session.turn("Play.")
    assert result.text == "finally" and not result.error and len(model.bodies) == 5
    raw = [json.loads(line) for line in session.log.raw_path(1).read_text(encoding="utf-8").splitlines()]
    assert len(raw[0]["retries"]) == 4 and "empty reply" in raw[0]["retries"]
    session.close()


def test_a_request_error_or_a_broken_reply_is_not_retried(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, http_error(400))
    session = started(tmp_path, retry_wait=0)
    result = session.turn("Play.")
    assert "HTTP 400" in result.error and '{"error": "busy"}' in result.error and len(model.bodies) == 1

    class BrokenAfterData(Stream):
        def __iter__(self):
            yield b'data: ' + json.dumps(chunk({"content": "par"})).encode() + b"\n"
            raise ConnectionResetError("reset")

    calls = []

    def open_stream(self, payload):
        calls.append(payload)
        return BrokenAfterData([])

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    result = session.turn("Again.")
    assert "broke off" in result.error and len(calls) == 1
    session.close()


def test_the_real_stream_goes_through_the_recorder(tmp_path, monkeypatch):
    """No fake transport: a local vLLM-like server behind the session's call recorder."""
    slow_thinking = sse([chunk({"reasoning": "x" * 20}) for _ in range(300)])
    replies, seen = [text_reply("over the wire", reason="hm"), slow_thinking], []

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            lines = replies.pop(0)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                for line in lines:
                    self.wfile.write(line)
                    self.wfile.flush()
                    if lines is slow_thinking:
                        time.sleep(0.005)
            except OSError:  # the recorder closed the upstream after the cut
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("VAST_LLM_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}/v1")
    try:
        session = started(tmp_path, model="vast/q-test", effort="high", provider="")
        result = session.turn("Play.")
        assert (result.text, result.error) == ("over the wire", "")
        assert seen[0][0] == "/v1/chat/completions" and seen[0][1]["model"] == "q-test"
        saved = json.loads((session.analysis_dir / "calls/0001.json").read_text(encoding="utf-8"))
        assert saved["status"] == 200 and saved["request"] == seen[0][1] and saved["response"]["content"] == "over the wire"
        session.thinking_fail_limit = 10
        result = session.turn("Again.")
        assert result.error.startswith("thinking_over_limit")
        saved_cut = session.analysis_dir / "calls/0002.json"
        for _ in range(200):  # the recorder saves the call once it notices the closed connection
            if saved_cut.is_file():
                break
            time.sleep(0.05)
        session.close()
        cut = json.loads(saved_cut.read_text(encoding="utf-8"))
        assert cut["error"] and len(cut["response"]["reasoning"]) < 20 * 300
    finally:
        server.shutdown()


def test_an_error_chunk_raises(tmp_path, monkeypatch):
    FakeModel(monkeypatch, sse([{"error": {"code": 502, "message": "upstream died"}}]))
    session = started(tmp_path, retry_wait=0)
    result = session.turn("Play.")
    assert "provider error" in result.error and "upstream died" in result.error
    session.close()

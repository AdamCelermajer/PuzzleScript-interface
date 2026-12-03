"""lean-loop with a fake streaming model (no real API call): the request body, stream parsing, tools,
history views, the after_tool hook, context summaries, the thinking cut, timeouts and retries."""
from __future__ import annotations

import io
import json
import os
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


@pytest.fixture
def summary_without_tools(monkeypatch):
    """The summary as one call with tool_choice none (summary_tools off): these tests find it by that."""
    monkeypatch.setattr(LeanLoopSession, "summary_tools", False)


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
    assert manifest["capabilities"] == ["after_tool", "context_summary", "restore_context"] and manifest["harness"] == "lean-loop"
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


@pytest.mark.usefixtures("summary_without_tools")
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


def test_a_summary_may_use_tools_first_and_do_is_refused(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch,
                      tool_reply(("bash", {"command": "echo a"}), prompt=50),
                      tool_reply(("write", {"filePath": "rules.py", "content": "NEW RULES"}), ("do", {"action": "ACTION1"})),
                      text_reply("LEVEL SUMMARY", prompt=60),
                      text_reply("on the next level", prompt=40))
    played = []
    session = started(tmp_path, game_tools=[{"name": "do", "description": "Act.", "argument": "action",
                                             "command": ["python", "-c", "print('played')"]}])
    monkeypatch.setattr(session, "_game_tool", lambda tool, arguments, deadline: played.append(arguments) or "played")

    def hook(name, arguments, output):
        if name == "bash":
            session.request_summary("SUMMARIZE THE LEVEL", lambda: "Current: board 2")
        return None

    session.after_tool = hook
    result = session.turn("Play.")
    assert [body["tool_choice"] for body in model.bodies] == ["auto", "auto", "auto", "auto"]
    assert (Path(session.workspace) / "rules.py").read_text(encoding="utf-8") == "NEW RULES"
    assert played == []  # do is refused during the summary: the board stays as then() saw it
    assert model.bodies[1]["messages"][-1] == {"role": "user", "content": "SUMMARIZE THE LEVEL"}
    assert [m["content"] for m in model.bodies[2]["messages"] if m["role"] == "tool"][-1] == lean_loop.SUMMARY_REFUSED
    assert model.bodies[3]["messages"] == [{"role": "system", "content": "SYSTEM PROMPT"}, {
        "role": "user", "content": "Summary of the session so far:\nLEVEL SUMMARY\n\nCurrent: board 2\n\nContinue."}]
    assert result.text == "on the next level" and session.summaries == 1
    session.close()


@pytest.mark.usefixtures("summary_without_tools")
def test_a_requested_summary_comes_before_the_next_call_whatever_the_size(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch,
                      tool_reply(("bash", {"command": "echo a"}), ("bash", {"command": "echo b"}), prompt=50),
                      text_reply("LEVEL SUMMARY", prompt=60),
                      text_reply("on the next level", prompt=40))
    session = started(tmp_path)  # context_limit 160000: never reached here
    state = {"now": "board 1"}

    def hook(name, arguments, output):
        if "echo a" in arguments.get("command", ""):
            session.request_summary("SUMMARIZE THE LEVEL", lambda: "Current: " + state["now"])
            state["now"] = "board 2"  # then() is read when the summary is made, not when it is asked
        return None

    session.after_tool = hook
    result = session.turn("Play.")
    summary_body = model.bodies[1]
    assert summary_body["tool_choice"] == "none"
    assert [m["role"] for m in summary_body["messages"]] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert summary_body["messages"][-1] == {"role": "user", "content": "SUMMARIZE THE LEVEL"}
    assert model.bodies[2]["messages"] == [{"role": "system", "content": "SYSTEM PROMPT"}, {
        "role": "user", "content": "Summary of the session so far:\nLEVEL SUMMARY\n\nCurrent: board 2\n\nContinue."}]
    summary = [e for e in result.events if e["type"] == "summary"]
    assert len(summary) == 1 and summary[0]["reason"] == "requested" and result.text == "on the next level"
    # asked once: the next turn goes on without another summary
    model.script.append(text_reply("plain"))
    session.after_tool = None
    assert session.turn("Go on.").text == "plain" and model.bodies[-1]["tool_choice"] == "auto"
    assert session.summaries == 1
    session.close()


def test_an_agent_without_context_summary_refuses_a_request():
    from agents.bare import BareSession
    from agents.base import AgentError
    with pytest.raises(AgentError):
        BareSession().request_summary("x")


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


def test_an_error_chunk_is_retried_when_transient_and_nothing_came_before(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, sse([{"error": {"code": 502, "message": "upstream died"}}]),
                      sse([{"error": {"code": "429", "message": "slow down"}}]), text_reply("recovered"))
    session = started(tmp_path, retry_wait=0)
    result = session.turn("Play.")
    assert (result.text, result.error, len(model.bodies)) == ("recovered", "", 3)
    raw = [json.loads(line) for line in session.log.raw_path(1).read_text(encoding="utf-8").splitlines()]
    assert len(raw[0]["retries"]) == 2 and "upstream died" in raw[0]["retries"][0]
    session.close()


def test_an_error_chunk_raises_when_not_transient_or_after_content(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, sse([{"error": {"code": 400, "message": "bad request"}}]),
                      sse([chunk({"content": "par"}), {"error": {"code": 502, "message": "upstream died"}}]))
    session = started(tmp_path, retry_wait=0)
    result = session.turn("Play.")
    assert "provider error" in result.error and "bad request" in result.error and len(model.bodies) == 1
    result = session.turn("Again.")
    assert "upstream died" in result.error and len(model.bodies) == 2
    assert result.usage["cut_replies"] == 1  # the part received was billed
    session.close()


# ---------------------------------------------------------------- stream ends, length, caps, deadlines
def test_a_stream_that_stops_without_done_or_finish_reason_is_retried(tmp_path, monkeypatch):
    cut = [b"data: " + json.dumps(chunk({"content": "half an ans"})).encode() + b"\n", b"\n"]  # no finish, no [DONE]
    model = FakeModel(monkeypatch, cut, text_reply("whole answer"))
    session = started(tmp_path, retry_wait=0)
    result = session.turn("Play.")
    assert (result.text, result.error, len(model.bodies)) == ("whole answer", "", 2)
    assert result.usage["cut_replies"] == 1 and result.usage["cut_reply_chars"] == len("half an ans")
    raw = [json.loads(line) for line in session.log.raw_path(1).read_text(encoding="utf-8").splitlines()]
    assert "broke off" in raw[0]["retries"][0]
    session.close()


def test_a_finish_reason_without_done_is_a_complete_reply(tmp_path, monkeypatch):
    lines = [b"data: " + json.dumps(chunk({"content": "fine"}, "stop", usage())).encode() + b"\n"]
    model = FakeModel(monkeypatch, lines)
    session = started(tmp_path, retry_wait=0)
    assert session.turn("Play.").text == "fine" and len(model.bodies) == 1
    session.close()


def test_a_reply_cut_at_max_tokens_is_kept_and_reported(tmp_path, monkeypatch):
    cut = sse(thinking("long thought") + [chunk({"content": "partial"}), chunk({"content": ""}, "length", usage())])
    model = FakeModel(monkeypatch, cut)
    session = started(tmp_path)
    result = session.turn("Play.")
    assert (result.text, result.error) == ("partial", "") and len(model.bodies) == 1  # the turn ends as before
    errors = [e for e in result.events if e["type"] == "error"]
    assert len(errors) == 1 and errors[0]["finish_reason"] == "length" and "max_tokens" in errors[0]["text"]
    assert session.messages[-1]["content"] == "partial" and "finish_reason" not in session.messages[-1]
    session.close()


def test_tool_outputs_and_after_tool_texts_are_capped(tmp_path, monkeypatch):
    script = tmp_path / "loud.py"
    script.write_text("print('a' * 30000 + 'MIDDLE' + 'z' * 170000)\n", encoding="utf-8")
    tools = [{"name": "loud", "description": "Prints a lot.", "command": [sys.executable, str(script)]}]
    model = FakeModel(monkeypatch, tool_reply(("loud", "")), text_reply("ok"))
    session = started(tmp_path, game_tools=tools)
    session.after_tool = lambda name, arguments, output: "CHECK " + "c" * 80_000 + " END"
    session.turn("Play.")
    output = model.bodies[1]["messages"][3]["content"]
    tool_part, extra = output.split("\n\nCHECK ", 1)
    assert len(tool_part) < lean_loop.TOOL_OUTPUT_CHARS + 100 and "characters omitted" in tool_part
    assert "MIDDLE" not in tool_part and tool_part.rstrip().endswith("z")  # head and tail kept
    assert len(extra) < lean_loop.TOOL_OUTPUT_CHARS + 100 and extra.endswith(" END")
    session.close()


def test_the_socket_timeout_follows_the_turn_deadline(tmp_path, monkeypatch):
    seen = []

    def open_stream(session, payload):
        seen.append(session._stream_timeout)
        return Stream(text_reply("ok"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    session = started(tmp_path)
    session.turn("Play.", timeout=5)
    session.turn("Play.")
    assert seen[0] <= 5 and seen[1] == session.request_timeout
    session.close()


def test_a_socket_timeout_at_the_deadline_is_a_timed_out_turn(tmp_path, monkeypatch):
    class Silent(Stream):
        def __iter__(self):
            yield b"data: " + json.dumps(chunk({"content": "st"})).encode() + b"\n"
            time.sleep(1.2)
            raise TimeoutError("timed out")

    FakeModel(monkeypatch, Silent([]))
    session = started(tmp_path, retry_wait=0)
    result = session.turn("Play.", timeout=1)
    assert result.timed_out and result.usage["cut_replies"] == 1
    session.close()


# ---------------------------------------------------------------- credentials, restore, failed summaries
def test_bash_and_game_tools_run_without_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "must-not-leak")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "must-not-leak-either")
    script = tmp_path / "env.py"
    script.write_text("import os\nprint(os.environ.get('OPENROUTER_API_KEY', 'none'), "
                      "os.environ.get('CLAUDE_CODE_OAUTH_TOKEN', 'none'), os.environ.get('AVO_OPENROUTER_KEY_FILE', 'none'))\n",
                      encoding="utf-8")
    tools = [{"name": "env", "description": "Shows the environment.", "command": [sys.executable, str(script)]}]
    shell = f'"{sys.executable}" "{script}"' if os.name != "nt" else f'& "{sys.executable}" "{script}"'
    model = FakeModel(monkeypatch, tool_reply(("env", ""), ("bash", {"command": shell})), text_reply("ok"))
    session = started(tmp_path, game_tools=tools)
    session.turn("Play.")
    outputs = [m["content"] for m in model.bodies[1]["messages"] if m["role"] == "tool"]
    assert outputs[0] == "none none none" and "none none none" in outputs[1]
    assert "must-not-leak" not in json.dumps(model.bodies[1])
    session.close()


def recorded_conversation() -> list[dict]:
    """A recorded vLLM request: thinking as reasoning_content, pictures saved by the recorder or inline."""
    import base64
    return [{"role": "system", "content": "old system"}, {"role": "user", "content": "Play."},
            {"role": "assistant", "content": "", "reasoning_content": "OLD THOUGHT", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"filePath": "frame.png"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "read", "content": "Image read successfully"},
            {"role": "user", "content": [{"type": "text", "text": MEDIA_NOTE},
                                         {"type": "image_url", "image_url": {"url": "[image saved as 0001-image-1.png]"}},
                                         {"type": "image_url", "image_url": {
                                             "url": "data:image/png;base64," + base64.b64encode(PNG_B).decode()}}]},
            {"role": "assistant", "content": "Moved.", "reasoning_content": "SECOND THOUGHT"}]


@pytest.mark.parametrize("keep", [-1, 0])
def test_restore_conversation_goes_on_from_a_recorded_request(tmp_path, monkeypatch, keep):
    import base64
    calls = tmp_path / "parent_calls"
    calls.mkdir()
    (calls / "0001-image-1.png").write_bytes(PNG_A)
    model = FakeModel(monkeypatch, text_reply("going on"))
    session = started(tmp_path, keep_thinking=keep)
    assert session.restore_conversation(recorded_conversation(), calls) == 5
    assert 2000 < session._last_prompt_tokens < 3000  # estimated (2 pictures at 1000), far below the limit
    result = session.turn("Continue.")
    sent = model.bodies[0]["messages"]
    assert sent[0]["content"] == "SYSTEM PROMPT" and sent[-1] == {"role": "user", "content": "Continue."}
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "user", "assistant", "user"]
    assert not any("reasoning_content" in m for m in sent)  # an OpenRouter session sends thinking as reasoning
    assert [m.get("reasoning") for m in sent if m["role"] == "assistant"] == (
        ["OLD THOUGHT", "SECOND THOUGHT"] if keep < 0 else [None, None])
    urls = [part["image_url"]["url"] for part in sent[4]["content"] if part["type"] == "image_url"]
    assert urls == ["data:image/png;base64," + base64.b64encode(data).decode() for data in (PNG_A, PNG_B)]
    assert result.text == "going on" and not [e for e in result.events if e["type"] == "summary"]
    session.close()


@pytest.mark.usefixtures("summary_without_tools")
def test_an_over_limit_restored_history_is_summarized_before_the_first_call(tmp_path, monkeypatch):
    calls = tmp_path / "parent_calls"
    calls.mkdir()
    (calls / "0001-image-1.png").write_bytes(PNG_A)
    model = FakeModel(monkeypatch, text_reply("RESTORED SUMMARY"), text_reply("going on"))
    session = started(tmp_path, context_limit=500)
    session.restore_conversation(recorded_conversation() + [{"role": "user", "content": "x" * 4000}], calls)
    assert session._last_prompt_tokens > 500
    result = session.turn("Continue.")
    assert model.bodies[0]["tool_choice"] == "none" and len(model.bodies[0]["messages"]) == 8
    assert model.bodies[1]["messages"][1]["content"].startswith("Summary of the session so far:\nRESTORED SUMMARY")
    assert [e["reason"] for e in result.events if e["type"] == "summary"] == ["context_limit"]
    session.close()


@pytest.mark.usefixtures("summary_without_tools")
def test_a_failed_summary_never_ends_the_turn_and_is_dropped_after_two(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("bash", {"command": "echo a"})),
                      text_reply(""),                                  # summary 1: no text
                      tool_reply(("bash", {"command": "echo b"})),
                      text_reply(""),                                  # summary 2: no text, the request is dropped
                      text_reply("done"))
    session = started(tmp_path)
    asked = []

    def hook(name, arguments, output):
        if not asked:
            asked.append(1)
            session.request_summary("SUMMARIZE")
        return None

    session.after_tool = hook
    result = session.turn("Play.")
    assert (result.text, result.error) == ("done", "") and len(model.bodies) == 5
    errors = [e["text"] for e in result.events if e["type"] == "error"]
    assert len(errors) == 2 and "tried again" in errors[0] and "going on without it" in errors[1]
    assert session.summaries == 0 and session._summary_request is None
    assert [b["tool_choice"] for b in model.bodies] == ["auto", "none", "auto", "none", "auto"]
    session.close()


def test_a_raising_then_costs_no_call_and_keeps_the_turn_message(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, text_reply("one"), text_reply("two"))
    session = started(tmp_path)
    session.turn("Turn one.")

    def broken():
        raise RuntimeError("then bug")

    session.request_summary("SUMMARIZE", broken)
    result = session.turn("Turn two.")
    assert result.text == "two" and len(model.bodies) == 2  # no summary call was paid for
    assert model.bodies[1]["messages"][-1] == {"role": "user", "content": "Turn two."}
    assert "then bug" in [e for e in result.events if e["type"] == "error"][0]["text"]
    session.close()


def context_error() -> urllib.error.HTTPError:
    body = b'{"error": {"message": "This model\'s maximum context length is 262144 tokens. However, you requested 270000"}}'
    return urllib.error.HTTPError("http://x", 400, "error", {}, io.BytesIO(body))


def test_an_over_context_request_is_summarized_on_the_newer_half(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("bash", {"command": "echo a"})), text_reply("first done"),
                      context_error(),                  # the step: over the context
                      context_error(),                  # the summary of the whole history: over too
                      text_reply("HALF SUMMARY"),       # the summary of the newer half
                      text_reply("second done"))
    session = started(tmp_path)
    session.turn("Turn one.")
    result = session.turn("Turn two.")
    assert (result.text, result.error) == ("second done", "")
    whole, half = model.bodies[3]["messages"], model.bodies[4]["messages"]
    assert len(half) < len(whole) and whole[-1] == half[-1] and half[-1]["role"] == "user"
    assert half[1]["content"].startswith("[The earlier part of this session is omitted")
    no_split(half)
    assert model.bodies[5]["messages"][1]["content"].startswith("Summary of the session so far:\nHALF SUMMARY")
    assert [e["reason"] for e in result.events if e["type"] == "summary"] == ["context_error"]
    session.close()


def test_an_over_context_request_without_a_context_limit_fails(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, context_error())
    session = started(tmp_path, context_limit=0)
    result = session.turn("Play.")
    assert "maximum context length" in result.error and len(model.bodies) == 1
    session.close()


@pytest.mark.usefixtures("summary_without_tools")
def test_a_summary_that_never_fits_ends_after_a_few_halvings(tmp_path, monkeypatch):
    replies = [tool_reply(*[("bash", {"command": f"echo {n}"}) for n in range(3)]), text_reply("first done")]
    model = FakeModel(monkeypatch, *replies, *[lambda body: context_error() for _ in range(20)])
    session = started(tmp_path, retry_wait=0)
    session.turn("Turn one.")
    result = session.turn("Turn two.")
    summaries = [b for b in model.bodies if b["tool_choice"] == "none"]
    # Two summary attempts of 3 halvings each, then the turn ends: bounded, no endless loop.
    assert "over the model's context" in result.error and len(summaries) == 6 and len(model.bodies) == 9
    assert sum("context summary failed" in e.get("text", "") for e in result.events if e["type"] == "error") == 2
    session.close()


@pytest.mark.usefixtures("summary_without_tools")
def test_a_dropped_context_limit_summary_waits_for_the_prompt_to_grow(tmp_path, monkeypatch):
    steps = [tool_reply(("bash", {"command": "echo a"}), prompt=2000) for _ in range(6)]
    script = []
    for step in steps:
        script += [step, text_reply("", prompt=2000)]  # each step answers, each summary comes back empty
    model = FakeModel(monkeypatch, *script)
    monkeypatch.setattr(lean_loop, "MAX_STEPS_PER_TURN", 6)
    session = started(tmp_path, context_limit=1000)
    result = session.turn("Play.")
    kinds = [b["tool_choice"] for b in model.bodies]
    assert kinds.count("none") == 2  # two failures, then dropped: no paid summary at every later step
    assert not result.error and session._summary_after == 2000 + 100
    session.close()


@pytest.mark.usefixtures("summary_without_tools")
def test_a_summary_over_the_thinking_limit_ends_the_turn(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("bash", {"command": "echo a"})), long_thinking(), text_reply("never"))
    session = started(tmp_path, thinking_fail_limit=10)
    session.after_tool = lambda name, arguments, output: session.request_summary("SUMMARIZE")
    result = session.turn("Play.")
    assert result.error.startswith("thinking_over_limit") and len(model.bodies) == 2
    assert model.bodies[1]["tool_choice"] == "none"
    session.close()


@pytest.mark.usefixtures("summary_without_tools")
def test_over_the_context_the_summary_is_retried_not_the_step(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, tool_reply(("bash", {"command": "echo a"})), text_reply("first done"),
                      context_error(),            # the step: over the context
                      text_reply(""),             # summary 1: no text
                      text_reply("SUMMARY"),      # summary 2, at once: the step is not re-sent before it
                      text_reply("second done"))
    session = started(tmp_path)
    session.turn("Turn one.")
    result = session.turn("Turn two.")
    assert (result.text, result.error) == ("second done", "")
    assert [b["tool_choice"] for b in model.bodies[2:]] == ["auto", "none", "none", "auto"]
    assert model.bodies[5]["messages"][1]["content"].startswith("Summary of the session so far:\nSUMMARY")
    session.close()


def test_a_summary_asked_before_any_history_costs_no_call(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, text_reply("playing"))
    session = started(tmp_path)
    session.request_summary("SUMMARIZE", lambda: "Board: level 2")
    result = session.turn("Play.")
    assert result.text == "playing" and len(model.bodies) == 1 and model.bodies[0]["tool_choice"] == "auto"
    assert model.bodies[0]["messages"][1:] == [{"role": "user", "content": "Board: level 2"},
                                               {"role": "user", "content": "Play."}]
    assert session._summary_request is None and session.summaries == 0
    session.close()


def test_stop_check_ends_the_turn_after_the_step(tmp_path, monkeypatch):
    model = FakeModel(monkeypatch, *[tool_reply(("bash", {"command": "echo hi"})) for _ in range(3)])
    session = started(tmp_path)
    session.stop_check = lambda: len(model.bodies) >= 1
    result = session.turn("Play.")
    assert len(model.bodies) == 1 and not result.error and not result.timed_out
    no_split(session.messages)
    session.close()


def test_a_timed_out_game_tool_takes_its_children_with_it(tmp_path, monkeypatch):
    late = tmp_path / "late.txt"
    script = tmp_path / "spawner.py"
    child = f"import time; time.sleep(3); open({str(late)!r}, 'w').write('alive')"
    script.write_text(f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\n"
                      "time.sleep(30)\n", encoding="utf-8")
    tools = [{"name": "spawn", "description": "Starts a child.", "command": [sys.executable, str(script)]}]
    monkeypatch.setattr(lean_loop, "GAME_TOOL_SECONDS", 1)
    model = FakeModel(monkeypatch, tool_reply(("spawn", "")), text_reply("ok"))
    session = started(tmp_path, game_tools=tools)
    session.turn("Play.")
    assert "timed out" in model.bodies[1]["messages"][3]["content"]
    time.sleep(4)
    assert not late.exists()  # the grandchild was killed with the tool
    session.close()

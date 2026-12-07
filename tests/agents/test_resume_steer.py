"""Steer and resume (agents/control.py, harnesses/agentic/continuation.py ``resume_context``): a steer message is
shown once, under the next tool result or with the next instruction; a resumed run goes on with the same board,
move count, files and conversation, the last answer's tool results included."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from agents import control
from harnesses.agentic.continuation import RESUMED, TOOL_STOPPED, resume_context
from harnesses.planner import run
from harnesses.planner.tests.recorded import ROWS, RecordedEnv
from harnesses.planner.tests.test_planner import RULES, SETTINGS, fake_model, private_root  # noqa: F401
from tests.agents.test_lean_loop import text_reply, tool_reply

PNG = b"\x89PNG\r\n\x1a\nfake"


def test_a_steer_message_is_taken_once_and_logged(tmp_path):
    assert control.take_steers(tmp_path, "nowhere") == ""
    control.steer(tmp_path, "  try the left column  ")
    control.steer(tmp_path, "then stop guessing")
    assert control.take_steers(tmp_path, "turn 3") == ("[note from the operator] try the left column\n\n"
                                                       "[note from the operator] then stop guessing")
    assert control.take_steers(tmp_path, "turn 4") == ""
    log = [json.loads(line) for line in (tmp_path / control.STEER_LOG).read_text(encoding="utf-8").splitlines()]
    assert [(e["text"], e["where"]) for e in log] == [("try the left column", "turn 3"), ("then stop guessing", "turn 3")]


def write_call(folder: Path, number: int, messages: list, response: dict) -> None:
    (folder / "calls").mkdir(parents=True, exist_ok=True)
    (folder / "calls" / f"{number:04d}.json").write_text(json.dumps({
        "call": number, "method": "POST", "error": None, "request": {"messages": messages, "tools": [{"name": "do_tool"}]},
        "response": response}))


SYSTEM = {"role": "system", "content": "You are OpenCode.\nWorking directory: /tmp/agent-player-abc\nPlay."}


def test_the_conversation_is_rebuilt_up_to_the_last_answer_and_its_tool_results(tmp_path):
    (tmp_path / "calls").mkdir()
    (tmp_path / "calls" / "0001-1.png").write_bytes(PNG)
    first = [SYSTEM, {"role": "user", "content": "Start."}]
    write_call(tmp_path, 1, first, {"content": "", "reasoning": "look", "finish_reason": "tool_calls",
                                    "tool_calls": [{"id": "c1", "name": "read", "arguments": "{}"}]})
    second = first + [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                             "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "Image read successfully"},
        {"role": "user", "content": [{"type": "text", "text": "Attached media from tool result:"},
                                     {"type": "image_url", "image_url": {"url": "[image saved as 0001-1.png]"}}]}]
    write_call(tmp_path, 2, second, {"content": "", "reasoning": "move twice", "finish_reason": "tool_calls",
                                     "usage": {"prompt_tokens": 99},
                                     "tool_calls": [{"id": "c2", "name": "do_tool", "arguments": '{"action":"ACTION1"}'},
                                                    {"id": "c3", "name": "read", "arguments": "{}"},
                                                    {"id": "c4", "name": "do_tool", "arguments": "{}"}]})
    write_call(tmp_path, 3, second, {"error": "connection reset"})  # a failed call after it is left out
    (tmp_path / "calls" / "0004.json").write_text(json.dumps({  # and a call without tools (OpenCode's title)
        "call": 4, "method": "POST", "request": {"messages": [SYSTEM]}, "response": {"content": "t", "finish_reason": "stop"}}))
    (tmp_path / "raw").mkdir()
    picture = "data:image/png;base64," + base64.b64encode(PNG).decode()
    (tmp_path / "raw" / "turn-1.jsonl").write_text("\n".join(json.dumps({"type": "tool_use", "part": {
        "callID": call, "state": state}}) for call, state in (
        ("c2", {"status": "completed", "output": "Last action: ACTION1"}),
        ("c3", {"status": "completed", "output": "Image read successfully", "attachments": [{"url": picture}]}))))
    context = resume_context(tmp_path)
    messages = context["messages"]
    assert context["directory"] == "/tmp/agent-player-abc" and context["usage"] == {"prompt_tokens": 99}
    assert messages[:3] == second[:3] and messages[4]["content"][1]["image_url"]["url"] == picture  # inlined
    assert messages[5]["reasoning_content"] == "move twice" and len(messages[5]["tool_calls"]) == 3
    assert [m["content"] for m in messages[6:9]] == ["Last action: ACTION1", "Image read successfully", TOOL_STOPPED]
    assert messages[9]["content"][1]["image_url"]["url"] == picture


def test_a_run_stopped_before_its_first_answer_resumes_from_its_own_start(tmp_path):
    (tmp_path / RESUMED).write_text(json.dumps({"messages": [SYSTEM], "directory": None, "usage": None}))
    assert resume_context(tmp_path)["messages"] == [SYSTEM]


def test_a_stopped_planner_run_resumes_with_its_board_moves_files_and_conversation(tmp_path, monkeypatch):
    parent, child = tmp_path / "parent", tmp_path / "child"
    parent.mkdir()
    script = [tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do_tool", {"action": ROWS[0]["action"]})),
              tool_reply(("check_tool", ""))]
    bodies = fake_model(monkeypatch, [])

    from agents.lean_loop import LeanLoopSession
    from tests.agents.test_lean_loop import Stream

    def open_stream(session, payload):
        bodies.append(json.loads(payload))
        if len(bodies) == 2:
            control.write(parent, state="stop")  # agents.control stop during the second step
        return Stream(script.pop(0) if script else text_reply("done"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    first = run.play(RecordedEnv(), parent, max_steps=5, **SETTINGS)  # recorded below as 1: out of moves
    assert first["reason"] == "stopped" and first["action_count"] == 1, first
    (parent / "run_config.json").write_text(json.dumps({"framework": "planner", "driver": "agent", "max_steps": 1}))  # as main() does
    # The fake model is not recorded in calls/: put the parent's last complete call there, as the recorder does.
    last = bodies[-1]
    write_call(parent, 1, last["messages"], {"content": "", "finish_reason": "tool_calls", "tool_calls": [
        {"id": "x1", "name": "check_tool", "arguments": "{}"}]})

    later = fake_model(monkeypatch, [tool_reply(("check_tool", ""), ("do_tool", {"action": ROWS[1]["action"]})),
                                     text_reply("Out of actions.")])
    control.steer(child, "use planner_tool")  # waiting before the start: shown with the first instruction
    second = run.play(RecordedEnv(), child, max_steps=2, parent=parent, restore_context=True, **SETTINGS)
    assert second["error"] is None and second["action_count"] == 2, second
    assert second["actions"] == [ROWS[0]["action"], ROWS[1]["action"]]
    sent = later[0]["messages"]
    assert sent[1:len(last["messages"])] == last["messages"][1:]  # the parent's conversation, as it was
    assert sent[len(last["messages"])]["tool_calls"][0]["function"]["name"] == "check_tool"
    assert sent[len(last["messages"]) + 1]["content"] == TOOL_STOPPED  # lean-loop keeps no results by call id
    assert "The game is not finished" in str(sent[-1]["content"]) and "[note from the operator] use planner_tool" \
        in str(sent[-1]["content"])
    checked = next(m["content"] for m in later[1]["messages"] if m["role"] == "tool"
                   and m["tool_call_id"] == later[1]["messages"][-3]["tool_calls"][0]["id"])
    assert "predicts all 1 moves" in str(checked)  # check_tool tested the parent's move too
    assert (child / "workspace" / "rules.py").read_text(encoding="utf-8") == RULES
    assert json.loads((child / "transitions.jsonl").read_text(encoding="utf-8").splitlines()[0])["action"] == ROWS[0]["action"]


def test_a_steer_written_during_a_step_is_shown_under_the_next_tool_result(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    script = [tool_reply(("write", {"filePath": "rules.py", "content": RULES})),
              tool_reply(("do_tool", {"action": ROWS[0]["action"]})), text_reply("done")]
    bodies = fake_model(monkeypatch, [])

    from agents.lean_loop import LeanLoopSession
    from tests.agents.test_lean_loop import Stream

    def open_stream(session, payload):
        bodies.append(json.loads(payload))
        if len(bodies) == 1:
            control.steer(out, "look at the top row")
        return Stream(script.pop(0) if script else text_reply("done"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    run.play(RecordedEnv(), out, max_steps=1, **SETTINGS)
    shown = [m for m in bodies[1]["messages"] if "[note from the operator] look at the top row" in str(m.get("content"))]
    assert len(shown) == 1 and shown[0]["role"] == "tool"
    assert all("[note from the operator]" not in str(m.get("content")) for m in bodies[1]["messages"] if m is not shown[0])
    assert json.loads((out / control.STEER_LOG).read_text(encoding="utf-8"))["where"].startswith("under the write result")


def test_resume_launches_the_same_run_from_its_parent_in_a_new_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(control, "running_runs", lambda: [])
    folder = tmp_path / "20261204-planner-r1-resume1"
    folder.mkdir()
    (tmp_path / "20261204-planner-r1-resume2").mkdir()
    (folder / "run_spec.json").write_text(json.dumps({
        "harness": "planner", "agent": "opencode", "model": "vast/q3.8-27b-fp8", "effort": "xhigh",
        "game_id": "ps_modality-v1", "backend_url": "http://host.docker.internal:8000", "provider": "",
        "max_wall_seconds": 0, "options": {"max_steps": 800, "stop_after_levels": 0, "start_level": 1,
                                           "one_level": False}}))
    argv, output = control.resume_command(folder, max_steps=1200)
    assert output == tmp_path / "20261204-planner-r1-resume3"
    assert argv[argv.index("--continue-from") + 1] == str(folder) and argv[argv.index("--harness") + 1] == "planner"
    assert argv[argv.index("--max-steps") + 1] == "1200" and "--one-level" not in argv
    from agents.launch import build_parser
    from harnesses.registry import get_harness
    build_parser(get_harness("planner")).parse_args(argv)  # agents.launch accepts it

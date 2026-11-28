"""planner in auto-check mode, end to end: lean-loop (fake model, no API call) on the recorded Modality
moves. No check tool is offered; every change of rules.py is checked automatically and logged."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.lean_loop import LeanLoopSession
from harnesses.planner import prompt as planner_prompt
from harnesses.planner import run as planner_run
from harnesses.planner.tests.recorded import ROWS, RecordedEnv
from tests.agents.test_lean_loop import Stream, text_reply, tool_reply

RULES = (Path(__file__).with_name("data") / "modality_rules.py").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def private_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_PRIVATE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setenv("AVO_OPENROUTER_KEY_FILE", str(key))


def test_auto_check_is_chosen_by_the_agents_capability():
    assert planner_run.auto_check("lean-loop") is True
    assert planner_run.auto_check("opencode") is False and planner_run.auto_check("bare") is False


def test_lean_loop_plays_the_planner_with_automatic_checks(tmp_path, monkeypatch):
    script = [
        tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do", {"action": ROWS[0]["action"]})),
        tool_reply(("plan", ""), ("do", {"action": ROWS[1]["action"]})),
        tool_reply(("write", {"filePath": "rules.py", "content": RULES + "\n# revised\n"}),
                   ("do", {"action": ROWS[2]["action"]})),
        text_reply("Out of actions."),
    ]
    bodies = []

    def open_stream(session, payload):
        bodies.append(json.loads(payload))
        return Stream(script.pop(0) if script else text_reply("done"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    output = tmp_path / "out"
    result = planner_run.play(RecordedEnv(), output, agent="lean-loop", model="openrouter/qwen/qwen3.8-27b",
                              effort="medium", provider="deepinfra", max_steps=3, max_wall_seconds=0, harness_dir=None)
    assert result["error"] is None, result["error"]
    assert result["auto_check"] is True and result["action_count"] == 3
    assert result["planner"] == {"check": 2, "plan": 1}
    assert json.loads((output / "result.json").read_text(encoding="utf-8"))["auto_check"] is True
    logged = [json.loads(line) for line in (output / "planner_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [entry["command"] for entry in logged] == ["check", "plan", "check"]
    assert logged[0]["rules_sha"] != logged[2]["rules_sha"]
    # only do and plan beside the agent's own tools; the prompt says rules.py is checked automatically
    assert [tool["function"]["name"] for tool in bodies[0]["tools"]] == ["read", "write", "edit", "bash", "do", "plan"]
    system = bodies[0]["messages"][0]["content"]
    assert system.endswith(planner_prompt.PLANNER_NOTE_AUTO) and "check tests" not in system
    # the check result is shown under the tool call that changed rules.py, and only there
    tools = [m for m in bodies[1]["messages"] if m["role"] == "tool"]
    assert tools[0]["name"] == "write" and "\n\n[rules.py changed — automatic check]\n" in tools[0]["content"]
    assert "rules.py predicts" in tools[0]["content"]
    assert tools[1]["name"] == "do" and "automatic check" not in tools[1]["content"]
    later = [m for m in bodies[2]["messages"] if m["role"] == "tool"][2:]
    assert [m["name"] for m in later] == ["plan", "do"] and not any("automatic check" in m["content"] for m in later)
    manifest = json.loads((output / "session.json").read_text(encoding="utf-8"))
    assert manifest["capabilities"] == ["after_tool", "context_summary"] and manifest["game_tools"] == ["do", "plan"]

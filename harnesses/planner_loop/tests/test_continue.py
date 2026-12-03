"""Continuing a finished planner run: its moves, folder and (lean-loop) conversation go on in a new run.
lean-loop with a fake model, no API call, on the recorded Modality moves."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.lean_loop import LeanLoopSession
from harnesses.planner_loop import run as planner_run
from harnesses.planner_loop.tests.recorded import ROWS, RecordedEnv
from harnesses.planner_loop.tests.test_server import make
from tests.agents.test_lean_loop import Stream, text_reply, tool_reply

RULES = (Path(__file__).with_name("data") / "modality_rules.py").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def private_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_PRIVATE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setenv("AVO_OPENROUTER_KEY_FILE", str(key))


def test_a_finished_run_is_extended_with_its_moves_folder_and_conversation(tmp_path, monkeypatch):
    from harnesses.agentic import prompt as baseline_prompt
    script = [tool_reply(("write", {"filePath": "rules.py", "content": RULES}),  # checked automatically
                         ("do", {"action": ROWS[0]["action"]}), ("do", {"action": ROWS[1]["action"]})),
              text_reply("Out of actions."), text_reply("done")]
    bodies = []

    def open_stream(session, payload):
        bodies.append(json.loads(payload))
        return Stream(script.pop(0) if script else text_reply("done"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    parent = tmp_path / "parent"
    first = planner_run.play(RecordedEnv(), parent, agent="lean-loop", model="openrouter/qwen/qwen3.8-27b",
                             effort="medium", provider="deepinfra", max_steps=2, max_wall_seconds=0, harness_dir=None)
    assert first["action_count"] == 2 and first["reason"] == "step_budget_exhausted"
    (parent / "run_config.json").write_text(json.dumps({"framework": "planner", "game_id": "ps_modality-v1"}))
    # the recorder is bypassed by the fake stream: write the recorded request of the report turn by hand
    (parent / "calls").mkdir(exist_ok=True)
    (parent / "calls" / "0001.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"P" * 10)
    report = baseline_prompt.REPORT_PROMPT.format(reason="step_budget_exhausted", levels=0, total=4)
    recorded = [{"role": "system", "content": "old system"}, {"role": "user", "content": "Play the game now."},
                {"role": "assistant", "content": "", "reasoning": "THOUGHT", "reasoning_details": [{"type": "reasoning.text", "text": "THOUGHT"}],
                 "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "name": "read", "content": "Image read successfully"},
                {"role": "user", "content": [{"type": "text", "text": "Attached media from tool result:"},
                                             {"type": "image_url", "image_url": {"url": "[image saved as 0001.png]"}}]},
                {"role": "assistant", "content": "Out of actions."}, {"role": "user", "content": report}]
    (parent / "calls" / "0002.json").write_text(json.dumps({"request": {"messages": recorded}}), encoding="utf-8")
    script[:] = [tool_reply(("do", {"action": ROWS[2]["action"]})), text_reply("Out again."), text_reply("done")]
    bodies.clear()
    child = tmp_path / "child"
    from harnesses.agentic import agentic
    names = ("RESTART_PROMPT", "create_session", "CONTINUE_PROMPT", "IDLE_TURNS", "GameServer", "baseline_prompt")
    before = {name: getattr(agentic, name) for name in names}
    result = planner_run.play(RecordedEnv(), child, agent="lean-loop", model="openrouter/qwen/qwen3.8-27b",
                              effort="medium", provider="deepinfra", max_steps=3, max_wall_seconds=0, harness_dir=None,
                              parent=parent)
    assert result["error"] is None, result["error"]
    assert {name: getattr(agentic, name) for name in names} == before  # every swapped name is put back
    assert "current working folder" in bodies[0]["messages"][6]["content"]
    assert result["planner"] == {"check": 1, "plan": 0}  # counted on from the parent's planner_calls.jsonl
    assert result["action_count"] == 3 and result["actions"] == [row["action"] for row in ROWS[:3]]
    assert result["restored_messages"] == 5 and result["continued_from"] == str(parent)
    sent = bodies[0]["messages"]
    assert sent[0]["content"] != "old system"  # this session's system prompt
    assert [m["role"] for m in sent[1:7]] == ["user", "assistant", "tool", "user", "assistant", "user"]
    assert sent[2]["reasoning"] == "THOUGHT" and sent[4]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert sent[6]["content"].startswith("The game goes on with more actions: levels 0/4, 1 of 3 actions left.")
    assert (child / "workspace" / "rules.py").read_text(encoding="utf-8") == RULES  # the folder came back
    assert len((child / "transitions.jsonl").read_text(encoding="utf-8").splitlines()) == 3
    logged = [json.loads(line) for line in (child / "planner_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert logged[0]["moves_used"] == 0 and len(logged) == 1  # the parent's check, carried over; no new one


def test_continuing_needs_a_finished_planner_run_new_moves_the_same_game_and_start_level(tmp_path):
    from harnesses.planner_loop.harness import check_restart
    parent = tmp_path / "p"
    parent.mkdir()
    (parent / "run_config.json").write_text(json.dumps({"framework": "planner", "game_id": "g", "start_level": 1}))
    (parent / "transitions.jsonl").write_text("{}\n{}\n")
    with pytest.raises(ValueError, match="has not finished"):
        check_restart({"options": {"max_steps": 3}, "game_id": "g"}, parent)
    (parent / "result.json").write_text("{}")
    check_restart({"options": {"max_steps": 3}, "game_id": "g"}, parent)
    check_restart({"options": {"max_steps": 3, "start_level": 1}, "game_id": "g"}, parent)
    with pytest.raises(ValueError, match="no new moves"):
        check_restart({"options": {"max_steps": 2}, "game_id": "g"}, parent)
    with pytest.raises(ValueError, match="another game"):
        check_restart({"options": {"max_steps": 3}, "game_id": "h"}, parent)
    with pytest.raises(ValueError, match="started at level 1, not 2"):
        check_restart({"options": {"max_steps": 3, "start_level": 2}, "game_id": "g"}, parent)
    (parent / "run_config.json").write_text(json.dumps({"framework": "agentic", "game_id": "g"}))
    with pytest.raises(ValueError, match="not a planner_loop or planner run"):
        check_restart({"options": {"max_steps": 3}, "game_id": "g"}, parent)


def test_parent_context_reads_every_numbered_call_in_order_and_is_none_without_a_report(tmp_path):
    from harnesses.agentic import prompt as baseline_prompt
    parent = tmp_path / "p"
    (parent / "calls").mkdir(parents=True)
    assert planner_run.parent_context(parent) is None
    report = baseline_prompt.REPORT_PROMPT.format(reason="step_budget_exhausted", levels=0, total=4)
    plain = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
    (parent / "calls" / "0002.json").write_text(json.dumps({"request": {"messages": plain}}), encoding="utf-8")
    (parent / "calls" / "0001.png").write_bytes(b"png")
    assert planner_run.parent_context(parent) is None
    late = plain + [{"role": "assistant", "content": "late"}, {"role": "user", "content": report}]
    early = plain + [{"role": "assistant", "content": "early"}, {"role": "user", "content": report}]
    (parent / "calls" / "10000.json").write_text(json.dumps({"request": {"messages": late}}), encoding="utf-8")
    assert planner_run.parent_context(parent)[-1]["content"] == "late"  # five digits are read too
    (parent / "calls" / "9999.json").write_text(json.dumps({"request": {"messages": early}}), encoding="utf-8")
    assert planner_run.parent_context(parent)[-1]["content"] == "early"  # in numeric order, not by name



def test_a_refused_continuation_leaves_nothing_behind(tmp_path):
    from harnesses.planner_loop.server import PlannerServer
    parent = make(tmp_path / "parent")
    for row in ROWS[:3]:
        parent.handle("do", row["action"])
    (tmp_path / "work").mkdir()
    with pytest.raises(ValueError, match="no new moves"):
        PlannerServer(RecordedEnv(), tmp_path / "work", tmp_path / "child", 3, continue_from=parent.output)
    assert not (tmp_path / "child").exists()
    with pytest.raises(ValueError, match="no moves"):
        PlannerServer(RecordedEnv(), tmp_path / "work", tmp_path / "child", 9, continue_from=tmp_path / "nothing")
    assert not (tmp_path / "child").exists()

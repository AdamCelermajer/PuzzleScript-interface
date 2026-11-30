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
    # only do, plan and play beside the agent's own tools; the prompt says rules.py is checked automatically
    assert [tool["function"]["name"] for tool in bodies[0]["tools"]] == ["read", "write", "edit", "bash", "do", "plan", "play"]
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
    assert manifest["capabilities"] == ["after_tool", "context_summary", "restore_context"] and manifest["game_tools"] == ["do", "plan", "play"]


def test_a_new_level_replaces_the_history_by_a_summary_and_the_next_board(tmp_path, monkeypatch):
    level_up = next(i for i, row in enumerate(ROWS) if row["after"]["levels_completed"] > row["before"]["levels_completed"])
    moves = [("do", {"action": row["action"]}) for row in ROWS[:level_up + 2]]  # through the level, then one more
    script = [tool_reply(*moves),                                # completes level 1, then one move on level 2
              text_reply("RULES: chain walk. FOLDER: rules.py"),  # the summary
              text_reply("Out of actions.")]
    bodies = []

    def open_stream(session, payload):
        bodies.append(json.loads(payload))
        return Stream(script.pop(0) if script else text_reply("done"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    output = tmp_path / "out"
    result = planner_run.play(RecordedEnv(), output, agent="lean-loop", model="openrouter/qwen/qwen3.8-27b",
                              effort="medium", provider="deepinfra", max_steps=level_up + 2, max_wall_seconds=0,
                              harness_dir=None)
    assert result["error"] is None, result["error"]
    assert result["level_summary"] is True and result["levels_completed"] == 1
    # the summary is asked before the call after the reply that completed the level
    assert [body["tool_choice"] for body in bodies[:3]] == ["auto", "none", "auto"]
    assert bodies[1]["messages"][-1] == {"role": "user", "content": planner_prompt.LEVEL_SUMMARY_PROMPT}
    # the next call starts from the summary and the newest observation: level 2 after its first move
    after = bodies[2]["messages"]
    assert [m["role"] for m in after] == ["system", "user"]
    text = after[1]["content"].replace("\r\n", "\n")  # game.py prints \r\n on Windows
    assert text.startswith("Summary of the session so far:\nRULES: chain walk. FOLDER: rules.py\n\n"
                           + planner_prompt.LEVEL_SUMMARY_THEN)
    assert f"Last action: {ROWS[level_up + 1]['action']}\n" in text and "levels=1/" in text
    assert text.endswith("\n\nContinue.")
    events = [json.loads(line) for line in (output / "agent_events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e.get("reason") for e in events if e["type"] == "summary"] == ["requested"]


def test_no_level_summary_without_the_capability(monkeypatch):
    from types import SimpleNamespace
    session = SimpleNamespace(native_tools=True, capabilities=frozenset({"after_tool"}), workspace=".", after_tool=None)
    planner_prompt.game_tools("agent", session, "game.py", auto_check=True)
    assert session.after_tool is not None and not planner_prompt.level_summary(session)
    assert planner_run.level_summary("lean-loop") is True and planner_run.level_summary("opencode") is False


def test_the_picture_is_explained_with_its_real_size():
    from types import SimpleNamespace
    from harnesses.agentic import prompt as baseline_prompt
    grid = [[0, 1, 2, 2, 2], [3, 1, 4, 2, 5], [1, 1, 1, 2, 2]]
    frame = SimpleNamespace(frame=[grid], levels_completed=0, win_levels=4, available_actions=[], state="PLAYING",
                            rendered_frame=SimpleNamespace(width=700, height=420), projection={})
    assert planner_prompt.picture_line(frame) == "picture: frame.png, 700×420 px = 5×3 tiles of 140×140 px"
    auto = planner_prompt.module(auto_check=True)
    text = auto.observation(frame, 3, 30, "ACTION1")
    assert "\npicture: frame.png, 700×420 px = 5×3 tiles of 140×140 px\ngrid:\n0 1 2 2 2\n" in text
    assert text.replace("picture: frame.png, 700×420 px = 5×3 tiles of 140×140 px\n", "") == \
        baseline_prompt.observation(frame, 3, 30, "ACTION1")
    assert "tiles of 140×140 px" in auto.first_message(30, 1, frame)
    assert planner_prompt.PICTURE_NOTE in auto.system_prompt("agent", True)
    # without auto-check (OpenCode, Codex) nothing changes; without a picture there is no line
    assert planner_prompt.module().observation(frame, 3, 30) == baseline_prompt.observation(frame, 3, 30)
    assert planner_prompt.PICTURE_NOTE not in planner_prompt.module().system_prompt("agent", True)
    assert planner_prompt.picture_line(SimpleNamespace(frame=[grid], rendered_frame=None)) == ""


def test_a_finished_run_is_extended_with_its_moves_folder_and_conversation(tmp_path, monkeypatch):
    from harnesses.agentic import prompt as baseline_prompt
    script = [tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do", {"action": ROWS[0]["action"]}),
                         ("do", {"action": ROWS[1]["action"]})),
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
    # rules.py came back unchanged with the folder: the first tool call after the restart reports no change
    do_outputs = [m["content"] for m in bodies[1]["messages"] if m["role"] == "tool" and m["name"] == "do"]
    assert do_outputs and not any("automatic check" in text for text in do_outputs)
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
    from harnesses.planner.harness import check_restart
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
    with pytest.raises(ValueError, match="not a planner run"):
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

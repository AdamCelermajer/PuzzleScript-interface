"""planner_loop end to end: lean-loop (fake model, no API call) on the recorded Modality moves. The tools and the
system prompt are those of the 29 Nov run; rules.py is checked after every change; a new level gets a summary."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.lean_loop import LeanLoopSession
from harnesses.planner_loop.tests.recorded import ROWS, RecordedEnv
from harnesses.planner_loop import prompt, run
from tests.agents.test_lean_loop import Stream, text_reply, tool_reply

RULES = (Path(__file__).with_name("data") / "modality_rules.py").read_text(encoding="utf-8")
SETTINGS = dict(agent="lean-loop", model="openrouter/qwen/qwen3.8-27b", effort="medium", provider="deepinfra",
                max_wall_seconds=0, harness_dir=None)


@pytest.fixture(autouse=True)
def private_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_PRIVATE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setenv("AVO_OPENROUTER_KEY_FILE", str(key))


def fake_model(monkeypatch, script: list) -> list[dict]:
    bodies: list[dict] = []

    def open_stream(session, payload):
        bodies.append(json.loads(payload))
        return Stream(script.pop(0) if script else text_reply("done"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    return bodies


def test_rules_py_is_checked_under_the_tool_call_that_changed_it(tmp_path, monkeypatch):
    bodies = fake_model(monkeypatch, [
        tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do", {"action": ROWS[0]["action"]})),
        tool_reply(("plan", ""), ("do", {"action": ROWS[1]["action"]})),
        tool_reply(("write", {"filePath": "rules.py", "content": RULES + "\n# revised\n"}),
                   ("do", {"action": ROWS[2]["action"]})),
        text_reply("Out of actions.")])
    output = tmp_path / "out"
    result = run.play(RecordedEnv(), output, max_steps=3, **SETTINGS)
    assert result["error"] is None and result["action_count"] == 3, result
    assert result["planner"] == {"check": 2, "plan": 1}
    assert [tool["function"]["name"] for tool in bodies[0]["tools"]] == ["read", "write", "edit", "bash", "do", "plan"]
    assert bodies[0]["messages"][0]["content"].endswith(prompt.PICTURE_NOTE + prompt.NOTE)
    tools = [m for m in bodies[1]["messages"] if m["role"] == "tool"]
    assert tools[0]["name"] == "write" and f"\n\n{prompt.CHECK_HEAD}rules.py predicts" in tools[0]["content"]
    assert tools[1]["name"] == "do" and prompt.CHECK_HEAD not in tools[1]["content"]  # rules.py did not change
    later = [m for m in bodies[2]["messages"] if m["role"] == "tool"][2:]
    assert [m["name"] for m in later] == ["plan", "do"] and not any(prompt.CHECK_HEAD in m["content"] for m in later)


def test_a_new_level_replaces_the_history_by_a_summary_and_the_next_board(tmp_path, monkeypatch):
    level_up = next(i for i, row in enumerate(ROWS) if row["after"]["levels_completed"] > row["before"]["levels_completed"])
    bodies = fake_model(monkeypatch, [
        tool_reply(*[("do", {"action": row["action"]}) for row in ROWS[:level_up + 2]]),  # level 1, one move on level 2
        text_reply("RULES: chain walk. FOLDER: rules.py"),  # the summary
        text_reply("Out of actions.")])
    result = run.play(RecordedEnv(), tmp_path / "out", max_steps=level_up + 2, **SETTINGS)
    assert result["error"] is None and result["levels_completed"] == 1, result
    assert [body["tool_choice"] for body in bodies[:3]] == ["auto", "auto", "auto"]  # the summary may use tools
    assert bodies[1]["messages"][-1] == {"role": "user", "content": prompt.LEVEL_SUMMARY}
    after = bodies[2]["messages"]
    assert [m["role"] for m in after] == ["system", "user"]
    text = after[1]["content"].replace("\r\n", "\n")  # game.py prints \r\n on Windows
    assert text.startswith("Summary of the session so far:\nRULES: chain walk. FOLDER: rules.py\n\n"
                           + prompt.LEVEL_SUMMARY_THEN)
    assert f"Last action: {ROWS[level_up + 1]['action']}\n" in text and text.endswith("\n\nContinue.")


def test_which_agents_and_the_run_config_names_this_harness(tmp_path):
    with pytest.raises(SystemExit, match="needs an agent"):  # no after-tool hook
        run.main(["--agent", "bare", "--model", "m", "--game-id", "g", "--backend-url", "u", "--output-dir", "x"])
    with pytest.raises(SystemExit, match="restoring"):  # OpenCode plays it, but cannot continue a run
        run.main(["--agent", "opencode", "--model", "m", "--game-id", "g", "--backend-url", "u", "--output-dir", "x",
                  "--continue-from", str(tmp_path)])
    from harnesses.planner_loop.harness import PLANNER_LOOP
    parent = tmp_path / "p"
    parent.mkdir()
    (parent / "run_config.json").write_text(json.dumps({"framework": "planner", "game_id": "g", "start_level": 1}))
    (parent / "result.json").write_text("{}")
    (parent / "transitions.jsonl").write_text("{}\n")
    PLANNER_LOOP.check_restart({"options": {"max_steps": 3}, "game_id": "g"}, parent)  # a 29 Nov planner run
    (parent / "run_config.json").write_text(json.dumps({"framework": "agentic", "game_id": "g"}))
    with pytest.raises(ValueError, match="not a planner_loop or planner run"):
        PLANNER_LOOP.check_restart({"options": {"max_steps": 3}, "game_id": "g"}, parent)

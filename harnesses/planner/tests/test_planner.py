"""planner end to end: lean-loop (fake model, no API call) on the recorded Modality moves. The system prompt and
the three tools (do_tool, check_tool, planner_tool), the answers in the new names, no automatic check and no
summary; and the plan search is breadth first, as on 26 Nov."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lean_loop import LeanLoopSession
from harnesses.planner import prompt, rules, run
from harnesses.planner.tests.recorded import ROWS, RecordedEnv
from tests.agents.test_lean_loop import Stream, text_reply, tool_reply

DATA = Path(__file__).with_name("data")
RULES = (DATA / "modality_rules.py").read_text(encoding="utf-8")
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


def test_the_prompt_and_the_three_tools():
    assert prompt.SYSTEM_PROMPT.startswith("You are playing an unknown puzzle game.")
    assert "its files.\n\nYour main job is to learn the game's rules: make rules.py predict every move." in \
        prompt.SYSTEM_PROMPT
    assert "\n2. After every change to rules.py, call check_tool and fix what it reports.\n" in prompt.SYSTEM_PROMPT
    assert prompt.SYSTEM_PROMPT.endswith("Don't work out routes in your thinking: finding routes is planner_tool's job.")
    assert "Never search for moves" not in prompt.SYSTEM_PROMPT and "Play with do_tool" not in prompt.SYSTEM_PROMPT
    assert [t["name"] for t in prompt.TOOLS] == ["do_tool", "check_tool", "planner_tool"]
    assert "Returns the actions to play with do_tool, in order, or why there are none." in prompt.TOOLS[2]["description"]


def test_a_run_with_check_tool_and_planner_tool(tmp_path, monkeypatch):
    bodies = fake_model(monkeypatch, [
        tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do_tool", {"action": ROWS[0]["action"]})),
        tool_reply(("check_tool", ""), ("planner_tool", ""), ("do_tool", {"action": ROWS[1]["action"]})),
        text_reply("Out of actions.")])
    result = run.play(RecordedEnv(), tmp_path / "out", max_steps=2, **SETTINGS)
    assert result["error"] is None and result["action_count"] == 2, result
    assert result["planner"] == {"check": 1, "plan": 1}
    assert [t["function"]["name"] for t in bodies[0]["tools"]] == ["read", "write", "edit", "bash", "do_tool",
                                                                   "check_tool", "planner_tool"]
    assert bodies[0]["messages"][0]["content"] == prompt.SYSTEM_PROMPT
    tools = {m["name"]: m["content"] for m in bodies[2]["messages"] if m["role"] == "tool"}
    assert "automatic check" not in tools["write"]  # no hook after tool calls
    assert "rules.py predicts" in tools["check_tool"]
    assert "Play it with do_tool." in tools["planner_tool"] and "the do tool" not in tools["planner_tool"]


def test_the_plan_search_is_the_26_nov_breadth_first_search():
    """The same plans and the same number of boards searched as the 26 Nov rules_worker (git 01e61e1)."""
    old = subprocess.run(["git", "show", "01e61e1:frameworks/lean/rules_worker.py"], capture_output=True, text=True,
                         encoding="utf-8")
    if old.returncode:
        pytest.skip("the 26 Nov commit is not in this checkout")
    starts = json.loads((DATA / "modality-level-starts.json").read_text(encoding="utf-8"))["start_boards"]
    actions = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]
    worker = Path(__file__).parent / "_rules_worker_26nov.py"
    worker.write_text(old.stdout, encoding="utf-8")
    try:
        for level in ("1", "2", "3", "4"):
            job = {"code": RULES, "task": "plan", "board": starts[level], "actions": actions, "max_states": 100_000,
                   "seconds": 30}
            then = json.loads(subprocess.run([sys.executable, "-I", str(worker)], input=json.dumps(job),
                                             capture_output=True, text=True, encoding="utf-8").stdout)
            now = rules.plan(RULES, starts[level], actions, 100_000, 30)
            assert now["plan"] == then["plan"] and now["explored"] == then["explored"], level
    finally:
        worker.unlink(missing_ok=True)

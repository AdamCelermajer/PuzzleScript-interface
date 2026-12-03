"""planner_check end to end: lean-loop (fake model, no API call) on the recorded Modality moves, for both checks.
The two system prompts differ only in the tools line and the check line; the tools are do_tool and planner_tool,
plus check_tool for ``--check tool``; rules.py is checked after every change only for ``--check hook``."""
from __future__ import annotations

from pathlib import Path

import pytest

from harnesses.planner_check import prompt, run
from harnesses.planner_loop.prompt import CHECK_HEAD
from harnesses.planner_loop.tests.recorded import ROWS, RecordedEnv
from harnesses.planner_loop.tests.test_planner_loop import RULES, SETTINGS, fake_model, private_root  # noqa: F401
from tests.agents.test_lean_loop import text_reply, tool_reply


def test_the_two_prompts_differ_only_in_how_rules_py_is_checked():
    hook, tool = prompt.system_prompt("hook"), prompt.system_prompt("tool")
    assert hook.startswith("You are playing an unknown puzzle game.") and "Play with do_tool.\n\n" in hook
    assert "You also have planner_tool, which uses a rule file" in hook and "check_tool" not in hook
    assert "You also have two tools that use a rule file" in tool and "check_tool tests rules.py" in tool
    assert hook.replace(prompt.TOOLS_LINE["hook"], "").replace(prompt.CHECK_LINE["hook"], "") == \
        tool.replace(prompt.TOOLS_LINE["tool"], "").replace(prompt.CHECK_LINE["tool"], "")
    for text in (hook, tool):
        assert text.endswith(prompt.RULES_OF_PLAY) and "the do tool" not in text and " plan " not in text


def test_hook_checks_rules_py_after_every_change_with_the_new_tool_names(tmp_path, monkeypatch):
    bodies = fake_model(monkeypatch, [
        tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do_tool", {"action": ROWS[0]["action"]})),
        tool_reply(("planner_tool", ""), ("do_tool", {"action": ROWS[1]["action"]})),
        text_reply("Out of actions.")])
    result = run.play(RecordedEnv(), tmp_path / "out", "hook", max_steps=2, **SETTINGS)
    assert result["error"] is None and result["action_count"] == 2, result
    assert result["planner"] == {"check": 1, "plan": 1} and result["setup"] == "hook"
    assert [t["function"]["name"] for t in bodies[0]["tools"]] == ["read", "write", "edit", "bash", "do_tool",
                                                                   "planner_tool"]
    assert bodies[0]["messages"][0]["content"] == prompt.system_prompt("hook")
    tools = [m for m in bodies[2]["messages"] if m["role"] == "tool"]
    assert tools[0]["name"] == "write" and f"\n\n{CHECK_HEAD}rules.py predicts" in tools[0]["content"]
    assert tools[2]["name"] == "planner_tool" and "Play it with do_tool." in tools[2]["content"]
    assert "the do tool" not in tools[2]["content"]


def test_tool_gives_check_tool_and_no_automatic_check(tmp_path, monkeypatch):
    bodies = fake_model(monkeypatch, [
        tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do_tool", {"action": ROWS[0]["action"]})),
        tool_reply(("check_tool", ""), ("do_tool", {"action": ROWS[1]["action"]})),
        text_reply("Out of actions.")])
    result = run.play(RecordedEnv(), tmp_path / "out", "tool", max_steps=2, **SETTINGS)
    assert result["error"] is None and result["planner"] == {"check": 1, "plan": 0}, result
    assert [t["function"]["name"] for t in bodies[0]["tools"]][-3:] == ["do_tool", "planner_tool", "check_tool"]
    tools = [m for m in bodies[2]["messages"] if m["role"] == "tool"]
    assert tools[0]["name"] == "write" and CHECK_HEAD not in tools[0]["content"]
    assert tools[2]["name"] == "check_tool" and "rules.py predicts" in tools[2]["content"]


def test_hook_needs_an_agent_with_an_after_tool_hook():
    with pytest.raises(SystemExit, match="needs an agent"):
        run.main(["--agent", "bare", "--model", "m", "--game-id", "g", "--backend-url", "u", "--setup", "hook",
                  "--output-dir", "x"])


def test_the_launcher_passes_check_to_the_entry():
    from harnesses.registry import get_harness
    harness = get_harness("planner_check")
    spec = {"options": harness.check_options({"setup": "tool"}), "agent": "opencode", "model": "vast/m",
            "effort": "xhigh", "game_id": "g", "backend_url": "u", "provider": "", "max_wall_seconds": 0}
    argv = harness.entry(spec, False, Path("/r"), Path("/p"))
    assert argv[0] == "harnesses.planner_check.run" and argv[argv.index("--setup") + 1] == "tool"


def test_nov26_summary_is_the_26_nov_prompt_and_tools_plus_a_summary_at_each_new_level(tmp_path, monkeypatch):
    from harnesses.planner_loop import prompt as loop_prompt
    text = prompt.system_prompt("nov26-summary")
    assert text.endswith("Play with the do tool." + prompt.NOV26)
    assert text.endswith("Do not search for moves in your head: use plan. If it finds no plan, fix rules.py and try again.")
    level_up = next(i for i, row in enumerate(ROWS) if row["after"]["levels_completed"] > row["before"]["levels_completed"])
    bodies = fake_model(monkeypatch, [
        tool_reply(("check", ""), *[("do", {"action": row["action"]}) for row in ROWS[:level_up + 2]]),
        tool_reply(("do", {"action": "ACTION1"})),  # refused during the summary
        text_reply("RULES: chain walk."),
        text_reply("Out of actions.")])
    result = run.play(RecordedEnv(), tmp_path / "out", "nov26-summary", max_steps=level_up + 2, **SETTINGS)
    assert result["error"] is None and result["levels_completed"] == 1, result
    assert [t["function"]["name"] for t in bodies[0]["tools"]][-3:] == ["do", "plan", "check"]
    assert bodies[1]["messages"][-1] == {"role": "user", "content": loop_prompt.LEVEL_SUMMARY}
    assert "Not during the summary" in bodies[2]["messages"][-1]["content"]
    assert bodies[3]["messages"][1]["content"].replace("\r\n", "\n").startswith("Summary of the session so far:\nRULES: chain walk.")
    checks = [m["content"] for m in bodies[1]["messages"] if m["role"] == "tool" and m["name"] == "check"]
    assert checks and CHECK_HEAD not in "".join(m["content"] for m in bodies[1]["messages"] if m["role"] == "tool")

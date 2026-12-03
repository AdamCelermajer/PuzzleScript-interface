"""planner_lean on the 60 recorded Modality moves (offline): history/, the check, plan.py, play, the prompt and its
hooks, and a lean-loop run with a fake model (no API call)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.lean_loop import LeanLoopSession
from harnesses.planner_lean import prompt, run
from harnesses.planner_lean.prompt import PLAN_PY
from harnesses.planner_lean.server import LeanServer
from harnesses.planner.tests.recorded import ROWS, RecordedEnv
from tests.agents.test_lean_loop import Stream, text_reply, tool_reply

# a correct rules.py for Modality, written for the planner's sandbox (which gave it copy())
RULES = "def copy(board):\n    return [list(row) for row in board]\n\n\n" + (
    Path(__file__).parents[2] / "planner" / "tests" / "data" / "modality_rules.py").read_text(encoding="utf-8")
NO_RULE = "def step(board, action):\n    return None\n"
STAND_STILL = "def step(board, action):\n    return [list(row) for row in board]\n"


@pytest.fixture(autouse=True)
def private_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_PRIVATE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setenv("AVO_OPENROUTER_KEY_FILE", str(key))


def make(tmp_path: Path, moves: int = 0) -> LeanServer:
    (tmp_path / "work").mkdir(parents=True, exist_ok=True)
    server = LeanServer(RecordedEnv(), tmp_path / "work", tmp_path / "out", 800)
    for row in ROWS[:moves]:
        server.handle("do", row["action"])
    return server


def write(server: LeanServer, name: str, text: str) -> None:
    (server.workspace / name).write_text(text, encoding="utf-8")


def test_the_folder_starts_with_plan_py_and_keeps_every_levels_moves(tmp_path):
    server = make(tmp_path, 57)
    assert (server.workspace / "plan.py").read_text(encoding="utf-8") == PLAN_PY
    assert "ACTIONS = ['ACTION1', 'ACTION2', 'ACTION3', 'ACTION4', 'ACTION5', 'ACTION7']" in (
        server.workspace / "search.py").read_text(encoding="utf-8")
    first = (server.workspace / "history" / "level-1.txt").read_text(encoding="utf-8").splitlines()
    assert first[1:4] == [" ".join(map(str, row)) for row in ROWS[0]["before"]["grid"]]
    assert f"56 {ROWS[55]['action']}: level completed" in first
    assert first[-4] == "The board before move 56, the move that completed the level:"
    assert first[-3:] == [" ".join(map(str, row)) for row in ROWS[55]["before"]["grid"]]
    second = (server.workspace / "history" / "level-2.txt").read_text(encoding="utf-8")
    assert second.startswith("Level 2. Start board:") and f"\n57 {ROWS[56]['action']}: " in second
    # the baseline's own record of every move is written too
    assert len((server.output / "transitions.jsonl").read_text(encoding="utf-8").splitlines()) == 57
    assert not (server.output / "harness_errors.log").exists()


def test_the_check_shows_this_level_in_detail_and_earlier_levels_in_one_line(tmp_path):
    server = make(tmp_path, 58)
    write(server, "rules.py", STAND_STILL)
    ok, text = server.handle("check", "")
    assert ok and text.startswith("This level's 2 moves: rules.py predicts 0 right, 2 wrong, and has no rule for 0."), text
    assert "  move 57 " in text and "predicted -> real:" in text
    assert text.splitlines()[-1].startswith("Earlier levels (moves 1-56): ") and "won" not in text
    write(server, "rules.py", NO_RULE)
    assert "has no rule for 2." in server.handle("check", "")[1]
    assert make(tmp_path / "none").handle("check", "")[1] == "There is no rules.py in your folder yet."


def test_plan_runs_plan_py_and_says_where_it_leads(tmp_path):
    server = make(tmp_path, 3)
    write(server, "rules.py", RULES)
    text = server.handle("plan", "")[1]  # the starting target() is never True
    assert text.startswith("plan(board) returned None: no plan.") and "target() is True on none" in text, text
    write(server, "plan.py", PLAN_PY.replace("return False", "return board[0][0] == 7"))
    text = server.handle("plan", "")[1]
    assert text.startswith("plan(board) returned ") and "Where it ends under rules.py:\n7 " in text, text
    assert text.endswith("Play it with play.") and "won" not in text
    write(server, "plan.py", "def plan(board):\n    return 1 / 0\n")
    assert "ZeroDivisionError" in server.handle("plan", "")[1]
    assert [json.loads(line)["command"] for line in (server.output / "planner_calls.jsonl").open()] == ["plan"] * 3


# rules.py that predicts the recorded game exactly, and a plan.py that returns some of its recorded moves
ORACLE = "TABLE = {}\n" + "".join(f"TABLE[({str(row['before']['grid'])!r}, {row['action']!r})] = {row['after']['grid']!r}\n"
                                  for row in ROWS) + "def step(board, action):\n    return TABLE.get((str(board), action))\n"


def recorded_plan(start: int, end: int) -> str:
    return f"def plan(board):\n    return {[row['action'] for row in ROWS[start:end]]!r}\n"


def test_play_plays_the_last_plan_once_and_stops_where_rules_py_is_wrong_or_at_a_level_end(tmp_path):
    server = make(tmp_path)
    write(server, "rules.py", ORACLE)
    assert server.handle("play", "")[1].startswith("There is no plan to play")
    write(server, "plan.py", recorded_plan(0, 6))
    server.handle("plan", "")
    ok, text = server.handle("play", "")
    assert ok and text.startswith("Played 6 of the plan's 6 moves: ") and "Stopped" not in text, text
    assert server.handle("play", "")[1].startswith("There is no plan to play")  # a plan is played once
    write(server, "plan.py", recorded_plan(6, 8))
    server.handle("plan", "")
    server.handle("do", ROWS[6]["action"])
    assert server.handle("play", "")[1] == "The board has changed since the last plan: call plan again."
    write(server, "plan.py", recorded_plan(7, 9))
    server.handle("plan", "")
    write(server, "rules.py", STAND_STILL)  # rules.py changed after planning: its prediction is wrong at once
    text = server.handle("play", "")[1]
    assert "Played 1 of the plan's 2" in text and "was not what rules.py predicted" in text, text
    assert text.splitlines()[-1].startswith("rules.py: predicted wrong, predicted -> real: ")
    write(server, "rules.py", ORACLE)
    write(server, "plan.py", recorded_plan(8, 59))
    server.handle("plan", "")
    text = server.handle("play", "")[1]
    assert "Played 48 of the plan's 51" in text and "Stopped: the level ended." in text, text
    assert "LEVEL COMPLETED (1/" in text


def test_the_prompt_tools_and_hooks():
    shim = prompt.module()
    system = shim.system_prompt("agent", True, "game.py")
    assert system.endswith(prompt.PICTURE_NOTE + prompt.NOTE) and "won" not in prompt.NOTE
    asked = []
    session = SimpleNamespace(native_tools=True, workspace=".", start=lambda *a, **k: None,
                              request_summary=lambda text, then: asked.append((text, then())))
    tools = shim.game_tools("agent", session, "game.py")
    assert [tool["name"] for tool in tools] == ["do", "plan", "play"] and session.summary_prompt == prompt.CONTEXT_SUMMARY
    assert session.after_tool("do", {}, "LEVEL COMPLETED (1/4)\nnext board") is None
    assert asked == [(prompt.LEVEL_SUMMARY, prompt.LEVEL_SUMMARY_THEN + "LEVEL COMPLETED (1/4)\nnext board")]
    assert "verified" in prompt.LEVEL_SUMMARY and "out of date" in prompt.LEVEL_SUMMARY


def test_a_lean_loop_run_gets_the_check_under_the_tool_call_that_changed_rules_py(tmp_path, monkeypatch):
    script = [tool_reply(("write", {"filePath": "rules.py", "content": RULES}), ("do", {"action": ROWS[0]["action"]})),
              tool_reply(("plan", {}), ("do", {"action": ROWS[1]["action"]})), text_reply("done")]
    bodies = []

    def open_stream(session, payload):
        bodies.append(json.loads(payload))
        return Stream(script.pop(0) if script else text_reply("done"))

    monkeypatch.setattr(LeanLoopSession, "_open_stream", open_stream)
    result = run.play(RecordedEnv(), tmp_path / "out", agent="lean-loop", model="openrouter/qwen/qwen3.8-27b",
                      effort="medium", provider="deepinfra", max_steps=2, max_wall_seconds=0, harness_dir=None)
    assert result["error"] is None and result["action_count"] == 2, result
    assert result["planner"] == {"check": 1, "plan": 1, "play": 0}
    tools = [m for m in bodies[1]["messages"] if m["role"] == "tool"]
    assert tools[0]["name"] == "write" and prompt.CHECK_HEAD in tools[0]["content"]
    assert prompt.CHECK_HEAD not in tools[1]["content"]  # rules.py did not change again
    assert [tool["function"]["name"] for tool in bodies[0]["tools"]] == ["read", "write", "edit", "bash", "do", "plan", "play"]


def test_other_agents_are_refused():
    with pytest.raises(SystemExit, match="needs an agent"):
        run.main(["--agent", "opencode", "--model", "m", "--game-id", "g", "--backend-url", "u", "--output-dir", "x"])


def test_every_move_says_whether_rules_py_predicted_it(tmp_path):
    server = make(tmp_path)
    assert "rules.py" not in server.handle("do", ROWS[0]["action"])[1]  # no rules.py yet: nothing to say
    write(server, "rules.py", ORACLE)
    assert server.handle("do", ROWS[1]["action"])[1].endswith("rules.py: predicted right.")
    write(server, "rules.py", NO_RULE)
    assert server.handle("do", ROWS[2]["action"])[1].endswith("rules.py: no rule for this move.")

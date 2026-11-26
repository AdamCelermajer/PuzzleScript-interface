"""oc_planner offline: do answers as the baseline, check and plan on recorded Modality moves, the game script's
new commands end to end, and the prompt and tool swap."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from frameworks.baseline import agentic
from frameworks.baseline import prompt as baseline_prompt
from frameworks.baseline.agentic import GameServer
from frameworks.lean_oc.tests.test_lean_oc import ROWS, RecordedEnv
from frameworks.oc_planner import prompt as planner_prompt
from frameworks.oc_planner import run as planner_run
from frameworks.oc_planner.server import PlannerServer

RULES = (Path(__file__).resolve().parents[2] / "lean" / "tests" / "data" / "modality_rules.py").read_text(encoding="utf-8")


def make(tmp_path: Path, cls=PlannerServer):
    workspace = tmp_path / "work"
    workspace.mkdir(parents=True, exist_ok=True)
    return cls(RecordedEnv(), workspace, tmp_path / "out", 800)


def test_do_is_answered_exactly_as_the_baseline(tmp_path):
    planner, base = make(tmp_path / "a"), make(tmp_path / "b", GameServer)
    for row in ROWS[:30]:
        assert planner.handle("do", row["action"]) == base.handle("do", row["action"])
    assert len(planner.moves) == 30 and planner.moves[0]["i"] == 1


def test_check_and_plan_without_a_rule_file(tmp_path):
    server = make(tmp_path)
    for command in ("check", "plan"):
        ok, text = server.handle(command, "")
        assert ok and "There is no rules.py" in text
    assert server.calls == {"check": 0, "plan": 0} and not server.actions


def test_check_and_plan_with_the_correct_rules(tmp_path):
    server = make(tmp_path)
    for row in ROWS[:20]:
        server.handle("do", row["action"])
    (server.workspace / "rules.py").write_text(RULES, encoding="utf-8")
    ok, text = server.handle("check", "")
    assert ok and "wrong" not in text.split("\n")[0], text
    ok, text = server.handle("plan", "")
    assert ok and text.startswith("Plan found"), text
    assert len(server.actions) == 20  # neither costs an action
    assert server.calls == {"check": 1, "plan": 1}
    assert (server.output / "planner_calls.jsonl").read_text(encoding="utf-8").count("\n") == 2


def test_a_wrong_rule_is_reported(tmp_path):
    server = make(tmp_path)
    for row in ROWS[:10]:
        server.handle("do", row["action"])
    (server.workspace / "rules.py").write_text("def step(board, action):\n    return copy(board)\n"
                                               "def won(board):\n    return False\n", encoding="utf-8")
    ok, text = server.handle("check", "")
    assert ok and "wrong" in text and "predicted vs real" in text, text
    ok, text = server.handle("plan", "")
    assert ok and text.startswith("No plan"), text


def test_the_game_script_answers_check_and_plan(tmp_path):
    server = make(tmp_path).start()
    try:
        out = subprocess.run([sys.executable, str(server.script), "plan"], capture_output=True, text=True, timeout=20)
        assert out.returncode == 0 and "There is no rules.py" in out.stdout
        bad = subprocess.run([sys.executable, str(server.script), "plan", "x"], capture_output=True, text=True, timeout=20)
        assert bad.returncode != 0
    finally:
        server.stop()


def test_prompt_and_tools(tmp_path):
    session = SimpleNamespace(native_tools=True)
    shim = planner_prompt.module()
    assert shim.system_prompt("agent", True, "g.py") == baseline_prompt.system_prompt("agent", True, "g.py") + planner_prompt.PLANNER_NOTE
    assert "Do not search for moves in your head: use plan." in shim.system_prompt("agent", True, "g.py")
    tools = shim.game_tools("agent", session, "g.py")
    assert [tool["name"] for tool in tools] == ["do", "check", "plan"]
    assert tools[1]["command"] == ["python", "g.py", "check"] and "argument" not in tools[1]
    assert baseline_prompt.game_tools("agent", session, "g.py") == tools[:1]  # the baseline module is unchanged
    assert "python g.py plan" in shim.system_prompt("agent", False, "g.py")


def test_the_swap_is_undone(tmp_path):
    original = (agentic.GameServer, agentic.baseline_prompt)
    with planner_run.substituted(GameServer=PlannerServer, baseline_prompt=planner_prompt.module()):
        assert agentic.GameServer is PlannerServer
    assert (agentic.GameServer, agentic.baseline_prompt) == original

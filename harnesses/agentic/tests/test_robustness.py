"""Failures around the game and the records: a dying server thread, bookkeeping after a move, the end of a
run, the withheld move, the wall budget, continuations, start folders and old run specs."""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from game.types import GameAction, GameState
from harnesses.agentic import agentic as player
from harnesses.agentic import batch, continuation
from harnesses.agentic.agent_files import MAX_BYTES, FileHistory
from harnesses.agentic.agentic import GAME_CLI, GameServer, play, turn_limit
from harnesses.agentic.tests.test_agentic import (MALFORMED, Corridor, FailingSession, LevelPictures, ScriptedSession,
                                                  coach, game)
from harnesses.agentic.tests.test_baseline import FakeEnv, _frame
from harnesses.agentic.turn_based import TurnBasedRunner, WallBudgetExhausted


def started(tmp_path, env=None, **options):
    workspace, output = tmp_path / "ws", tmp_path / "out"
    workspace.mkdir()
    return GameServer(env or Corridor(), workspace, output, **{"max_steps": 10, **options}).start()


def rows(output):
    path = output / "transitions.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


# -- the game server and game.py ----------------------------------------------------------------

def test_the_server_thread_survives_a_failed_answer_and_answers_an_unreadable_request(tmp_path, monkeypatch):
    server = started(tmp_path)
    answer, failures = server._answer, []

    def fails_once(path):
        if not failures:
            failures.append(path)
            raise OSError("disk full")
        return answer(path)

    monkeypatch.setattr(server, "_answer", fails_once)
    try:
        (server.rpc / "first.request").write_text(json.dumps({"command": "do", "action": "ACTION4"}))
        deadline = time.monotonic() + 10
        while not failures and time.monotonic() < deadline:
            time.sleep(0.05)
        deadline = time.monotonic() + 10  # the thread lives on and answers the request on the next pass
        while not (server.rpc / "first.answer").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert failures and server._thread.is_alive() and json.loads((server.rpc / "first.answer").read_text())["ok"]
        (server.rpc / "bad.request").write_text("{not json")
        (server.rpc / "null.request").write_text("null")
        deadline = time.monotonic() + 10
        while not (server.rpc / "bad.answer").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        reply = json.loads((server.rpc / "bad.answer").read_text())
        assert reply["ok"] is False and "unreadable request" in reply["text"]
        assert not (server.rpc / "bad.request").exists()  # removed, so it is not answered again and again
        deadline = time.monotonic() + 10
        while not (server.rpc / "null.answer").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "unreadable request" in json.loads((server.rpc / "null.answer").read_text())["text"]
        code, text = game(server.script, "do", "ACTION4")  # the thread still serves
        assert code == 0 and "LEVEL COMPLETED (1/2)" in text and len(server.actions) == 2
    finally:
        server.stop()
    assert "disk full" in (tmp_path / "out" / player.ERROR_LOG).read_text()


def test_game_py_gives_up_with_a_clear_error_when_nobody_answers(tmp_path):
    home = tmp_path / "home"
    (home / ".game").mkdir(parents=True)
    script = home / "game.py"
    script.write_text(GAME_CLI.replace("WAIT = 900", "WAIT = 1"), encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), "do", "ACTION1"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 1 and "no answer from the game in 1 seconds" in out.stdout
    assert not list((home / ".game").glob("*.request"))  # it will not be played later


def test_a_failure_after_the_move_still_returns_the_observation_of_the_counted_move(tmp_path, monkeypatch):
    server = started(tmp_path)
    try:
        monkeypatch.setattr(server, "_record", lambda record: (_ for _ in ()).throw(OSError("no space")))
        monkeypatch.setattr(server.snapshots, "after_action", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
        ok, text = server.handle("do", "ACTION4")
    finally:
        server.stop()
    assert ok and text.startswith("Last action: ACTION4") and "2 5 2" in text and server.actions == ["ACTION4"]
    log = (tmp_path / "out" / player.ERROR_LOG).read_text()
    assert "recording the move: OSError: no space" in log and "world-model snapshot: RuntimeError: boom" in log


# -- the end of a run -----------------------------------------------------------------------------

def test_a_failing_step_at_the_end_does_not_cost_the_result_or_the_other_steps(tmp_path, monkeypatch):
    class BadClose(ScriptedSession):
        def close(self):
            raise RuntimeError("cannot close")

    session = BadClose([[("do", "ACTION4")] * 4])
    monkeypatch.setattr(player, "create_session", lambda agent_id: session)
    monkeypatch.setattr(player.world_model.Snapshots, "final", lambda self: (_ for _ in ()).throw(OSError("snap")))
    result = play(Corridor(), tmp_path / "out", agent="opencode", model="m", effort="low", provider="",
                  max_steps=10, max_wall_seconds=0, harness_dir=coach(tmp_path))
    assert result["status"] == "completed" and result["solved"]
    assert json.loads((tmp_path / "out" / "result.json").read_text())["action_count"] == 4
    assert (tmp_path / "out" / "workspace" / "AGENTS.md").is_file()  # the steps after the failures still ran
    log = (tmp_path / "out" / player.ERROR_LOG).read_text()
    assert "closing the session" in log and "final world-model snapshot" in log


def test_the_withheld_move_is_on_disk_at_once_and_a_killed_run_is_not_continued(tmp_path):
    server = started(tmp_path, LevelPictures(levels=3), stop_after_levels=1)
    output = tmp_path / "out"
    try:
        game(server.script, "do", "ACTION4")
        game(server.script, "do", "ACTION4")  # completes level 1: the level target
    finally:
        server.stop()
    # Killed here, before release(): the move is kept apart from transitions.jsonl, but kept.
    assert len(rows(output)) == 1 and (output / continuation.WITHHELD).is_file()
    (output / "run_config.json").write_text(json.dumps({"max_steps": 10}))
    with pytest.raises(ValueError, match="level target"):
        continuation.load_moves(output)
    continuation.release_withheld(output, output / "frames")
    assert [r["after"]["levels_completed"] for r in rows(output)] == [0, 1]
    assert (output / "frames" / "002.png").read_bytes() == b"level 1" and not (output / continuation.WITHHELD).exists()


def test_the_withheld_move_is_kept_in_memory_when_its_file_cannot_be_written(tmp_path, monkeypatch):
    monkeypatch.setattr(player, "withhold", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
    server = started(tmp_path, LevelPictures(levels=3), stop_after_levels=1)
    try:
        server.handle("do", "ACTION4")
        server.handle("do", "ACTION4")
    finally:
        server.stop()
    server.release()
    assert [r["after"]["levels_completed"] for r in rows(tmp_path / "out")] == [0, 1]


def test_a_picture_that_fails_is_not_a_failed_move(tmp_path, monkeypatch):
    server = started(tmp_path, LevelPictures(levels=3), stop_after_levels=1)
    try:
        server.handle("do", "ACTION4")
        monkeypatch.setattr(server, "_png", lambda: (_ for _ in ()).throw(ValueError("bad picture")))
        ok, text = server.handle("do", "ACTION4")
    finally:
        server.stop()
    assert ok and "Level target reached" in text
    server.release()
    assert [r["after"]["levels_completed"] for r in rows(tmp_path / "out")] == [0, 1]


def test_release_uses_the_memory_copy_for_an_unreadable_file_and_drops_the_file_once_recorded(tmp_path):
    output = tmp_path / "out"
    (output / "frames").mkdir(parents=True)
    record = {"action_index": 3, "after": {"levels_completed": 1}}
    (output / continuation.WITHHELD).write_text("{broken")
    continuation.release_withheld(output, output / "frames", (record, b"pic"))
    assert rows(output) == [record] and not (output / continuation.WITHHELD).exists()
    assert (output / "frames" / "003.png").read_bytes() == b"pic"
    (output / continuation.WITHHELD).write_text("{broken")
    assert continuation.release_withheld(output) is None  # nothing in memory: the file is kept as evidence
    assert (output / continuation.WITHHELD).is_file() and len(rows(output)) == 1
    (output / continuation.WITHHELD).unlink()
    continuation.withhold(output, record, b"pic")
    continuation.release_withheld(output, output / "missing-folder")  # the picture fails after the append
    assert len(rows(output)) == 2 and not (output / continuation.WITHHELD).exists()


def test_the_turn_cap_scales_with_the_budget_and_ends_the_run_as_turn_budget_exhausted(tmp_path, monkeypatch):
    assert turn_limit(50) == 40 and turn_limit(1000) == 200
    session = ScriptedSession([[("do", "ACTION3")]] * 5)  # one action a turn, never winning
    monkeypatch.setattr(player, "create_session", lambda agent_id: session)
    result = play(Corridor(width=5), tmp_path / "out", agent="opencode", model="m", effort="low", provider="",
                  max_steps=50, max_wall_seconds=0, harness_dir=coach(tmp_path), max_turns=2)
    assert result["reason"] == "turn_budget_exhausted" and result["agent_turns"] == 2 and result["max_turns"] == 2


def test_a_turn_that_worked_and_then_failed_is_not_idle(tmp_path, monkeypatch):
    class WorkedThenFailed(ScriptedSession):
        def turn(self, instruction, images=(), timeout=None):
            result = super().turn(instruction, images, timeout)
            if len(self.instructions) <= 2:  # ran a command (no game action), then the provider failed
                return SimpleNamespace(text="", error=MALFORMED, timed_out=False, events=[{"type": "command"}])
            return result

    session = WorkedThenFailed([[], [], [("do", "ACTION4")] * 4])  # two such turns in a row are allowed
    monkeypatch.setattr(player, "create_session", lambda agent_id: session)
    result = play(Corridor(), tmp_path / "out", agent="opencode", model="m", effort="low", provider="",
                  max_steps=10, max_wall_seconds=0, harness_dir=coach(tmp_path))
    assert result["reason"] == "task_goal_reached" and result["agent_turns"] == 3
    assert [turn.get("after_work") for turn in result["failed_turns"]] == [True, True]


def test_turns_that_keep_failing_after_work_without_a_move_end_the_run(tmp_path, monkeypatch):
    class AlwaysFailsAfterWork(ScriptedSession):
        def turn(self, instruction, images=(), timeout=None):
            super().turn(instruction, images, timeout)
            return SimpleNamespace(text="", error=MALFORMED, timed_out=False, events=[{"type": "tool"}])

    session = AlwaysFailsAfterWork([])
    monkeypatch.setattr(player, "create_session", lambda agent_id: session)
    result = play(Corridor(), tmp_path / "out", agent="opencode", model="m", effort="low", provider="",
                  max_steps=800, max_wall_seconds=0, harness_dir=coach(tmp_path))
    assert result["status"] == "error" and result["agent_turns"] == player.FAILED_TURNS
    assert "in a row without a move" in result["error"]


def test_a_full_context_after_work_still_opens_a_fresh_session(tmp_path, monkeypatch):
    full = "Invalid request parameters. Please check your input and try again."

    class FullAfterWork(ScriptedSession):
        def turn(self, instruction, images=(), timeout=None):
            super().turn(instruction, images, timeout)
            return SimpleNamespace(text="", error=full, timed_out=False, events=[{"type": "tool"}])

    sessions = [FullAfterWork([[("do", "ACTION4")]]), ScriptedSession([[("do", "ACTION4")] * 3])]
    monkeypatch.setattr(player, "create_session", lambda agent_id: sessions.pop(0))
    result = play(Corridor(), tmp_path / "out", agent="opencode", model="m", effort="low", provider="",
                  max_steps=10, max_wall_seconds=0, harness_dir=coach(tmp_path))
    assert result["solved"] and not sessions and result["failed_turns"][0]["new_session"] is True


def test_main_exits_non_zero_and_records_an_error_when_the_game_cannot_start(tmp_path, monkeypatch):
    class Broken(Corridor):
        def reset(self):
            raise RuntimeError("game service down")

    made = []
    real = tempfile.mkdtemp
    monkeypatch.setattr(player.tempfile, "mkdtemp", lambda **kw: made.append(real(**kw)) or made[-1])
    monkeypatch.setattr(player, "ArcadeEnv", lambda **kw: Broken())
    output = tmp_path / "run"
    with pytest.raises(SystemExit) as exit_:
        player.main(["--model", "m", "--game-id", "g", "--backend-url", "u", "--output-dir", str(output)])
    assert exit_.value.code != 0
    assert "game service down" in json.loads((output / "error.json").read_text())["message"]
    assert made and not any(Path(path).exists() for path in made)  # the temporary folders are gone


def test_main_exits_non_zero_when_the_run_ends_in_an_error(tmp_path, monkeypatch):
    session = FailingSession([], {1: MALFORMED, 2: MALFORMED, 3: MALFORMED})
    monkeypatch.setattr(player, "create_session", lambda agent_id: session)
    monkeypatch.setattr(player, "ArcadeEnv", lambda **kw: Corridor())
    monkeypatch.setattr(player.time, "sleep", lambda seconds: None)
    output = tmp_path / "run"
    with pytest.raises(SystemExit) as exit_:
        player.main(["--model", "m", "--game-id", "g", "--backend-url", "u", "--output-dir", str(output),
                     "--harness-dir", str(coach(tmp_path))])
    assert "3 in a row" in str(exit_.value.code)
    assert json.loads((output / "result.json").read_text())["status"] == "error"
    assert not (output / "error.json").exists()  # result.json already says how it ended


# -- continuations ------------------------------------------------------------------------------

def agent_parent(tmp_path, **config):
    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "run_config.json").write_text(json.dumps({
        "driver": "agent", "harness": "opencode", "provider": "", "model": "m", "reasoning_effort": "medium",
        "game_id": "g", "max_steps": 200, "start_level": 1, "stop_after_levels": None, **config}))
    (parent / "transitions.jsonl").write_text("")
    return parent


def continue_main(tmp_path, parent, monkeypatch, *extra):
    monkeypatch.setattr(player, "ArcadeEnv", lambda **kw: pytest.fail("the game must not be opened"))
    with pytest.raises(SystemExit) as exit_:
        player.main(["--model", "m", "--game-id", "g", "--backend-url", "u", "--output-dir", str(tmp_path / "child"),
                     "--continue-from", str(parent), *extra])
    return str(exit_.value.code)


def test_an_agent_continuation_must_keep_the_parent_settings(tmp_path, monkeypatch):
    parent = agent_parent(tmp_path, model="other")
    assert "model ('other', not 'm')" in continue_main(tmp_path, parent, monkeypatch)
    assert not (tmp_path / "child" / "run_config.json").exists()


def test_an_agent_continuation_refuses_a_parent_that_finished_its_game(tmp_path, monkeypatch):
    parent = agent_parent(tmp_path, stop_after_levels=1)
    (parent / "result.json").write_text(json.dumps({"status": "completed", "reason": "level_target_reached",
                                                    "solved": False}))
    assert "finished its game" in continue_main(tmp_path, parent, monkeypatch, "--stop-after-levels", "1")


def test_a_killed_controller_parent_gets_a_clear_message(tmp_path):
    parent = agent_parent(tmp_path)
    with pytest.raises(ValueError, match="neither result.json nor error.json"):
        continuation.load_parent(parent)


def test_the_history_prompt_sends_each_observation_once():
    side = lambda n: {"grid": [[n]], "state": "PLAYING", "levels_completed": 0, "win_levels": 1}
    history = [{"action_index": i, "action": "ACTION1", "before": side(i - 1), "after": side(i)} for i in (1, 2, 3)]
    sent = json.loads(continuation.history_prompt(history).split(":\n", 1)[1])
    assert sent[0] == {"start": side(0)} and [item["after"] for item in sent[1:]] == [side(1), side(2), side(3)]
    assert all("before" not in item for item in sent)


def test_check_restart_refuses_in_the_launcher_and_reads_the_parents_hidden_budget(tmp_path):
    from harnesses.agentic.harness import AGENTIC, check_restart

    parent = agent_parent(tmp_path, hide_budget=True)
    agent = {"options": AGENTIC.check_options({"driver": "agent"})}
    with pytest.raises(ValueError, match="carry_moves"):
        check_restart(agent, parent)
    controller = {"options": AGENTIC.check_options({})}
    with pytest.raises(ValueError, match="hide the budget"):
        check_restart(controller, parent)  # the child does not hide it, the parent did
    check_restart({"options": AGENTIC.check_options({"driver": "agent", "carry_moves": True,
                                                     "hide_budget": True})}, parent)


# -- the controller -------------------------------------------------------------------------------

class WallSession:
    """The second turn is cut at the wall deadline."""

    def __init__(self):
        self.reports = []

    def next_action(self, prompt, image_path=None):
        if getattr(self, "played", False):
            raise WallBudgetExhausted("cut at the deadline")
        self.played = True
        return {"action": "ACTION4"}

    def final_world_model(self, reason="", levels=0, total=0):
        self.reports.append(reason)
        return None


def test_the_controller_ends_a_turn_cut_at_the_deadline_as_wall_exhaustion(tmp_path):
    env = FakeEnv(_frame([[2, 0, 0]]), [_frame([[0, 2, 0]])])
    session = WallSession()
    result = TurnBasedRunner(env, session, tmp_path, max_steps=10).run()
    assert result.status == "completed" and result.reason == "wall_budget_exhausted" and session.reports == [result.reason]
    assert json.loads((tmp_path / "result.json").read_text())["action_count"] == 1


def test_the_session_raises_wall_exhaustion_only_at_the_deadline_and_the_report_gets_its_own_time(tmp_path):
    from harnesses.agentic.session import REPORT_SECONDS, CliGameSession, GameSessionConfig

    timeouts = []

    class Agent:
        turn_number = 1

        def turn(self, prompt, images=(), timeout=None):
            timeouts.append(timeout)
            return SimpleNamespace(text="", error="timed out", timed_out=True, events=[], session_id="", usage={})

    session = CliGameSession(GameSessionConfig(turn_timeout=1800), tmp_path / "work", tmp_path / "out")
    session.session = Agent()
    session.deadline = time.monotonic() - 1
    with pytest.raises(WallBudgetExhausted):
        session._turn("play", [], "game_action")
    session.deadline = time.monotonic() + 3600  # a turn timeout before the deadline stays an error
    with pytest.raises(RuntimeError, match="turn failed"):
        session._turn("play", [], "game_action")
    session.deadline = time.monotonic() - 1
    timeouts.clear()
    with pytest.raises(RuntimeError):
        session.final_world_model("wall_budget_exhausted")
    assert timeouts[0] == REPORT_SECONDS


def test_the_controller_withholds_the_level_target_move_until_the_report_is_over(tmp_path):
    seen = {}

    class Reporter:
        def next_action(self, prompt, image_path=None):
            return {"action": "ACTION4"}

        def final_world_model(self, reason="", levels=0, total=0):
            seen["rows"] = rows(tmp_path)
            seen["withheld"] = (tmp_path / continuation.WITHHELD).is_file()
            return None

    first = _frame([[2, 0]])
    first.win_levels = 3
    after = _frame([[7, 7]], levels_completed=1)
    after.win_levels = 3
    result = TurnBasedRunner(FakeEnv(first, [after]), Reporter(), tmp_path, max_steps=10, stop_after_levels=1).run()
    assert result.reason == "level_target_reached"
    assert json.loads((tmp_path / "result.json").read_text())["levels_completed"] == 1
    assert seen == {"rows": [], "withheld": True}  # the next level's grid was not in transitions.jsonl
    assert [r["after"]["grid"] for r in rows(tmp_path)] == [[[7, 7]]] and not (tmp_path / continuation.WITHHELD).exists()


def test_a_failed_report_still_records_the_withheld_move_and_is_not_masked(tmp_path, monkeypatch):
    class FailingReport:
        def next_action(self, prompt, image_path=None):
            return {"action": "ACTION4"}

    monkeypatch.setattr(continuation, "withhold", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
    first = _frame([[2, 0]])
    first.win_levels = 3
    after = _frame([[7, 7]], levels_completed=1)
    after.win_levels = 3
    runner = TurnBasedRunner(FakeEnv(first, [after]), FailingReport(), tmp_path, max_steps=10, stop_after_levels=1)
    monkeypatch.setattr(runner, "_save_world_model", lambda reason, frame: (_ for _ in ()).throw(RuntimeError("report")))
    with pytest.raises(RuntimeError, match="report"):
        runner.run()
    assert [r["after"]["grid"] for r in rows(tmp_path)] == [[[7, 7]]]  # kept in memory, recorded in finally


def test_a_restored_conversation_carries_the_parents_pictures(tmp_path):
    parent = tmp_path / "parent"
    (parent / "frames").mkdir(parents=True)
    (parent / "frames" / "001.png").write_bytes(b"png")
    move = {"action_index": 1, "decision": 1, "action": "ACTION4",
            "before": {"grid": [[2, 0]], "state": "NOT_FINISHED", "levels_completed": 0, "win_levels": 1},
            "after": {"grid": [[0, 2]], "state": "NOT_FINISHED", "levels_completed": 0, "win_levels": 1}}
    (parent / "transitions.jsonl").write_text(json.dumps(move) + "\n")
    (parent / "result.json").write_text(json.dumps({"reason": "step_budget_exhausted", "solved": False,
                                                    "action_count": 1}))
    env = FakeEnv(_frame([[2, 0]]), [_frame([[0, 2]]), _frame([[2, 0]], state=GameState.WIN, levels_completed=1)])
    for frame in env.step_frames:
        frame.state = GameState.WIN if frame.levels_completed else SimpleNamespace(value="NOT_FINISHED")
    session = SimpleNamespace(next_action=lambda prompt, image_path=None: {"action": "ACTION3"})
    output = tmp_path / "child"
    TurnBasedRunner(env, session, output, max_steps=5, continuation_from=parent, restored_call=7).run()
    assert (output / "frames" / "001.png").read_bytes() == b"png" and len(rows(output)) == 2


# -- start folders, file history, batches, old specs ---------------------------------------------

def test_start_must_be_a_study_start_folder_and_secrets_are_not_copied(tmp_path, monkeypatch):
    from harnesses.agentic import harness

    for name in (".", "puzzlescript_interface/games", "studies", "agents"):
        with pytest.raises(ValueError, match="studies/<study>/start"):
            harness.AGENTIC.check_options({"driver": "agent", "start": name})
    root = tmp_path / "repo"
    start = root / "studies" / "s" / "start" / "rules"
    start.mkdir(parents=True)
    for name in ("AGENTS.md", ".env", ".env.local", ".envrc", ".env-local", ".git/config", "__pycache__/x.pyc",
                 "venv/bin/python"):
        (start / name).parent.mkdir(parents=True, exist_ok=True)
        (start / name).write_text("x")
    monkeypatch.setattr(harness, "ROOT", root)
    monkeypatch.setattr(harness, "START_ROOT", root / "studies")
    harness.prepare({"options": {"start": "studies/s/start/rules"}}, tmp_path / "run")
    copied = sorted(p.relative_to(tmp_path / "run" / "start").as_posix()
                    for p in (tmp_path / "run" / "start").rglob("*") if p.is_file())
    assert copied == ["AGENTS.md"]


def test_file_history_skips_environments_keeps_every_look_and_marks_large_files(tmp_path):
    folder, output = tmp_path / "work", tmp_path / "run"
    (folder / ".venv" / "lib" / "site-packages").mkdir(parents=True)
    (folder / ".venv" / "lib" / "site-packages" / "big.py").write_text("x")
    history = FileHistory(folder, output)
    (folder / "notes.md").write_text("one")
    history.capture(3, "after 3 moves")
    (folder / "notes.md").write_text("two")
    (folder / "data.bin").write_bytes(b"0" * (MAX_BYTES + 1))
    history.capture(3, "after 3 moves")  # the same move count looked at again: the first copy stays
    found = [json.loads(line) for line in (output / "agent_files" / "index.jsonl").read_text().splitlines()]
    assert [r["path"] for r in found] == ["notes.md", "data.bin", "notes.md"]
    copies = {r["file"]: (output / "agent_files" / r["file"]).read_text() for r in found if r["file"]}
    assert sorted(copies.values()) == ["one", "two"] and len(copies) == 2
    assert next(r for r in found if r["path"] == "data.bin")["too_large"] is True


def test_file_history_skips_a_file_it_cannot_copy(tmp_path, monkeypatch):
    folder, output = tmp_path / "work", tmp_path / "run"
    folder.mkdir()
    (folder / "notes.md").write_text("one")
    history = FileHistory(folder, output)
    real = Path.write_bytes
    monkeypatch.setattr(Path, "write_bytes", lambda self, data: (_ for _ in ()).throw(OSError("full")))
    history.capture(1, "after 1 move")  # no exception
    monkeypatch.setattr(Path, "write_bytes", real)
    history.capture(2, "after 2 moves")  # recorded on the next look
    found = [json.loads(line) for line in (output / "agent_files" / "index.jsonl").read_text().splitlines()]
    assert [(r["at"], r["path"]) for r in found] == [(2, "notes.md")]


def test_a_cancelled_batch_run_removes_only_the_container_docker_shows_on_its_folder(tmp_path, monkeypatch):
    mine, other = "ps-agent-" + "a" * 12, "ps-agent-" + "b" * 12
    run, elsewhere = tmp_path / "run", tmp_path / "other"
    run.mkdir()
    calls = []

    def docker(command, **kw):
        calls.append(command)
        if command[:2] == ["docker", "ps"]:
            return SimpleNamespace(stdout=f"{other}\n{mine}\nsome-other-container\n")
        if command[:2] == ["docker", "inspect"]:
            mount = lambda source: json.dumps([{"Destination": "/results", "Source": str(source)}])
            return SimpleNamespace(stdout=f"/{other} {mount(elsewhere)}\n/{mine} {mount(run)}\n")
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(batch.subprocess, "run", docker)
    # launcher.json is in the folder the agent can write: a name planted there is never used.
    (run / "launcher.json").write_text(json.dumps({"container": f"{other}; rm -rf /"}))
    batch.remove_container(run)
    assert calls[-1] == ["docker", "rm", "-f", "--", mine]
    assert "some-other-container" not in calls[1]  # only ps-agent-<12 hex> names are asked about
    calls.clear()
    batch.remove_container(tmp_path / "unknown")  # no container on that folder: nothing removed
    assert not any(command[:2] == ["docker", "rm"] for command in calls)
    from agents.registry import AGENT_IDS
    assert batch.parse_args(["--agent", AGENT_IDS[-1]]).agent == AGENT_IDS[-1]


def test_old_run_specs_and_commands_get_todays_names():
    from harnesses.registry import current_command, current_names

    assert current_names({"schema": "run-spec-v1", "mode": "baseline-plus", "harness": "codex"})["harness"] == "agentic"
    assert current_names({"schema": "run-spec-v1", "mode": "campaign", "harness": "codex"})["harness"] == "avo"
    assert current_names({"kind": "avo", "agent_backend": "codex"})["harness"] is None  # a batch row: the catalog reads it
    assert current_command(["python", "-m", "harnesses.launch", "--framework", "baseline", "--harness", "codex",
                            "--notes"]) == ["python", "-m", "agents.launch", "--harness", "agentic", "--agent", "codex"]
    assert current_command(["python", "-m", "frameworks.baseline.run", "--no-window", "--notes", "--harness", "codex"]) \
        == ["python", "-m", "harnesses.agentic.run", "--notes", "--agent", "codex"]

"""lean_oc offline: the 15k StreamWatch on synthetic streams, the recorder hooks, the game server's solver
addition on recorded Modality moves, the FAIL game over, and the swap of agentic.py's names."""
from __future__ import annotations

import json
import random
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from frameworks.baseline import agentic
from frameworks.baseline import prompt as baseline_prompt
from frameworks.baseline.agentic import GameServer
from frameworks.lean.tests.fake_model import FakeModel
from frameworks.lean_oc import run as lean_oc_run
from frameworks.lean_oc.server import SOLVER_NOTE, FailState, LeanOCServer
from game.types import GameAction, GameState
from harnesses.lean import StreamWatch
from harnesses.recorder import CallRecorder

DATA = Path(__file__).resolve().parents[2] / "lean" / "tests" / "data"
ROWS = [json.loads(line) for line in (DATA / "modality-0001-first60.jsonl").read_text(encoding="utf-8").splitlines()]
ACTIONS = [GameAction.ACTION1, GameAction.ACTION2, GameAction.ACTION3, GameAction.ACTION4, GameAction.ACTION5,
           GameAction.ACTION7]


# -- the StreamWatch ---------------------------------------------------------------------------
def sse(*events) -> bytes:
    return b"".join(b"data: " + (e if isinstance(e, bytes) else json.dumps(e).encode()) + b"\n\n" for e in events)


def reply_stream(thinking_chunks: int, piece: str = "ab", reasoning_tokens: int = 1000) -> bytes:
    base = {"id": "gen-1", "provider": "Chutes"}
    thinking = [{**base, "choices": [{"delta": {"reasoning": piece}}]} for _ in range(thinking_chunks)]
    answer = [{**base, "choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "do", "arguments": "{}"}}]}}]},
              {**base, "choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
              {**base, "choices": [], "usage": {"completion_tokens": reasoning_tokens + 20,
                                                "completion_tokens_details": {"reasoning_tokens": reasoning_tokens}}}]
    return sse(*thinking, *answer, b"[DONE]")


def run_watch(stream: bytes, limit: int = 15_000, sizes=None):
    stops = []
    watch = StreamWatch(limit, stops.append, b'{"messages": [{"role": "system", "content": "S"}]}')
    out, stop, position = bytearray(), None, 0
    rng = random.Random(1)
    while position < len(stream) and not stop:
        size = sizes or rng.randint(1, 300)
        part, stop = watch.feed(stream[position:position + size])
        out += part
        position += size
    if not stop:
        tail, stop = watch.finish()
        out += tail
    return bytes(out), stop, stops


def test_a_normal_reply_passes_through_unchanged():
    stream = reply_stream(300, reasoning_tokens=800)
    for sizes in (None, 1, 7, 10_000):
        out, stop, stops = run_watch(stream, sizes=sizes)
        assert out == stream and stop is None and stops == []


def test_thinking_past_the_chunk_threshold_is_cut_while_streaming():
    stream = reply_stream(8_000, reasoning_tokens=21_000)
    out, stop, stops = run_watch(stream)
    assert stop and "thinking_limit" in stop and len(stops) == 1
    record = stops[0]
    assert record["thinking_chunks"] == 7_111 and record["estimated"] and record["thinking_tokens"] > 15_000
    assert b"tool_calls" not in out and out.count(b"reasoning") <= 7_111


def test_a_finished_reply_over_the_limit_is_held_back_before_its_answer():
    stream = reply_stream(100, reasoning_tokens=15_001)  # few chunks, but the server counts 15,001
    out, stop, stops = run_watch(stream)
    assert stop and "over_limit_at_end" in stop
    assert b"reasoning" in out and b"tool_calls" not in out and b"finish_reason" not in out  # the answer never reaches the client
    assert stops[0]["thinking_tokens"] == 15_001 and not stops[0]["estimated"]


def test_recorder_cuts_the_call_then_refuses_every_later_one(tmp_path):
    fake = FakeModel([{"thinking": "ab" * 8_000, "chunks": 8_000, "text": "<act>ACTION1</act>", "reasoning_tokens": 20_000,
                       "pause": 0.001}]).start()
    recorder = CallRecorder(tmp_path / "calls", turn=lambda: 1)
    base = recorder.start()
    recorder.upstream = fake.url.rsplit("/v1", 1)[0]
    stops = []

    def stop(record):
        stops.append(record)
        recorder.blocked = "the run ended"

    recorder.watch = lambda body: StreamWatch(15_000, stop, body)
    body = json.dumps({"model": "fake", "stream": True, "messages": [{"role": "user", "content": "x"}]}).encode()
    with urllib.request.urlopen(urllib.request.Request(base + "/v1/chat/completions", data=body, method="POST",
                                                       headers={"Content-Type": "application/json"}), timeout=30) as response:
        received = response.read()
    assert len(stops) == 1 and received.count(b'"reasoning"') <= 7_111 and b"<act>" not in received
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(urllib.request.Request(base + "/v1/chat/completions", data=body, method="POST",
                                                      headers={"Content-Type": "application/json"}), timeout=30)
    assert refused.value.code == 400
    recorder.stop()
    fake.stop()
    saved = sorted((tmp_path / "calls").glob("[0-9][0-9][0-9][0-9].json"))
    assert len(saved) == 2 and json.loads(saved[1].read_text(encoding="utf-8"))["status"] == 400
    assert len(fake.requests) == 1  # the refused call never reached the model


# -- the game server ------------------------------------------------------------------------------
def frame(side: dict) -> SimpleNamespace:
    return SimpleNamespace(frame=[side["grid"]], levels_completed=side["levels_completed"], win_levels=side["win_levels"],
                           available_actions=ACTIONS, state=GameState[side["state"]], rendered_frame=None, projection={})


class RecordedEnv:
    """Plays back the recorded moves; reset() at the start gives the first board."""

    def __init__(self) -> None:
        self.index = -1

    def reset(self):
        if self.index < 0:
            self.index = 0
            return frame(ROWS[0]["before"])
        return self._next("RESET")

    def step(self, action):
        return self._next(action.name)

    def _next(self, name):
        row = ROWS[self.index]
        assert row["action"] == name, (self.index, row["action"], name)
        self.index += 1
        return frame(row["after"])


def server(tmp_path, solver: bool, state=None, cls=LeanOCServer, **kwargs):
    workspace = tmp_path / "work"
    workspace.mkdir(parents=True, exist_ok=True)
    if cls is GameServer:
        return cls(RecordedEnv(), workspace, tmp_path / "out", 800)
    return cls(RecordedEnv(), workspace, tmp_path / "out", 800, solver=solver, state=state, **kwargs)


def test_without_the_solver_the_server_answers_as_the_baseline(tmp_path):
    plain = server(tmp_path / "a", False)
    base = server(tmp_path / "b", False, cls=GameServer)
    for row in ROWS[:20]:
        assert plain.handle("do", row["action"]) == base.handle("do", row["action"])
    assert not (tmp_path / "a" / "work" / "board.json").exists()


def test_solver_files_and_runs_at_surprises_and_new_levels(tmp_path):
    lean = server(tmp_path, True)
    work = tmp_path / "work"
    assert json.loads((work / "board.json").read_text())["board"] == ROWS[0]["before"]["grid"]
    (work / "solve.py").write_text("import json\nb = json.load(open('board.json'))\nm = json.load(open('moves.json'))\n"
                                   "print('level', b['level'], 'moves this level', len(m))\n")
    texts = [lean.handle("do", row["action"])[1] for row in ROWS[:57]]
    assert "[The harness ran your solve.py" not in texts[0]  # move 1 changed the board: no run
    nothing = next(i for i, row in enumerate(ROWS[:57]) if row["before"]["grid"] == row["after"]["grid"] and row["action"] != "RESET")
    assert ("[The harness ran your solve.py on the current board.json (the move changed nothing). It follows your "
            "rules, which may be wrong; a failed search can mean a wrong rule. Output:]\nlevel 1 moves this level") in texts[nothing]
    assert "(a new level)" in texts[55] and "level 2 moves this level 0" in texts[55]  # move 56 completed level 1
    moves = json.loads((work / "moves.json").read_text())
    assert [m["move"] for m in moves] == [57] and moves[0]["before"] == ROWS[56]["before"]["grid"]
    runs = [json.loads(line) for line in (tmp_path / "out" / "solver_runs.jsonl").read_text().splitlines()]
    assert runs and all(run["exit_code"] == 0 for run in runs)


def test_a_failing_or_slow_solver_does_not_break_the_game(tmp_path, monkeypatch):
    monkeypatch.setattr("frameworks.lean_oc.server.SOLVER_SECONDS", 1)
    lean = server(tmp_path, True)
    (tmp_path / "work" / "solve.py").write_text("import time\nprint('thinking')\ntime.sleep(5)\n")
    nothing = [i for i, row in enumerate(ROWS) if row["before"]["grid"] == row["after"]["grid"] and row["action"] != "RESET"]
    texts = [lean.handle("do", row["action"])[1] for row in ROWS[:nothing[0] + 1]]
    assert "[stopped after 1 s]" in texts[-1]
    (tmp_path / "work" / "solve.py").write_text("raise SystemExit('no plan')\n")
    texts = [lean.handle("do", row["action"])[1] for row in ROWS[nothing[0] + 1:nothing[1] + 1]]
    assert "exit code 1" in texts[-1] and "no plan" in texts[-1]


def test_a_fail_ends_the_game_and_writes_the_fail_files(tmp_path):
    state = FailState(15_000, tmp_path / "out")
    (tmp_path / "out").mkdir()
    lean = server(tmp_path, False, state=state)
    assert lean.handle("do", ROWS[0]["action"])[0]
    recorder = SimpleNamespace(blocked="")
    state.recorders.append(recorder)
    body = json.dumps({"messages": [{"role": "system", "content": "SYS"}, {"role": "user", "content": "the observation"}]}).encode()
    state.stop({"kind": "thinking_limit", "thinking_tokens": 15_200, "estimated": True, "thinking": "hmm " * 5000,
                "thinking_chunks": 7111, "thinking_chars": 20000, "body": body})
    assert lean.finished and lean.reason == "thinking_over_15k" and recorder.blocked
    ok, text = lean.handle("do", ROWS[1]["action"])
    assert not ok and "The game session is over (thinking_over_15k)" in text
    for name in ("prompt.md", "thinking.txt", "why.md"):
        assert (tmp_path / "out" / "fail" / name).is_file()
    assert "the observation" in (tmp_path / "out" / "fail" / "prompt.md").read_text()
    assert state.fail["thinking_tokens"] == 15_200


# -- the swap of agentic.py's names -----------------------------------------------------------
def test_prompt_module_adds_the_solver_paragraph_only_with_the_solver():
    plain, solver = lean_oc_run.prompt_module(False), lean_oc_run.prompt_module(True)
    assert plain.system_prompt("agent", True) == baseline_prompt.system_prompt("agent", True)
    assert solver.system_prompt("agent", True) == baseline_prompt.system_prompt("agent", True) + SOLVER_NOTE
    assert solver.observation is baseline_prompt.observation and solver.REPORT_PROMPT == baseline_prompt.REPORT_PROMPT
    for word in ("box", "crate", "wall", "push", "floor"):
        assert word not in SOLVER_NOTE.lower()


def test_names_are_swapped_only_for_the_run():
    original = (agentic.GameServer, agentic.baseline_prompt, agentic.create_session)
    with lean_oc_run.substituted(GameServer=LeanOCServer, baseline_prompt=lean_oc_run.prompt_module(True),
                                 create_session=lambda harness: None):
        assert agentic.GameServer is LeanOCServer
    assert (agentic.GameServer, agentic.baseline_prompt, agentic.create_session) == original


def test_sessions_get_the_watch_on_their_recorder(monkeypatch):
    class Session:
        def start(self, *args, **kwargs):
            self.recorder = SimpleNamespace(watch=None, blocked="")
            return self

    monkeypatch.setattr(agentic, "create_session", lambda harness: Session())
    state = FailState(15_000, Path("."))
    session = lean_oc_run.watched_sessions(state)("opencode")
    session.start()
    assert state.recorders == [session.recorder]
    assert isinstance(session.recorder.watch(b'{"stream": true}'), StreamWatch)
    assert session.recorder.watch(b'{"stream": false}') is None


def test_framework_entry_and_registry():
    from frameworks.lean_oc.framework import LEAN_OC
    from frameworks.registry import FRAMEWORKS
    assert FRAMEWORKS["lean_oc"] is LEAN_OC
    options = LEAN_OC.check_options({"solver": True, "stop_after_levels": 3})
    spec = {"harness": "opencode", "model": "openrouter/qwen/qwen3.8-27b", "effort": "xhigh", "game_id": "ps_modality-v1",
            "backend_url": "http://host.docker.internal:8100", "provider": "chutes", "max_wall_seconds": 10800,
            "options": options}
    argv = LEAN_OC.entry(spec, False, Path("/results"), Path("/parent"))
    assert argv[0] == "frameworks.lean_oc.run" and "--solver" in argv and argv[-2:] == ["--stop-after-levels", "3"]
    assert "--thinking-fail-limit" in argv and LEAN_OC.variant_label(options) == "lean_oc · solver · first 3 levels"

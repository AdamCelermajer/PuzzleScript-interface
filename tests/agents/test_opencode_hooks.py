"""OpenCode's after-tool hook and summary turn, without OpenCode (the plugin itself was checked end to end
in the agents image against a stub model on 2 Dec 2026)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from agents import opencode
from agents.base import CliSession, TurnResult
from agents.lean_loop import SUMMARY_REFUSED
from agents.opencode import OpenCodeSession, after_tool_plugin, tool_source

DO = {"name": "do", "description": "Act.", "argument": "action", "command": ["python", "game.py", "do"]}


def test_do_is_refused_while_the_summary_flag_exists_and_the_plugin_appends_the_answer(tmp_path):
    flag = tmp_path / "summarizing"
    source = tool_source(DO, tmp_path, flag)
    assert f"Bun.file({json.dumps(str(flag))}).exists()" in source and json.dumps(SUMMARY_REFUSED) in source
    assert "exists()" not in tool_source(DO, tmp_path)
    plugin = after_tool_plugin(tmp_path / "after_tool")
    assert '"tool.execute.after"' in plugin and "output.output =" in plugin and "@opencode-ai" not in plugin


def test_the_controller_answers_each_hooked_tool_call(tmp_path):
    session = OpenCodeSession()
    session.after_tool = lambda name, arguments, output: f"seen {name} {arguments['filePath']} {output}"
    session._requests = tmp_path
    session._stop_serving = threading.Event()
    session._server = threading.Thread(target=session._serve_after_tool, daemon=True)
    session._server.start()
    (tmp_path / "1.json").write_text(json.dumps({"tool": "write", "args": {"filePath": "rules.py"}, "output": "ok"}))
    for _ in range(100):
        if (tmp_path / "1.answer").exists():
            break
        time.sleep(0.05)
    session._stop_serving.set()
    session._server.join(timeout=5)
    assert (tmp_path / "1.answer").read_text(encoding="utf-8") == "seen write rules.py ok"
    assert not (tmp_path / "1.json").exists()


class Log:
    def __init__(self):
        self.events = []

    def write(self, **event):
        self.events.append(event)
        return event


def test_a_requested_summary_ends_the_turn_then_opens_a_new_session_from_it(tmp_path, monkeypatch):
    sent, stops = [], []

    def fake_turn(self, instruction, images=(), timeout=None):
        sent.append((instruction, self.session_id, self._summarizing.exists()))
        if instruction == "Play.":
            self.request_summary("SUMMARIZE", lambda: "NEXT BOARD")
            stops.append(self.stop_check())  # the turn is cut at the next finished step
        text = "SUMMARY" if instruction == "SUMMARIZE" else "ok"
        return TurnResult(text=text, session_id=self.session_id, usage={}, events=[], exit_code=0,
                          timed_out=False, error="")

    monkeypatch.setattr(CliSession, "turn", fake_turn)
    session = OpenCodeSession()
    session.log, session.session_id, session._summarizing = Log(), "ses_1", tmp_path / "summarizing"
    session.turn("Play.")
    result = session.turn("Go on.")
    assert stops == [True] and session.stop_check is None
    assert sent[1] == ("SUMMARIZE", "ses_1", True)  # the same session, with do refused
    assert sent[2] == ("Summary of the session so far:\nSUMMARY\n\nNEXT BOARD\n\nContinue.\n\nGo on.", "", False)
    assert result.text == "ok" and [e["type"] for e in session.log.events] == ["summary"]


def test_an_empty_summary_is_tried_twice_then_the_session_goes_on(tmp_path, monkeypatch):
    calls = []

    def fake_turn(self, instruction, images=(), timeout=None):
        calls.append(instruction)
        return TurnResult(text="", session_id=self.session_id, usage={}, events=[], exit_code=0,
                          timed_out=False, error="")

    monkeypatch.setattr(CliSession, "turn", fake_turn)
    session = OpenCodeSession()
    session.log, session.session_id, session._summarizing = Log(), "ses_1", tmp_path / "summarizing"
    session.request_summary("SUMMARIZE")
    session.turn("Go on.")
    assert calls == ["SUMMARIZE", "SUMMARIZE", "Go on."] and session.session_id == "ses_1"
    assert [e["type"] for e in session.log.events] == ["error", "error"]
    assert opencode.SUMMARY_ATTEMPTS == 2

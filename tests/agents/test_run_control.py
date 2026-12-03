"""Run control (agents/control.py) and the recorder's holding: a streamed call to a self-hosted model waits while
the run is paused or the server is unreachable, goes to the endpoint control.json names, gives up after the max
outage; a run stops cleanly on ``stop``."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agents import control, recorder as recorder_module
from agents.recorder import CallRecorder, KEEP_ALIVE

STREAM = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'
REQUEST = json.dumps({"model": "m", "stream": True, "messages": [{"role": "user", "content": "x"}]}).encode()


def upstream(fail_first: int = 0, status: int = 503):
    """A model server that answers ``status`` to its first ``fail_first`` calls, then streams."""
    seen = {"calls": 0}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen["calls"] += 1
            if seen["calls"] <= fail_first:
                self.send_error(status)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(STREAM)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def post(url: str, body: bytes = REQUEST) -> bytes:
    request = urllib.request.Request(url + "/v1/chat/completions", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(recorder_module, "HOLD_RETRY_SECONDS", 0.05)


def make(tmp_path, server, hold=True) -> tuple[CallRecorder, str]:
    rec = CallRecorder(tmp_path / "calls", turn=lambda: 1, upstream=f"http://127.0.0.1:{server.server_address[1]}",
                       hold=tmp_path if hold else None)
    return rec, rec.start()


def test_a_call_waits_while_the_server_is_down_and_then_streams(tmp_path):
    server, seen = upstream(fail_first=3)
    rec, url = make(tmp_path, server)
    try:
        body = post(url)
    finally:
        rec.stop()
        server.shutdown()
    assert seen["calls"] == 4 and body.startswith(KEEP_ALIVE) and body.endswith(STREAM)
    record = json.loads((tmp_path / "calls" / "0001.json").read_text(encoding="utf-8"))
    assert record["status"] == 200 and record["error"] is None and record["response"]["content"] == "hi"
    assert record["held"][0]["kind"] == "outage" and "503" in record["held"][0]["why"]
    assert json.loads((tmp_path / control.OUTAGES).read_text(encoding="utf-8"))["kind"] == "outage"


def test_without_holding_an_error_goes_straight_to_the_agent(tmp_path):
    server, seen = upstream(fail_first=1)
    rec, url = make(tmp_path, server, hold=False)
    try:
        with pytest.raises(urllib.error.HTTPError):
            post(url)
    finally:
        rec.stop()
        server.shutdown()
    assert seen["calls"] == 1


def test_pause_holds_the_call_until_resume(tmp_path):
    server, seen = upstream()
    rec, url = make(tmp_path, server)
    control.write(tmp_path, state="pause")
    out = {}
    thread = threading.Thread(target=lambda: out.setdefault("body", post(url)))
    thread.start()
    try:
        time.sleep(0.4)
        assert seen["calls"] == 0 and thread.is_alive()
        control.write(tmp_path, state="run")
        thread.join(10)
    finally:
        rec.stop()
        server.shutdown()
    assert seen["calls"] == 1 and out["body"].endswith(STREAM)
    record = json.loads((tmp_path / "calls" / "0001.json").read_text(encoding="utf-8"))
    assert record["held"][0]["kind"] == "pause"


def test_the_endpoint_in_control_json_is_used_from_the_next_call(tmp_path):
    old, old_seen = upstream()
    new, new_seen = upstream()
    rec, url = make(tmp_path, old)
    try:
        post(url)
        control.write(tmp_path, endpoint=f"http://127.0.0.1:{new.server_address[1]}/v1")
        post(url)
    finally:
        rec.stop()
        old.shutdown()
        new.shutdown()
    assert old_seen["calls"] == 1 and new_seen["calls"] == 1
    assert json.loads((tmp_path / "calls" / "0002.json").read_text(encoding="utf-8"))["url"].startswith(
        f"http://127.0.0.1:{new.server_address[1]}/")


def test_after_the_max_outage_the_call_fails_and_later_calls_fail_at_once(tmp_path):
    server, seen = upstream(fail_first=10_000)
    rec, url = make(tmp_path, server)
    control.write(tmp_path, max_outage_minutes=0.005)  # 0.3 s
    try:
        body = post(url)
        calls = seen["calls"]
        with pytest.raises(urllib.error.HTTPError) as second:  # gave up: fails at once, not sent again
            post(url)
    finally:
        rec.stop()
        server.shutdown()
    assert b'"error"' in body and b"unreachable" in body
    assert second.value.code == 502 and "unreachable" in str(second.value.reason) and seen["calls"] == calls
    holds = [json.loads(line) for line in (tmp_path / control.OUTAGES).read_text(encoding="utf-8").splitlines()]
    assert holds[0]["gave_up"] is True


def test_control_json_defaults_and_writes(tmp_path):
    assert control.read(tmp_path) == {"state": "run", "endpoint": "", "max_outage_minutes": 60}
    control.write(tmp_path, state="stop")
    assert control.stopped(tmp_path) and control.read(tmp_path)["state"] == "stop"
    (tmp_path / control.CONTROL).write_text("not json", encoding="utf-8")
    assert control.read(tmp_path)["state"] == "run"


def test_a_stopped_run_ends_with_reason_stopped_and_asks_for_no_report(tmp_path, monkeypatch):
    from harnesses.planner import run
    from harnesses.planner.tests.recorded import RecordedEnv
    from harnesses.planner.tests.test_planner import SETTINGS, fake_model, private_root  # noqa: F401
    monkeypatch.setenv("HARNESS_PRIVATE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setenv("AVO_OPENROUTER_KEY_FILE", str(key))
    bodies = fake_model(monkeypatch, [])
    output = tmp_path / "out"
    output.mkdir()
    control.write(output, state="stop")
    result = run.play(RecordedEnv(), output, max_steps=5, **SETTINGS)
    assert result["reason"] == "stopped" and result["action_count"] == 0 and bodies == []

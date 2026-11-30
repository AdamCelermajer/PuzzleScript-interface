"""Audit fixes (Nov 2026): origin guard, container ownership, stale stops, NaN catalog, usage dialects,
paper URL checks and smaller hardening. Offline: scratch roots, Docker and the network patched."""
import json
import socket
import subprocess
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from functools import partial

from fastapi.testclient import TestClient as _TestClient

# The API answers only trusted Host names (workbench/security.py), not TestClient's "testserver".
TestClient = partial(_TestClient, base_url="http://127.0.0.1")

from harnesses.registry import SPEC_SCHEMA
from workbench.catalog import set_archived, snapshot
from workbench.experiments import create_router, write_json
from workbench.security import OriginGuard


def put(root: Path, relative: str, value) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
    return path


def router_client(root: Path) -> TestClient:
    app = FastAPI()
    app.include_router(create_router(root))
    return TestClient(app)


# ---------------------------------------------------------------- origin guard

@pytest.fixture(autouse=True)
def no_tailscale(monkeypatch):
    from workbench import security
    monkeypatch.setattr(security, "_tailscale_names", lambda: frozenset())

@pytest.fixture
def guarded(monkeypatch):
    monkeypatch.setenv("WORKBENCH_ALLOWED_HOSTS", "adampalace-pc.tail65f3f9.ts.net")
    monkeypatch.delenv("WORKBENCH_TOKEN", raising=False)
    app = FastAPI()
    app.add_middleware(OriginGuard)

    @app.post("/api/workbench/change")
    def change():
        return {"changed": True}

    @app.get("/api/workbench/read")
    def read():
        return {"read": True}

    @app.post("/api/workbench/paper-investigation/papers/upload")
    def upload():
        return {"uploaded": True}

    return TestClient(app)


def test_the_api_answers_only_its_own_host_names(guarded):
    for host in ("127.0.0.1:8010", "localhost:8010", "adampalace-pc.tail65f3f9.ts.net"):
        assert guarded.get("/api/workbench/read", headers={"Host": host}).status_code == 200, host
    # A browser page through DNS rebinding, a client using another name, a smuggled second name.
    # (A container can still send Host: 127.0.0.1:8010; only WORKBENCH_TOKEN stops its changes.)
    for host in ("evil.example:8010", "host.docker.internal:8010", "127.0.0.1:8010, evil.example"):
        assert guarded.get("/api/workbench/read", headers={"Host": host}).status_code == 403, host


def test_a_failed_tailscale_lookup_is_retried_later(monkeypatch):
    from workbench import security
    monkeypatch.undo()  # the real lookup function, with the subprocess call stubbed below
    answers = iter([frozenset(), frozenset({"box.tail0000.ts.net", "box"})])
    monkeypatch.setattr(security, "_ask_tailscale", lambda: next(answers))
    monkeypatch.setattr(security, "_tailscale", {})
    clock = [1000.0]
    monkeypatch.setattr(security.time, "monotonic", lambda: clock[0])
    assert security._tailscale_names() == frozenset()
    assert security._tailscale_names() == frozenset()  # within the minute: not asked again
    clock[0] += security.TAILSCALE_RETRY_SECONDS + 1
    assert "box" in security._tailscale_names()


def test_spa_posts_pass_directly_and_through_the_vite_proxy(guarded):
    # Direct: Host and Origin agree. Proxied: Vite (changeOrigin) rewrote Host to the API address.
    for origin, host in (("http://localhost:5173", "localhost:5173"),
                         ("http://127.0.0.1:5173", "127.0.0.1:8010"),
                         ("https://adampalace-pc.tail65f3f9.ts.net", "127.0.0.1:8010"),
                         ("http://adampalace-pc:5173", "127.0.0.1:8010"),
                         ("http://100.101.102.103", "127.0.0.1:8010")):
        response = guarded.post("/api/workbench/change", json={},
                                headers={"Origin": origin, "Host": host, "Sec-Fetch-Site": "same-origin"})
        assert response.status_code == 200, origin
    # Scripts and curl send no Origin; bodyless POSTs are fine.
    assert guarded.post("/api/workbench/change").status_code == 200


def test_this_machines_tailscale_name_is_trusted_without_configuration(guarded, monkeypatch):
    from workbench import security
    monkeypatch.delenv("WORKBENCH_ALLOWED_HOSTS")
    origin = {"Origin": "https://box.tail0000.ts.net"}
    assert guarded.post("/api/workbench/change", headers=origin).status_code == 403
    monkeypatch.setattr(security, "_tailscale_names", lambda: frozenset({"box.tail0000.ts.net", "box"}))
    assert guarded.post("/api/workbench/change", headers=origin).status_code == 200


def test_cross_origin_changes_are_refused(guarded):
    for headers in ({"Origin": "https://evil.example"},
                    {"Origin": "https://evil.example", "Host": "127.0.0.1:8010"},  # through the proxy
                    {"Origin": "http://evil.example:8010", "Host": "evil.example:8010"},  # DNS rebinding
                    {"Origin": "null"},
                    {"Sec-Fetch-Site": "cross-site"}):
        assert guarded.post("/api/workbench/change", headers=headers).status_code == 403, headers
    # Reads are never blocked.
    assert guarded.get("/api/workbench/read", headers={"Origin": "https://evil.example"}).status_code == 200


def test_bodies_must_be_json_except_the_pdf_upload(guarded):
    assert guarded.post("/api/workbench/change", content=b'{"a":1}',
                        headers={"Content-Type": "text/plain"}).status_code == 415
    assert guarded.post("/api/workbench/change", content=b"a=1",
                        headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 415
    upload = "/api/workbench/paper-investigation/papers/upload"
    assert guarded.post(upload, content=b"%PDF-", headers={"Content-Type": "application/pdf"}).status_code == 200
    assert guarded.post(upload, content=b"%PDF-", headers={"Content-Type": "text/plain"}).status_code == 415


def test_optional_token_is_required_only_when_configured(guarded, monkeypatch):
    monkeypatch.setenv("WORKBENCH_TOKEN", "secret")
    assert guarded.post("/api/workbench/change", json={}).status_code == 401
    assert guarded.post("/api/workbench/change", json={}, headers={"X-Workbench-Token": "wrong"}).status_code == 401
    assert guarded.post("/api/workbench/change", json={}, headers={"X-Workbench-Token": "secret"}).status_code == 200
    assert guarded.get("/api/workbench/read").status_code == 200


def test_the_app_installs_the_guard_and_builds_the_paper_library_lazily(tmp_path):
    from workbench import app as app_module
    with patch.object(app_module, "PaperLibrary") as library_class:
        client = TestClient(app_module.create_app(paper_assistant=Mock()))
        library_class.assert_not_called()  # importing/creating the app writes nothing
        library_class.return_value.list_papers.return_value = []
        library_class.return_value.root = tmp_path
        assert client.get("/api/workbench/paper-investigation/papers").status_code == 200
        library_class.assert_called_once()
        refused = client.post("/api/workbench/paper-investigation/ask", json={"paper": "avo", "question": "q"},
                              headers={"Origin": "https://evil.example"})
        assert refused.status_code == 403


def test_upload_stops_reading_at_the_size_limit(tmp_path):
    from workbench import app as app_module
    from workbench.paper_library import PaperLibrary
    with patch.object(app_module, "MAX_PDF_BYTES", 10):
        client = TestClient(app_module.create_app(paper_assistant=Mock(),
                                                  paper_library=PaperLibrary(tmp_path / "papers")))
        response = client.post("/api/workbench/paper-investigation/papers/upload", content=b"%PDF-" + b"x" * 20,
                               headers={"Content-Type": "application/pdf"})
    assert response.status_code == 413


# ---------------------------------------------------------------- batch worker and stops

def test_one_child_that_will_not_stop_does_not_end_the_batch(tmp_path):
    from workbench import experiment_job
    directory = tmp_path / "output/workbench/job"
    directory.mkdir(parents=True)
    rows = [{"id": str(i), "kind": "codex", "output": str(directory / f"run-000{i}"), "command": ["child"],
             "status": "queued"} for i in (1, 2)]
    write_json(directory / "job.json", {"config": {"parallel": 2, "max_hours": .1}, "runs": rows})
    stuck = Mock(pid=1)
    stuck.poll.return_value = None
    polls = iter([None, None, None, 0, 0, 0, 0, 0])

    def healthy_poll():
        value = next(polls)
        # The user stops run-0001 while both run.
        write_json(directory / "stopped_runs.json", {"runs": [{"run": "run-0001", "at": "now"}]})
        return value

    healthy = Mock(pid=2)
    healthy.poll.side_effect = healthy_poll

    def stop_child(process, row):
        raise subprocess.TimeoutExpired("docker rm", 20)

    with patch.object(experiment_job.subprocess, "Popen", side_effect=[stuck, healthy]), \
            patch.object(experiment_job, "stop_child", side_effect=stop_child), \
            patch.object(experiment_job.time, "sleep"):
        experiment_job.run_job(directory)
    saved = json.loads((directory / "job.json").read_text())
    assert saved["runs"][0]["status"] == "unconfirmed" and "Could not confirm" in saved["runs"][0]["error"]
    assert saved["runs"][1]["status"] == "completed"  # the rest of the batch went on to the end
    assert saved["status"] == "failed" and "Could not confirm" in saved["error"]


def stale_batch(root: Path, status="running") -> Path:
    directory = root / "output/workbench/stale"
    rows = [{"id": f"output/workbench/stale/run-000{i}", "kind": "codex", "launcher": "harnesses",
             "output": str(directory / f"run-000{i}"), "status": state}
            for i, state in ((1, "running"), (2, "running"), (3, "completed"))]
    rows[0]["container"] = "ps-agent-111111111111"
    put(root, "output/workbench/stale/job.json", {"status": status, "heartbeat": time.time() - 600,
                                                    "config": {"kind": "matrix"}, "runs": rows})
    for i in (1, 2, 3):
        put(root, f"output/workbench/stale/run-000{i}/launcher.json", {"container": "ps-agent-999999999999"})
    return directory


def test_stop_with_a_dead_worker_removes_the_batch_containers_itself(tmp_path):
    directory = stale_batch(tmp_path)
    mounts = {str((directory / "run-0002").resolve()).casefold(): "ps-agent-222222222222",
              str((directory / "run-0003").resolve()).casefold(): "ps-agent-333333333333"}
    with router_client(tmp_path) as client, \
            patch("workbench.catalog.live_containers", return_value=(mounts, None)), \
            patch("workbench.experiment_job.live_containers", return_value=(mounts, None)), \
            patch("workbench.experiments.subprocess.run",
                  return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
        response = client.post("/api/workbench/experiments/stop", params={"job": "output/workbench/stale"})
    assert response.status_code == 202
    body = response.json()
    assert body["worker_alive"] is False and "failed" not in body
    # Run 1 by its worker-recorded name, run 2 by Docker's mount; finished run 3 and launcher.json untouched.
    assert body["containers_removed"] == ["ps-agent-111111111111", "ps-agent-222222222222"]
    assert [call.args[0] for call in run.call_args_list] == [
        ["docker", "rm", "-f", "ps-agent-111111111111"], ["docker", "rm", "-f", "ps-agent-222222222222"]]
    # The batch is recorded as stopped (resumable), not left "running" forever.
    saved = json.loads((directory / "job.json").read_text())
    assert saved["status"] == "cancelled"
    assert [r["status"] for r in saved["runs"]] == ["cancelled", "cancelled", "completed"]
    job = snapshot(tmp_path, {})["jobs"][0]
    assert job["status"] == "cancelled" and job["can_resume"] and not job["can_stop"]


def test_a_container_that_docker_does_not_remove_is_not_reported_removed(tmp_path):
    directory = stale_batch(tmp_path)
    refused = subprocess.CompletedProcess([], 1, "", "Error response from daemon: cannot remove")
    with router_client(tmp_path) as client, \
            patch("workbench.catalog.live_containers", return_value=({}, None)), \
            patch("workbench.experiment_job.live_containers", return_value=({}, None)), \
            patch("workbench.experiments.subprocess.run", return_value=refused):
        body = client.post("/api/workbench/experiments/stop", params={"job": "output/workbench/stale"}).json()
    assert body["containers_removed"] == [] and "cannot remove" in body["failed"][0]
    saved = json.loads((directory / "job.json").read_text())
    assert saved["runs"][0]["status"] == "unconfirmed" and "cannot remove" in saved["error"]
    assert saved["runs"][1]["status"] == "cancelled"  # no container of its own to remove


def test_pause_without_a_heartbeat_is_written_but_says_the_worker_may_be_gone(tmp_path):
    directory = stale_batch(tmp_path)
    with router_client(tmp_path) as client:
        response = client.post("/api/workbench/experiments/pause", params={"job": "output/workbench/stale"})
    assert response.status_code == 202
    assert response.json()["worker_alive"] is False and "use Stop" in response.json()["warning"]
    assert (directory / "pause.request").exists()  # a blocked but living worker still acts on it


def test_catalog_offers_stop_for_a_dead_worker_with_live_containers(tmp_path):
    directory = stale_batch(tmp_path)
    put(tmp_path, "output/workbench/stale/run-0001/run_config.json", {"condition": "baseline", "game_id": "g"})
    data = snapshot(tmp_path, {str((directory / "run-0001").resolve()).casefold(): "ps-agent-111111111111"})
    assert data["jobs"][0]["status"] == "unconfirmed" and data["jobs"][0]["can_stop"]
    assert next(r for r in data["runs"] if r["id"].endswith("run-0001"))["can_stop"]
    assert not snapshot(tmp_path, {})["jobs"][0]["can_stop"]


# ---------------------------------------------------------------- catalog

def test_a_nan_fitness_does_not_break_the_catalog(tmp_path):
    put(tmp_path, "output/batch/game/campaign/evolution_config.json", {"profile_settings": {"game_id": "g"}})
    put(tmp_path, "output/batch/game/campaign/lineage.json",
        '{"evaluations": [{"candidate_id": "x_1", "fitness": NaN}, {"candidate_id": "x_2", "fitness": 2}]}')
    put(tmp_path, "output/direct/run_config.json", {"condition": "baseline", "game_id": "g"})
    put(tmp_path, "output/direct/result.json", '{"status": "completed", "levels_completed": NaN}')
    with router_client(tmp_path) as client, patch("workbench.catalog.live_containers", return_value=({}, None)):
        response = client.get("/api/workbench/catalog")
    assert response.status_code == 200
    runs = {r["id"]: r for r in response.json()["runs"]}
    assert runs["output/batch/game/campaign"]["best_fitness"] == 2
    assert runs["output/direct"]["levels"] is None


def test_a_shared_snapshot_older_than_the_limit_is_rebuilt_before_it_is_served(tmp_path):
    from workbench import catalog
    catalog.remember_snapshot(tmp_path, {"runs": ["yesterday"]})
    catalog._recent[str(tmp_path)] = (time.monotonic() - catalog.RECENT_LIMIT_SECONDS - 1, {"runs": ["yesterday"]})
    assert catalog.recent_snapshot(tmp_path, 15)["runs"] == []
    catalog.remember_snapshot(tmp_path, {"runs": ["recent"]})
    assert catalog.recent_snapshot(tmp_path, 15)["runs"] == ["recent"]


def test_archiving_needs_an_existing_run(tmp_path):
    put(tmp_path, "output/direct/run_config.json", {"condition": "baseline"})
    with pytest.raises(ValueError):
        set_archived(["output/missing"], True, tmp_path)
    assert set_archived(["output/direct"], True, tmp_path) == {"output/direct"}
    # A run deleted after it was archived can still leave the archive.
    write_json(tmp_path / "output/workbench/archived.json", {"runs": ["output/direct", "output/gone"]})
    assert set_archived(["output/gone"], False, tmp_path) == {"output/direct"}
    assert not list((tmp_path / "output/workbench").glob("*.tmp"))


def test_a_continued_run_is_not_offered_for_continuation_again(tmp_path):
    put(tmp_path, "output/direct/run_config.json", {"condition": "baseline", "game_id": "g", "model": "m"})
    put(tmp_path, "output/direct/result.json", {"reason": "step_budget_exhausted", "solved": False})
    assert snapshot(tmp_path, {})["runs"][0]["can_continue"]
    put(tmp_path, "output/direct/recovery.json", {"resumed_as": "output/workbench/next/run-0001"})
    row = snapshot(tmp_path, {})["runs"][0]
    assert not row["can_continue"] and not row["resumable"]
    assert row["resumed_as"] == "output/workbench/next/run-0001"


def test_a_running_direct_run_cannot_be_continued(tmp_path):
    from workbench import runs
    run = put(tmp_path, "output/direct/run_spec.json", {"schema": SPEC_SCHEMA, "harness": "agentic", "agent": "codex",
                                                         "model": "gpt-5.6-sol", "game_id": "ps_x-v1", "options": {}}).parent
    mounts = {str(run.resolve()).casefold(): "ps-agent-0123456789ab"}
    with patch.object(runs, "live_containers", return_value=(mounts, None)), pytest.raises(runs.Conflict):
        runs.plan_resume("output/direct", tmp_path / "output/workbench/x/run-0001", tmp_path)


# ---------------------------------------------------------------- run records

def test_record_usage_counts_every_dialect_the_same_way(tmp_path):
    calls = tmp_path / "output/direct/calls"
    put(tmp_path, "output/direct/run_config.json", {"condition": "baseline"})
    put(tmp_path, "output/direct/calls/0001.json", {"method": "POST", "seconds": 1, "response": {"usage": {
        "prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 40},
        "completion_tokens_details": {"reasoning_tokens": 5}, "cost": 0.01}}})
    put(tmp_path, "output/direct/calls/0002.json", {"method": "POST", "seconds": 2, "response": {"usage": {
        "input_tokens": 200, "output_tokens": 30, "input_tokens_details": {"cached_tokens": 50},
        "output_tokens_details": {"reasoning_tokens": 10}}}})
    put(tmp_path, "output/direct/calls/0003.json", {"method": "POST", "seconds": 3, "response": {"usage": {
        "input_tokens": 10, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 20, "output_tokens": 40}}})
    put(tmp_path, "output/direct/calls/0004.json", {"method": "GET", "seconds": 9})
    with router_client(tmp_path) as client:
        for _ in range(2):  # the second answer comes from the per-file cache
            usage = client.get("/api/workbench/record/usage", params={"run": "output/direct"}).json()
            assert {k: usage[k] for k in ("calls", "input", "output", "reasoning", "cached", "priced_calls")} == {
                "calls": 3, "input": 630, "output": 90, "reasoning": 15, "cached": 390, "priced_calls": 1}
            assert usage["model_seconds"] == 6 and usage["cost_usd"] == pytest.approx(0.01)
    assert calls.is_dir()


def test_harness2_levels_skip_unreadable_pointers_and_links(tmp_path):
    from workbench.harness2_view import levels
    run = tmp_path / "run"
    put(run, "levels/Lx/result.json", {})
    put(run, "levels/L1/result.json", {"solved": True})
    put(run, "levels/L1/rounds/R1/rollouts/a/reused.json", {"same_as": "../../../secret"})
    put(run, "levels/L1/rounds/R1/rollouts/b/reused.json", {"same_as": "nosuchslash"})
    put(run, "levels/L1/kept/rules.md", "kept")
    rows = levels(run)
    assert [row["level"] for row in rows] == [1]
    put(run, "levels/L1/rounds/R1/rollouts/c/run_config.json", {})
    put(run, "levels/L1/rounds/R1/rollouts/d/reused.json", {"same_as": "R1/c"})
    rows = levels(run)
    # Unreadable pointers are not followed (a rollout without its own record is then not shown).
    assert [(r["label"], r["reused"]) for r in rows[0]["rounds"][0]["rollouts"]] == [("c", None), ("d", "R1/c")]
    assert rows[0]["kept_files"] == {"rules.md": "kept"}


def test_diary_export_links_cannot_break_out_of_href():
    from workbench.diary import _inline
    html = _inline('[x](https://a.example/"onmouseover="alert(1))')
    assert 'onmouseover="' not in html and "&quot;" in html


# ---------------------------------------------------------------- paper library

def addresses(*values):
    return lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (v, 443)) for v in values]


def test_paper_urls_resolving_to_private_addresses_are_refused():
    from workbench.paper_library import PaperLibrary
    for private in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "100.100.1.1", "192.168.0.10"):
        with patch("workbench.paper_library.socket.getaddrinfo", addresses("93.184.216.34", private)), \
                pytest.raises(ValueError):
            PaperLibrary._safe_remote_url("https://looks-public.example/paper.pdf")
    with patch("workbench.paper_library.socket.getaddrinfo", addresses("93.184.216.34")):
        assert PaperLibrary._safe_remote_url("https://example.org/p.pdf") == "https://example.org/p.pdf"
    with pytest.raises(ValueError):
        PaperLibrary._safe_remote_url("http://localhost/p.pdf")


def test_paper_downloads_connect_only_to_the_checked_address():
    from workbench.paper_library import _checked_connection
    # The name resolved to a public address for the URL check, then to 127.0.0.1 (DNS rebinding).
    with patch("workbench.paper_library.socket.getaddrinfo", addresses("127.0.0.1")), \
            patch("workbench.paper_library.socket.create_connection") as connect, pytest.raises(ValueError):
        _checked_connection(("rebinding.example", 443), 5)
    connect.assert_not_called()
    with patch("workbench.paper_library.socket.getaddrinfo", addresses("93.184.216.34")), \
            patch("workbench.paper_library.socket.create_connection") as connect:
        _checked_connection(("example.org", 443), 5)
    assert connect.call_args.args[0] == ("93.184.216.34", 443)


def test_paper_download_goes_through_the_checked_address(tmp_path):
    """The real opener: the name resolves to a public address, and the socket is opened to that
    address (here forwarded to a local server), never to the name resolved a second time."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from workbench.paper_library import PaperLibrary

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"%PDF-1.4 checked"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opened = []

    def connect(address, *args, **kwargs):
        opened.append(address)
        forwarded = socket.socket()  # a plain connect: getaddrinfo is faked in this test
        forwarded.settimeout(5)
        forwarded.connect(server.server_address)
        return forwarded

    try:
        with patch("workbench.paper_library.socket.getaddrinfo", addresses("93.184.216.34")), \
                patch("workbench.paper_library.socket.create_connection", side_effect=connect):
            assert PaperLibrary._download_pdf("http://papers.example/p.pdf") == b"%PDF-1.4 checked"
    finally:
        server.shutdown()
        server.server_close()
    assert opened == [("93.184.216.34", 80)]


def test_paper_redirects_are_checked_at_every_hop():
    from urllib.request import Request
    from workbench.paper_library import _CheckedRedirects
    request = Request("https://example.org/p.pdf")
    with patch("workbench.paper_library.socket.getaddrinfo", addresses("127.0.0.1")), pytest.raises(ValueError):
        _CheckedRedirects().redirect_request(request, None, 302, "Found", {}, "http://internal.example/admin")

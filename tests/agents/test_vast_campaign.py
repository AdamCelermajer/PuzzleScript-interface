import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest

from agents import launch
from agents.model_provider import VAST_BASE_URL
from workbench.runs import RunRequest, plan_matrix

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("vast_campaign", ROOT / "scripts" / "vast" / "campaign.py")
campaign = importlib.util.module_from_spec(spec)
spec.loader.exec_module(campaign)


def planned(tmp_path, **kwargs):
    rows, warnings = plan_matrix(RunRequest.model_validate(campaign.batch_request(**kwargs)), tmp_path / "job", tmp_path)
    assert warnings == []
    return rows


def test_the_batch_is_each_game_agent_driven_all_at_once(tmp_path):
    rows = planned(tmp_path)
    assert Counter((r["game_id"], r["options"]["driver"]) for r in rows) == {(game, "agent"): 1 for game in campaign.GAMES}
    assert campaign.batch_request()["parallel"] == 3
    assert {r["model"] for r in rows} == {"vast/q3.8-27b-fp8"} and {r["effort"] for r in rows} == {"xhigh"}
    assert {r["options"]["max_steps"] for r in rows} == {800}


def test_each_run_starts_and_reaches_the_tunnel_by_default(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("VAST_LLM_BASE_URL", raising=False)
    row = planned(tmp_path)[0]
    assert row["command"][:5] == ["uv", "run", "python", "-m", "agents.launch"]
    assert launch.launch([*row["command"][5:], "--dry-run"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["run_spec"]["model"] == "vast/q3.8-27b-fp8"
    assert printed["run_spec"]["options"]["max_steps"] == 800
    assert "VAST_LLM_BASE_URL" in printed["command"]  # passed on when set; the harness's default is the tunnel
    assert VAST_BASE_URL == f"http://host.docker.internal:{campaign.LOCAL_PORT}/v1"


def test_the_server_is_the_21_oct_setup_with_mtp_on_all_four_gpus():
    script = (ROOT / "scripts" / "vast" / "setup_server.sh").read_text(encoding="utf-8")
    assert script.count("vllm serve") == 1 and "CUDA_VISIBLE_DEVICES" not in script
    for flag in ('"num_speculative_tokens":2', "--tensor-parallel-size 4", "--kv-cache-dtype fp8", "--max-model-len 262144",
                 "--enable-prefix-caching", '"reasoning_effort": "xhigh"'):
        assert flag in script


def test_the_batch_has_ended_only_in_a_final_state():
    assert not campaign.job_ended({"status": "starting"}) and not campaign.job_ended({"status": "running"})
    assert all(campaign.job_ended({"status": s}) for s in ("completed", "failed", "cancelled", "paused"))


def test_ssh_prefers_the_direct_port():
    info = {"public_ipaddr": "1.2.3.4 ", "ports": {"22/tcp": [{"HostPort": "4242"}]}, "ssh_host": "proxy", "ssh_port": 1}
    assert campaign.ssh_address(info) == ("1.2.3.4", 4242)
    assert campaign.ssh_address({"ssh_host": "proxy", "ssh_port": 1}) == ("proxy", 1)
    assert campaign.ssh_address({}) is None


def test_renting_and_launching_need_an_explicit_yes(monkeypatch):
    monkeypatch.setattr(campaign, "request", lambda *a, **k: pytest.fail("the API must not be called"))
    with pytest.raises(SystemExit, match="--yes"):
        campaign.main(["rent", "123"])
    with pytest.raises(SystemExit, match="--yes"):
        campaign.main(["launch"])
    with pytest.raises(SystemExit, match="--yes"):
        campaign.main(["stop"])


def row(**fields):
    return {"game": "g", "driver": "agent", "status": "running", "done": False, "moves": 5, "error": "", **fields}


def test_a_run_is_done_only_when_won_or_out_of_moves():
    assert campaign.finished({"status": "completed", "solved": True}, 10)
    assert campaign.finished({"status": "completed", "solved": False}, 800)
    assert not campaign.finished({"status": "completed", "solved": False, "reason": "agent_idle"}, 10)
    assert not campaign.finished({"status": "error", "solved": False}, 800)
    assert not campaign.finished({}, 800)


def test_only_a_long_silence_counts_as_hung():
    assert campaign.verdict(row(), 19) == "running" and campaign.verdict(row(), 20) == "hung"
    assert campaign.verdict(row(status="failed"), 1) == "stopped"
    assert campaign.verdict(row(status="completed", done=True), 999) == "done"


def test_the_rental_ends_only_when_no_run_can_go_on():
    done = row(verdict="done")
    assert campaign.campaign_over([done], {})
    assert not campaign.campaign_over([], {})
    assert not campaign.campaign_over([done, row(verdict="running")], {})
    assert not campaign.campaign_over([done, row(verdict="stopped")], {("g", "agent"): 19})
    assert campaign.campaign_over([done, row(verdict="stopped")], {("g", "agent"): 20})


def test_nothing_is_resumed_while_a_service_is_down_or_past_the_limit(monkeypatch):
    pending = row(verdict="stopped")
    monkeypatch.setattr(campaign, "latest_rows", lambda state: ([pending], {("g", "agent"): 0}))
    monkeypatch.setattr(campaign, "resume_run", lambda *a: pytest.fail("must not resume"))
    monkeypatch.setattr(campaign, "healthy", lambda: "the model server does not answer")
    logged = []
    campaign.tend({}, logged.append)
    assert "Not resuming" in logged[0]
    monkeypatch.setattr(campaign, "healthy", lambda: "")
    monkeypatch.setattr(campaign, "load_state", lambda: {})
    monkeypatch.setattr(campaign, "latest_rows", lambda state: ([pending], {("g", "agent"): 20}))
    campaign.tend({}, logged.append)
    assert "resumed 20 times" in logged[1]


def test_destroying_needs_a_yes(monkeypatch):
    monkeypatch.setattr(campaign, "request", lambda *a, **k: pytest.fail("the API must not be called"))
    with pytest.raises(SystemExit, match="--yes"):
        campaign.main(["destroy"])


# -- billing safety, offline: a fake vast.ai API, no ssh -------------------------------------------
OFFER = {"id": 7, "dph_total": 4.0, "num_gpus": 4, "gpu_name": "RTX 5090", "reliability2": 0.99, "geolocation": "US"}


@pytest.fixture
def vast(tmp_path, monkeypatch):
    """campaign with its state in tmp_path and a fake API; `api` sets replies and records calls."""
    key = tmp_path / "key"
    key.write_text("x")
    monkeypatch.setattr(campaign, "STATE", tmp_path / "instance.json")
    monkeypatch.setattr(campaign, "ssh_key", lambda: key)
    monkeypatch.setattr(campaign.time, "sleep", lambda s: None)
    api = {"offer": dict(OFFER), "put": {"new_contract": 99}, "status": "exited", "calls": []}

    def request(method, path, body=None):
        api["calls"].append((method, path, body))
        if method == "GET" and path.startswith("bundles/"):
            return {"offers": [api["offer"]]}
        if method == "PUT" and path.startswith("asks/"):
            if isinstance(api["put"], BaseException):
                raise api["put"]
            return api["put"]
        if method == "PUT" and path.startswith("instances/"):
            return {"success": True}
        if method == "GET" and path.startswith("instances/"):
            return {"instances": {"actual_status": api["status"]}}
        raise AssertionError((method, path))

    monkeypatch.setattr(campaign, "request", request)
    api["rented"] = lambda: any(m == "PUT" and p.startswith("asks/") for m, p, _ in api["calls"])
    return api


def state():
    return json.loads(campaign.STATE.read_text(encoding="utf-8"))


def test_an_offer_above_the_price_cap_is_not_rented(vast):
    vast["offer"]["dph_total"] = 9.0
    with pytest.raises(SystemExit, match="limit"):
        campaign.main(["rent", "7", "--yes"])
    assert not vast["rented"]() and not campaign.STATE.exists()
    campaign.main(["rent", "7", "--yes", "--max-dph", "10"])
    assert state()["id"] == 99


def test_a_rent_without_an_instance_id_is_recorded_and_blocks_the_next_rent(vast):
    vast["put"] = {"success": True}
    with pytest.raises(SystemExit, match="BILLING"):
        campaign.main(["rent", "7", "--yes"])
    assert state()["id"] is None and state()["rent_response"] == {"success": True}
    vast["calls"].clear()
    with pytest.raises(SystemExit, match="not destroyed"):
        campaign.main(["rent", "7", "--yes"])
    assert not vast["rented"]()


def test_a_rent_that_times_out_is_recorded_and_blocks_the_next_rent(vast):
    vast["put"] = TimeoutError("timed out")
    with pytest.raises(SystemExit, match="BILLING"):
        campaign.main(["rent", "7", "--yes"])
    assert state()["id"] is None and "TimeoutError" in state()["rent_error"]
    with pytest.raises(SystemExit, match="not destroyed"):
        campaign.main(["rent", "7", "--yes"])


def test_a_failed_setup_stops_the_machine_and_says_so_only_when_vast_confirms(vast, monkeypatch):
    campaign.main(["rent", "7", "--yes"])
    monkeypatch.setattr(campaign, "wait_for_ssh", lambda i: ("h", 22))
    monkeypatch.setattr(campaign.subprocess, "run",
                        lambda cmd, **k: campaign.subprocess.CompletedProcess(cmd, 1 if "bash -s" in cmd[-1] else 0))
    vast["status"] = "loading"
    with pytest.raises(SystemExit, match="MAY STILL BE BILLING"):
        campaign.main(["setup"])
    assert ("PUT", "instances/99/", {"state": "stopped"}) in vast["calls"] and state()["stopped"] is False
    vast["status"] = "exited"
    with pytest.raises(SystemExit, match="only its disk bills"):
        campaign.main(["setup"])
    assert state()["stopped"] is True


def test_a_stopped_machine_set_up_again_is_never_dropped_by_a_new_rent(vast, monkeypatch):
    campaign.main(["rent", "7", "--yes"])
    monkeypatch.setattr(campaign, "wait_for_ssh", lambda i: ("h", 22))
    exit_code = {"setup": 1}
    monkeypatch.setattr(campaign.subprocess, "run", lambda cmd, **k: campaign.subprocess.CompletedProcess(
        cmd, exit_code["setup"] if "bash -s" in cmd[-1] else 0))
    with pytest.raises(SystemExit, match="only its disk bills"):
        campaign.main(["setup"])
    with pytest.raises(SystemExit, match="not destroyed"):  # stopped still bills its disk
        campaign.main(["rent", "8", "--yes"])
    exit_code["setup"] = 0  # started again on vast.ai, setup succeeds
    campaign.main(["setup"])
    assert state()["stopped"] is False and state()["id"] == 99
    vast["calls"].clear()
    with pytest.raises(SystemExit, match="not destroyed"):
        campaign.main(["rent", "8", "--yes"])
    assert not vast["rented"]() and state()["id"] == 99


def test_a_destroyed_instance_allows_the_next_rent(vast):
    campaign.save_state(id=5, destroyed=True, stopped=True)
    campaign.main(["rent", "7", "--yes"])
    assert state()["id"] == 99 and not state().get("destroyed")


@pytest.mark.parametrize("failure", [campaign.http.client.IncompleteRead(b"{"), campaign.VastError("vast.ai PUT asks/7/: 502", 502)])
def test_a_cut_off_reply_or_a_server_error_on_rent_is_recorded_as_maybe_billing(vast, failure):
    vast["put"] = failure
    with pytest.raises(SystemExit, match="BILLING"):
        campaign.main(["rent", "7", "--yes"])
    assert state()["id"] is None and state()["rent_error"]
    with pytest.raises(SystemExit, match="not destroyed"):
        campaign.main(["rent", "7", "--yes"])


def test_a_clear_refusal_of_the_rent_records_nothing(vast):
    vast["put"] = campaign.VastError("vast.ai PUT asks/7/: 400 no longer available", 400)
    with pytest.raises(SystemExit, match="400"):
        campaign.main(["rent", "7", "--yes"])
    assert not campaign.STATE.exists()


@pytest.mark.parametrize("command", [["setup"], ["stop", "--yes"], ["destroy", "--yes"], ["status"]])
def test_no_recorded_instance_id_fails_fast_without_calling_vast(vast, command):
    campaign.save_state(id=None, stopped=False)
    with pytest.raises(SystemExit, match="No instance id recorded"):
        campaign.main(command)
    assert vast["calls"] == []


def test_an_unreadable_state_file_says_so_and_blocks_renting(vast):
    campaign.STATE.write_text('{"id": 9', encoding="utf-8")
    with pytest.raises(SystemExit, match="unreadable.*cloud.vast.ai"):
        campaign.main(["rent", "7", "--yes"])
    assert not vast["rented"]()


def test_state_is_replaced_whole(vast):
    campaign.save_state(id=1, jobs=["a"])
    campaign.save_state(stopped=True)
    assert state() == {"id": 1, "jobs": ["a"], "stopped": True}
    assert sorted(p.name for p in campaign.STATE.parent.iterdir()) == ["instance.json", "key"]  # no temp file left


def test_the_watcher_ends_the_rental_through_a_corrupt_state_file_and_odd_errors(vast, monkeypatch, capsys):
    campaign.save_state(id=99, jobs=[])

    def bad_round(state, log):
        campaign.STATE.write_text("{half", encoding="utf-8")  # a writer died mid-file
        raise ValueError("bad round")

    monkeypatch.setattr(campaign, "tend", bad_round)
    failures = [ValueError("not JSON"), KeyError("instances")]
    seen = []

    def destroy(state, log):
        seen.append(state["id"])
        if failures:
            raise failures.pop(0)
        return True

    monkeypatch.setattr(campaign, "destroy_machine", destroy)
    campaign.main(["watch", "--max-hours", "0"])
    out = capsys.readouterr().out
    assert seen == [99, 99, 99] and "The rental has ended" in out and "Using the last good state" in out


def test_the_watcher_says_loudly_when_it_cannot_end_the_rental(vast, monkeypatch, capsys):
    campaign.save_state(id=99, jobs=[])
    monkeypatch.setattr(campaign, "tend", lambda state, log: None)
    monkeypatch.setattr(campaign, "latest_rows", lambda state: ([], {}))

    def destroy(state, log):
        raise ValueError("vast.ai sent HTML")

    monkeypatch.setattr(campaign, "destroy_machine", destroy)
    campaign.main(["watch", "--max-hours", "0"])
    out = capsys.readouterr().out
    assert out.count("Destroy attempt") == campaign.DESTROY_ATTEMPTS and "IT IS STILL BILLING" in out

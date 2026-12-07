"""The rented Qwen server (scripts/qwen_server): the same vLLM flags as the 3 Dec Modal server, safe rents on vast.ai,
and the keeper that holds the tunnel and brings a spot machine back. Nothing here rents or calls a provider."""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "scripts" / "qwen_server"


def load(name: str):
    sys.path.insert(0, str(FOLDER))
    sys.path.insert(0, str(ROOT / "scripts" / "vast"))
    spec = importlib.util.spec_from_file_location(name, FOLDER / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


common = load("common")
vast_server = load("vast_server")
nebius_server = load("nebius_server")


@pytest.fixture(autouse=True)
def records(tmp_path, monkeypatch):
    for module in (common, vast_server.common, nebius_server.common):
        monkeypatch.setattr(module, "STATES", tmp_path / "states")
        monkeypatch.setattr(module, "LOGS", tmp_path / "states" / "logs")
        monkeypatch.setattr(module, "LOCAL", tmp_path / "local")
    return tmp_path


def test_the_server_has_the_modal_servers_flags_word_for_word():
    modal = (ROOT / "scripts" / "modal" / "vllm_qwen.py").read_text(encoding="utf-8")
    block = modal[modal.index("COMMAND = ["):modal.index("]\n", modal.index("COMMAND = ["))]
    words = re.findall(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'', block)
    words = [a or b for a, b in words][2:]  # after "vllm", "serve"
    serve = (FOLDER / "serve.sh").read_text(encoding="utf-8")
    args = serve[serve.index("ARGS=("):serve.index(")\nif")]
    for index, word in enumerate(words):
        # this machine listens on 127.0.0.1:18000 and serves as many runs at once as its GPU memory holds
        if not word.startswith("--") or word in ("--host", "--port", "--max-num-seqs"):
            continue
        value = words[index + 1] if index + 1 < len(words) and not words[index + 1].startswith("--") else None
        expected = word if value is None else f"{word} {value if value[0] != '{' else repr(value)}"
        assert expected.replace('"', "'") in args.replace('"', "'"), expected
    assert "--served-model-name q3.8-27b-fp8 --host 127.0.0.1" in args
    assert '--max-num-seqs "$seqs"' in args
    assert "--tensor-parallel-size" not in args  # added only on a machine with several GPUs


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
def test_the_runs_at_once_follow_the_gpu_memory():
    serve = (FOLDER / "serve.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
    function = serve[serve.index("runs_at_once() {"):serve.index("\n}\n", serve.index("runs_at_once() {")) + 3]
    # H100, H100 NVL, 4x RTX 5090, H200, B200. The script goes in on stdin as bytes: on Windows, arguments lose their
    # quotes and text-mode pipes add CRs.
    for memory_mib, runs in ((81559, 6), (95830, 8), (130428, 8), (143771, 12), (183359, 12)):
        done = subprocess.run(["bash", "-s"], input=f"{function}runs_at_once {memory_mib}\n".encode(),
                              capture_output=True, check=True)
        assert (done.stdout.decode().strip(), done.stderr) == (str(runs), b""), memory_mib


OFFER = {"id": 7, "num_gpus": 1, "gpu_name": "RTX PRO 6000 S", "dph_total": 1.40, "min_bid": 0.45, "geolocation": "CZ"}


def rent(monkeypatch, *argv):
    calls = []

    def request(method, path, body=None):
        calls.append((method, path, body))
        return {"new_contract": 99}

    monkeypatch.setattr(vast_server, "matching_offers", lambda *a, **k: [OFFER])
    monkeypatch.setattr(vast_server.vast, "request", request)
    monkeypatch.setattr(vast_server.vast, "ssh_key", lambda: FOLDER / "serve.sh")  # any existing file
    monkeypatch.setattr(vast_server.common, "wait_for_ssh", lambda *a, **k: ("1.2.3.4", 2222))
    monkeypatch.setattr(vast_server.common, "install_and_serve", lambda state, env: None)
    monkeypatch.setattr(vast_server.common, "start_keeper", lambda *a, **k: True)
    monkeypatch.setattr(vast_server.common, "endpoint_warning", lambda: None)
    vast_server.main(["up", "7", *argv])
    return calls


@pytest.mark.parametrize("argv, refusal", [
    ([], "Add --yes"),
    (["--spot", "--yes"], "--spot needs --bid"),
    (["--spot", "--bid", "0.30", "--yes"], "below the lowest bid"),
    (["--max-dph", "1.0", "--yes"], "not within the $1.00/h limit"),
])
def test_a_rent_is_refused_before_any_request(monkeypatch, argv, refusal):
    with pytest.raises(SystemExit, match=re.escape(refusal)):
        assert rent(monkeypatch, *argv) == []


def test_a_spot_rent_bids_and_restarts_the_server_at_each_start(monkeypatch):
    calls = rent(monkeypatch, "--spot", "--bid", "0.50", "--yes")
    method, path, body = calls[0]
    assert (method, path) == ("PUT", "asks/7/") and body["price"] == 0.50 and body["image"] == vast_server.IMAGE
    assert "serve.sh" in body["onstart"] and len(body["onstart"]) < 4048  # vast.ai's limit
    state = common.load("vast")
    assert (state["id"], state["spot"], state["dph"], state["host"], state["port"]) == (99, True, 0.50, "1.2.3.4", 2222)
    with pytest.raises(SystemExit, match="not destroyed"):  # one machine at a time
        rent(monkeypatch, "--yes")


def test_an_on_demand_rent_pays_the_offers_price(monkeypatch):
    calls = rent(monkeypatch, "--yes")
    assert "price" not in calls[0][2] and common.load("vast")["dph"] == 1.40


def test_the_keeper_follows_the_machine_and_leaves_a_hand_stopped_one_alone(monkeypatch):
    common.save("vast", provider="vast", id=1, key="k", user="root", host="old", port=1, stopped=True)
    looked, tunnels = [], []

    def revive(state):
        looked.append(state["id"])
        return ("5.6.7.8", 4242)

    def run(command, **_):
        tunnels.append(command)
        common.save("vast", destroyed=True)  # the rental ends while the tunnel is up

    def sleep(_seconds):
        if common.load("vast").get("stopped"):
            common.save("vast", stopped=False)  # started again by hand

    monkeypatch.setattr(common.subprocess, "run", run)
    monkeypatch.setattr(common.time, "sleep", sleep)
    common.keeper_loop("vast", revive)
    assert looked == [1]  # not while stopped by hand
    assert common.load("vast")["host"] == "5.6.7.8" and tunnels[0][-1] == "root@5.6.7.8"
    assert "127.0.0.1:18100:127.0.0.1:18000" in tunnels[0]


def test_the_keeper_survives_a_provider_error(monkeypatch):
    common.save("vast", provider="vast", id=1, key="k", user="root", stopped=False)
    looks = []

    def revive(state):
        looks.append(1)
        if len(looks) == 1:
            raise vast_server.vast.VastError("vast.ai GET instances/1/: 502", 502)  # a SystemExit subclass
        common.save("vast", destroyed=True)
        return None

    monkeypatch.setattr(common.time, "sleep", lambda _s: None)
    common.keeper_loop("vast", revive)
    assert len(looks) == 2  # it looked again instead of exiting


def test_a_preempted_nebius_vm_is_started_again_at_most_every_five_minutes(monkeypatch):
    calls = []
    info = {"status": {"state": "STOPPED", "network_interfaces": [{"public_ip_address": {"address": "9.9.9.9/32"}}]}}

    def cli(*args, **_):
        calls.append(args[:3])
        return info if args[2] == "get" else ""

    monkeypatch.setattr(nebius_server, "cli", cli)
    common.save("nebius", provider="nebius", id="vm1", stopped=False)
    assert nebius_server.revive(common.load("nebius")) is None
    assert nebius_server.revive(common.load("nebius")) is None  # tried a moment ago: not again yet
    assert [c for c in calls if c[2] == "start"] == [("compute", "instance", "start")]
    common.save("nebius", stopped=True)
    nebius_server.revive(common.load("nebius"))  # stopped by hand: left alone
    assert len([c for c in calls if c[2] == "start"]) == 1
    info["status"]["state"] = "RUNNING"
    assert nebius_server.revive(common.load("nebius")) == ("9.9.9.9", 22)


def test_a_nebius_spot_vm_is_capped_by_its_pricing_policy():
    plain = nebius_server.create_args("q", "gpu-h100-sxm", "1gpu-16vcpu-200gb", "s", None, "p")
    spot = nebius_server.create_args("q", "gpu-h100-sxm", "1gpu-16vcpu-200gb", "s", "policy", "p")
    assert "--preemptible-on-preemption" not in plain and "--follows-spot-price" not in spot
    assert spot[spot.index("--spot-pricing-policy-id") + 1] == "policy"
    assert spot[spot.index("--recovery-policy") + 1] == "fail"
    data = spot[spot.index("--cloud-init-user-data") + 1]
    assert data.startswith("#cloud-config\n") and "name: qwen" in data
    assert json.loads(spot[spot.index("--network-interfaces") + 1])[0]["subnet_id"] == "s"


def test_runs_are_warned_when_the_env_file_points_elsewhere(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "ROOT", tmp_path)
    (tmp_path / ".env").write_text("VAST_LLM_BASE_URL=https://someone.modal.run/v1\n", encoding="utf-8")
    assert "not http://host.docker.internal:18100/v1" in common.endpoint_warning()
    assert "modal" not in common.endpoint_warning()  # the address is not printed
    (tmp_path / ".env").write_text("VAST_LLM_BASE_URL=http://host.docker.internal:18100/v1\n", encoding="utf-8")
    assert common.endpoint_warning() is None

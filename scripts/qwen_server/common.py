"""What the vast.ai and Nebius tools share: the machine's record, SSH, the server script (serve.sh) and the keeper.

The keeper is a detached process on this PC. It holds the tunnel from localhost:18100 (where ``vast/`` models are
reached: VAST_LLM_BASE_URL unset or http://host.docker.internal:18100/v1) to the server, and when a spot machine is
taken away it brings the machine back (or waits for the provider to) and reconnects. Meanwhile each run's model call
waits (agents/control.py ``max_outage_minutes``, default 60); a run that gave up goes on with
``agents.control resume``. A machine stopped by hand (``stop --yes``) is left stopped.
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
STATES = ROOT / "output" / "qwen_server"
LOGS = STATES / "logs"
LOCAL = ROOT / "_local" / "qwen_server"  # gitignored: per-machine SSH host keys
SERVE = Path(__file__).with_name("serve.sh")
SERVED = "q3.8-27b-fp8"
API_KEY = "unused"  # the server's --api-key, as on Modal; the agents send it
LOCAL_PORT = 18100  # the opencode agent's default for vast/ models
REMOTE_PORT = 18000
TUNNEL_URL = f"http://host.docker.internal:{LOCAL_PORT}/v1"
SETUP_HOURS = 2  # a longer setup (a stalled download) stops the machine
DETACHED = 0x00000008 | 0x00000200 | 0x01000000  # DETACHED_PROCESS, NEW_PROCESS_GROUP, BREAKAWAY_FROM_JOB


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hours_since(stamp: str | None) -> float:
    return (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() / 3600 if stamp else 0.0


# -- the record: output/qwen_server/<provider>.json, one machine per provider ---------------------------------------
def record_path(provider: str) -> Path:
    return STATES / f"{provider}.json"


def load(provider: str) -> dict:
    path = record_path(provider)
    if not path.is_file():
        return {}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{path} is unreadable ({type(exc).__name__}: {exc}). Check the provider's console for a "
                         "machine before deleting or fixing the file") from None
    return state if isinstance(state, dict) else {}


def save(provider: str, /, **fields) -> dict:  # positional: records have a "provider" field
    """Read, update, then replace the file in one step, so a reader never sees it half-written."""
    state = load(provider)
    state.update(fields)
    path = record_path(provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(temporary, path)
            break
        except PermissionError:  # Windows: another process is reading it this instant
            if attempt == 19:
                raise
            time.sleep(0.1)
    return state


def new_record(provider: str, /, **fields) -> dict:
    """The record of a new machine; refused while another machine of this provider is recorded and not destroyed."""
    state = load(provider)
    if state and not state.get("destroyed"):
        raise SystemExit(f"{record_path(provider)} records a machine that is not destroyed ({state.get('id')}): run "
                         "down --yes first, or delete the file once the provider's console shows nothing of it is left")
    record_path(provider).unlink(missing_ok=True)
    return save(provider, **fields)


def require_yes(yes: bool, what: str) -> None:
    if not yes:
        raise SystemExit(f"{what} Add --yes to go.")


# -- SSH ------------------------------------------------------------------------------------------------------------
def ssh_options(state: dict) -> list[str]:
    LOCAL.mkdir(parents=True, exist_ok=True)
    known = LOCAL / f"known_hosts-{state.get('provider')}-{state.get('id')}"  # rented addresses are reused by others
    return ["-i", str(state["key"]), "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={known}",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3", "-p", str(state["port"])]


def target(state: dict) -> str:
    return f"{state['user']}@{state['host']}"


def ssh(state: dict, command: str, timeout: float = 45, data: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", *ssh_options(state), target(state), command], input=data, capture_output=True,
                          timeout=timeout)


def remote(state: dict, command: str) -> str:
    """Best effort: a slow or gone machine must not stop the caller."""
    try:
        done = ssh(state, command)
        return (done.stdout.decode(errors="replace").strip() or done.stderr.decode(errors="replace").strip()[:200])
    except (OSError, subprocess.SubprocessError) as exc:
        return f"unreachable: {exc}"


def wait_for_ssh(address: Callable[[], tuple[str, int] | None], state: dict, minutes: int = 30) -> tuple[str, int]:
    """The machine's address once it accepts SSH; SystemExit after ``minutes`` (the caller then stops it)."""
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        try:
            found = address()
        # a failed poll must not end the wait; the providers' API errors are SystemExit subclasses
        except (OSError, ValueError, subprocess.SubprocessError, SystemExit) as exc:
            print(f"could not read the machine: {exc}", flush=True)
            found = None
        if found:
            try:
                if ssh({**state, "host": found[0], "port": found[1]}, "true", timeout=30).returncode == 0:
                    return found
            except subprocess.SubprocessError:
                pass
        print("waiting for the machine to accept SSH...", flush=True)
        time.sleep(15)
    raise SystemExit(f"The machine did not accept SSH in {minutes} min")


def install_and_serve(state: dict, env: dict[str, str]) -> str | None:
    """Copies serve.sh to the machine (with LF line ends) and runs it; None once the server answers, else what failed.
    The script's output streams here."""
    path = state["serve_path"]
    folder = path.rsplit("/", 1)[0]
    script = SERVE.read_bytes().replace(b"\r\n", b"\n")
    sudo = "" if state["user"] == "root" else "sudo "
    try:
        copied = ssh(state, f"{sudo}mkdir -p {folder} && {sudo}tee {path} >/dev/null && {sudo}chmod +x {path}",
                     timeout=120, data=script)
        if copied.returncode != 0:
            return f"copying serve.sh failed: {copied.stderr.decode(errors='replace')[:300]}"
        assignments = " ".join(f"{name}={shlex.quote(value)}" for name, value in env.items())
        done = subprocess.run(["ssh", *ssh_options(state), target(state), f"{sudo}env {assignments} bash {path}"],
                              timeout=SETUP_HOURS * 3600)
    except subprocess.TimeoutExpired as exc:
        return f"a step took longer than {exc.timeout / 60:.0f} min"
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    return None if done.returncode == 0 else f"serve.sh exited with {done.returncode}"


# -- this PC's end: the tunnel, the keeper and the endpoint the runs use ---------------------------------------------
def server_answers(timeout: float = 5) -> bool:
    call = urllib.request.Request(f"http://127.0.0.1:{LOCAL_PORT}/v1/models",
                                  headers={"Authorization": f"Bearer {API_KEY}"})
    try:
        with urllib.request.urlopen(call, timeout=timeout) as response:
            return SERVED in response.read().decode(errors="replace")
    except OSError:
        return False


def port_in_use() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", LOCAL_PORT), timeout=1):
            return True
    except OSError:
        return False


def pid_alive(pid) -> bool:
    if not pid:
        return False
    done = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
    return str(pid) in done.stdout


def log_line(provider: str, text: str) -> None:
    print(f"{utc_now()} {text}", flush=True)


def keeper_loop(provider: str, revive: Callable[[dict], tuple[str, int] | None]) -> None:
    """Runs detached until the machine is destroyed. ``revive`` returns the machine's SSH address when it runs; for a
    spot machine that was taken away it starts it again or waits for the provider to (None meanwhile)."""
    log_line(provider, "keeper started")
    while True:
        state = load(provider)
        if not state or state.get("destroyed"):
            log_line(provider, "machine destroyed: keeper ends")
            return
        if state.get("stopped"):  # stopped by hand: left as it is
            time.sleep(30)
            continue
        try:
            address = revive(state)
        # one failed look at the provider must not end the keeper (its API errors are SystemExit subclasses)
        except (Exception, SystemExit) as exc:  # noqa: BLE001
            log_line(provider, f"could not read the machine: {type(exc).__name__}: {exc}")
            address = None
        if not address:
            time.sleep(60)
            continue
        if list(address) != [state.get("host"), state.get("port")]:
            state = save(provider, host=address[0], port=address[1])
            log_line(provider, f"machine at {address[0]}:{address[1]}")
        log_line(provider, f"tunnel localhost:{LOCAL_PORT} -> {state['host']}: connecting")
        subprocess.run(["ssh", *ssh_options(state), "-N", "-L", f"127.0.0.1:{LOCAL_PORT}:127.0.0.1:{REMOTE_PORT}",
                        "-o", "ExitOnForwardFailure=yes", target(state)], stdin=subprocess.DEVNULL)
        log_line(provider, "tunnel: disconnected")
        time.sleep(5)


def start_keeper(provider: str, script: Path, wait_minutes: float = 2) -> bool:
    """Starts the keeper (once) and waits for the server at localhost:18100; True when it answers."""
    state = load(provider)
    if pid_alive(state.get("keeper")):
        return server_answers() or wait_for_local(wait_minutes)
    if port_in_use():
        raise SystemExit(f"localhost:{LOCAL_PORT} is already taken (another machine's keeper, the campaign's tunnel or "
                         "scripts/vast-tunnel.ps1): stop it first, then run this again")
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / f"{provider}-keeper.log").open("a", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, str(script), "keep"], cwd=ROOT, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, creationflags=DETACHED if os.name == "nt" else 0)
    save(provider, keeper=process.pid)
    return wait_for_local(wait_minutes)


def wait_for_local(minutes: float) -> bool:
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        if server_answers():
            return True
        time.sleep(3)
    return False


def stop_keeper(provider: str) -> None:
    pid = load(provider).get("keeper")
    if pid and pid_alive(pid):
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)  # with its ssh


def keeper_tail(provider: str, lines: int = 1) -> str:
    log = LOGS / f"{provider}-keeper.log"
    if not log.is_file():
        return "no keeper log"
    return " | ".join(log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-lines:])


def endpoint_warning() -> str | None:
    """Runs reach vast/ models at VAST_LLM_BASE_URL (.env), default the tunnel; another value misses this server."""
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines() if (ROOT / ".env").is_file() else []:
        if line.startswith("VAST_LLM_BASE_URL="):
            value = line.split("=", 1)[1].strip().strip('"').rstrip("/")
            if value and value != TUNNEL_URL:
                return (f"VAST_LLM_BASE_URL in .env is not {TUNNEL_URL}: runs will not reach this server until it is "
                        "set to that or removed")
    return None

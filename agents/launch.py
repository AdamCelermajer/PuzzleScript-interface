"""Host-side launcher: one plain Docker container per run (revamp contract section 3).

    uv run python -m agents.launch --harness agentic --driver agent --agent claude-code \\
        --model claude-haiku-5-5 --effort low --game-id ps_modality-v1 \\
        --backend-url http://host.docker.internal:8000 --output-dir DIR --max-steps 3
    uv run python -m agents.launch login antigravity
    uv run python -m agents.launch check [--agent A] [--deep]

The harness (``harnesses/registry.py``) decides what runs and which options it
takes; the agent (``agents/registry.py``) is the coding CLI that runs it.

The container gets the staged controller code read-only at /controller (no games,
no .env, no outputs), the output directory at /results, and only the chosen
agent's credentials. It runs as the non-root user ``agent`` with all capabilities
dropped and normal network access. The launcher writes ``run_spec.json`` and
``launcher.json`` (container name) into the output directory and removes its own
container on exit (also on SIGTERM, Ctrl+C and, on Windows, Ctrl+Break). A hard kill of the
launcher cannot run that cleanup: every container it starts carries the labels
``puzzlescript-agents=1`` and ``puzzlescript-agents.launcher-pid=<pid>``, so an orphan is found with
``docker ps -a --filter label=puzzlescript-agents`` (and its name is in ``launcher.json``).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harnesses.base import Harness
from harnesses.registry import HARNESS_IDS, SPEC_SCHEMA, get_harness
from agents.base import EFFORTS, AgentError
from agents.model_provider import API_PROVIDERS
from agents.registry import (AGY_VOLUME, API_AGENTS, AGENT_IDS, IMAGE, OPENCODE_AGENTS, ROOT,
                                codex_auth_path, credentials_for, docker_object_exists, env_values, list_agents,
                                resolve_model_for)

DEFAULT_ROOT = ROOT / "output"
# Provider variables that may be unset (the vast.ai endpoint URL).
ENV_DEFAULTS = {details["env_key"]: details["default"] for details in API_PROVIDERS.values() if details.get("default")}
CONTROLLER_TREES = ("game", "harnesses", "agents")
SKIPPED_PARTS = {"output", "outputs", "__pycache__", ".venv", "tests", "games", "docker",
                 "node_modules", "codex_request_capture"}
SUFFIXES = {".py", ".md", ".txt", ".toml"}
CONTAINER_GEMINI = "/home/agent/.gemini"
LOGIN_MARKER = ".puzzlescript-login-ok"
# Every container the launcher starts carries this label (and the launcher's pid), so one orphaned by a
# hard kill of the launcher can be found: docker ps -a --filter label=puzzlescript-agents
CONTAINER_LABEL = "puzzlescript-agents"
# Default: print mode (verified to show the sign-in URL and read a pasted code, but
# agy gives it only 60 s). --tui runs the interactive CLI instead (no such timeout;
# quit it with /quit). Afterwards a probe verifies the login and marks the volume.
LOGIN_PRINT = "agy -p 'Reply with the single word READY.' --model gemini-3.8-flash-low --output-format text"


def login_script(tui: bool = False) -> str:
    return (f"mkdir -p ~/.gemini/xdg-antigravity && cd /tmp && {'agy' if tui else LOGIN_PRINT}; "
            f"rm -f ~/.gemini/{LOGIN_MARKER}; "
            f"if timeout 60 agy models </dev/null 2>&1 | grep -v 'TLS handshake' | grep -qi gemini; then "
            f"touch ~/.gemini/{LOGIN_MARKER} && echo 'Antigravity login verified.'; "
            f"else echo 'Antigravity login NOT verified: run login again.'; exit 1; fi")


def stage_controller(destination: Path, root: Path = ROOT) -> None:
    """Copy controller source only: no games, .env, outputs, histories or credentials."""
    files = []
    for tree in CONTROLLER_TREES:
        files += [path for path in (root / tree).rglob("*") if path.is_file()]
    for source in files:
        relative = source.relative_to(root)
        if any(part in SKIPPED_PARTS for part in relative.parts) or source.suffix not in SUFFIXES:
            continue
        if source.name.startswith(".env"):
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def container_backend_url(url: str) -> str:
    """localhost inside the container is the container: point it at the host instead."""
    parts = urlsplit(url)
    if parts.hostname in {"localhost", "127.0.0.1", "0.0.0.0"}:
        netloc = "host.docker.internal" + (f":{parts.port}" if parts.port else "")
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return url


def run_spec(options: argparse.Namespace, harness: Harness) -> dict[str, Any]:
    given = {option.name: getattr(options, option.name, None) for option in harness.options}
    continue_from = getattr(options, "continue_from", "")
    return {
        "schema": SPEC_SCHEMA, "harness": harness.id, "options": harness.check_options(given),
        "agent": options.agent, "model": options.model, "effort": options.effort,
        "optimizer_model": (options.optimizer_model or options.model) if harness.optimizer else None,
        "optimizer_effort": (options.optimizer_effort or options.effort) if harness.optimizer else None,
        "game_id": options.game_id, "backend_url": options.backend_url, "provider": options.provider or "",
        "max_wall_seconds": int(options.max_wall_seconds),
        "continued_from": str(Path(continue_from).resolve()) if continue_from else None,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def validate(options: argparse.Namespace, harness: Harness) -> None:
    models = [options.model] + ([options.optimizer_model] if harness.optimizer and options.optimizer_model else [])
    for model in models:
        provider, _ = resolve_model_for(options.agent, model)
        if options.provider and provider not in {"openrouter", "nanogpt"}:
            raise AgentError("--provider pins an upstream host; it needs openrouter/... or nanogpt/... models")
        if options.provider and provider == "nanogpt" and options.agent not in OPENCODE_AGENTS:
            raise AgentError("--provider pins a NanoGPT host with the opencode agent only")
    if options.provider and options.agent not in API_AGENTS:
        raise AgentError("--provider applies to the opencode, bare and lean-loop agents only")
    if options.max_wall_seconds < 0:
        raise AgentError("--max-wall-seconds must be >= 0 (0 = unlimited)")


def stage_credentials(agent: str, models: list[str], credentials: Path,
                      env: dict[str, str] | None = None) -> tuple[list[str], dict[str, str]]:
    """Docker options and child-process env for the chosen agent's credentials only.

    Secrets are passed as ``--env NAME`` (value from the launcher's environment), so
    they never appear in the command line or launcher.json.
    """
    values = env if env is not None else env_values()
    options: list[str] = []
    child_env: dict[str, str] = {}
    for need in credentials_for(agent, models):
        if need == "codex-auth":
            source = codex_auth_path()
            payload = json.loads(source.read_text(encoding="utf-8")) if source.is_file() else {}
            if not payload.get("tokens"):
                raise AgentError(f"codex needs a ChatGPT login in {source} (run `codex login`)")
            shutil.copyfile(source, credentials / "auth.json")
            options += ["--mount", f"type=bind,src={credentials},dst=/credentials,readonly"]
        elif need == "agy-volume":
            # Never let `docker run` silently create an empty (logged-out) volume.
            if docker_object_exists("volume", AGY_VOLUME) is False:
                raise AgentError(f"antigravity needs the {AGY_VOLUME} volume: run "
                                   "`uv run python -m agents.launch login antigravity` first")
            options += ["--mount", f"type=volume,src={AGY_VOLUME},dst={CONTAINER_GEMINI}"]
        else:
            value = values.get(need) or ENV_DEFAULTS.get(need, "")
            if not value:
                raise AgentError(f"{agent} needs {need} in .env or the environment")
            child_env[need] = value
            options += ["--env", need]
    return options, child_env


def docker_command(name: str, controller: Path, output: Path, extra: list[str], arguments: list[str], *,
                   memory: str = "4g", cpus: str = "2", interactive: bool = False) -> list[str]:
    command = ["docker", "run", "--name", name, "--rm", "--init",
               "--label", f"{CONTAINER_LABEL}=1", "--label", f"{CONTAINER_LABEL}.launcher-pid={os.getpid()}",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--memory", memory, "--cpus", cpus, "--pids-limit", "1024",
               "--tmpfs", "/tmp:rw,exec,nosuid,size=1g",
               "--add-host", "host.docker.internal:host-gateway", "--env", "HARNESS_CONTAINER=1"]
    if interactive:
        command.append("-it")
    if controller is not None:
        command += ["--mount", f"type=bind,src={controller},dst=/controller,readonly"]
    if output is not None:
        command += ["--mount", f"type=bind,src={output},dst=/results"]
    return command + extra + [IMAGE, *arguments]


def _remove(name: str) -> None:
    # Exact launcher-owned name, never a sweep over other containers.
    subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


def _run_owned(command: list[str], name: str, env: dict[str, str] | None = None) -> int:
    def stop(signum, frame):  # make SIGTERM (and Windows' Ctrl+Break) run the finally block
        raise SystemExit(128 + signum)

    signals = [signal.SIGTERM] + ([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])
    previous = {number: signal.signal(number, stop) for number in signals}
    try:
        return subprocess.run(command, cwd=ROOT, env={**os.environ, **(env or {})}).returncode
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        _remove(name)


def build_parser(harness: Harness | None = None) -> argparse.ArgumentParser:
    """The common flags; with a harness also its own options, optimizer and restart flags."""
    parser = argparse.ArgumentParser(prog="python -m agents.launch", description=__doc__.split("\n\n")[0])
    parser.add_argument("--harness", required=True, choices=HARNESS_IDS)
    parser.add_argument("--agent", required=True, choices=AGENT_IDS)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True, choices=EFFORTS)
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--max-wall-seconds", type=int, default=0, help="0 = unlimited")
    parser.add_argument("--provider", default="",
                        help="Upstream host pin: OpenRouter (opencode, opencode-lean, bare, lean-loop) "
                             "or NanoGPT (opencode, opencode-lean)")
    parser.add_argument("--memory", default="4g")
    parser.add_argument("--cpus", default="2")
    parser.add_argument("--dry-run", action="store_true", help="print the docker command and exit")
    if harness is None:
        return parser
    group = parser.add_argument_group(f"{harness.id} options")
    for option in harness.options:
        if option.kind == "bool":
            group.add_argument(option.flag, action="store_true", default=None, help=option.help)
        else:
            group.add_argument(option.flag, type=int if option.kind == "int" else str, default=None,
                               choices=option.choices or None, help=f"{option.help} (default {option.default})")
    if harness.optimizer:
        group.add_argument("--optimizer-model", default="", help="default: --model")
        group.add_argument("--optimizer-effort", default="", choices=("",) + EFFORTS, help="default: --effort")
    if harness.restart == "resume":
        group.add_argument("--resume", action="store_true", help="continue the run saved in --output-dir")
    else:
        group.add_argument("--continue-from", default="", help="replay a finished PARENT_DIR into a new --output-dir")
    return parser


def launch(argv: list[str]) -> int:
    chooser = argparse.ArgumentParser(add_help=False)
    chooser.add_argument("--harness", choices=HARNESS_IDS)
    chosen = chooser.parse_known_args(argv)[0].harness
    parser = build_parser(get_harness(chosen) if chosen else None)
    options = parser.parse_args(argv)
    harness = get_harness(options.harness)
    options.backend_url = container_backend_url(options.backend_url)
    try:
        validate(options, harness)
        spec = run_spec(options, harness)
    except (AgentError, ValueError) as exc:
        parser.error(str(exc))
    resume = getattr(options, "resume", False)
    continue_from = getattr(options, "continue_from", "")
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:6]
    output = Path(options.output_dir or DEFAULT_ROOT / harness.id / f"{run_id}-{options.game_id}").resolve()
    try:
        if resume:
            harness.check_restart(spec, output)
        elif output.exists() and any(path.name != "steer" for path in output.iterdir()):  # steer: a message waiting
            raise ValueError("The output directory already holds a run; use a new --output-dir"
                             + (" (or --resume)" if harness.restart == "resume" else ""))
        if continue_from:
            parent = Path(continue_from).resolve()
            if parent == output:
                raise ValueError("--continue-from needs a parent directory different from --output-dir")
            harness.check_restart(spec, parent)
    except ValueError as exc:
        parser.error(str(exc))
    name = "ps-agent-" + uuid4().hex[:12]
    entry_args = ["-m", "agents.entry", "--spec", "/results/run_spec.json"] + (["--resume"] if resume else [])
    models = [spec["model"]] + ([spec["optimizer_model"]] if harness.optimizer else [])
    with tempfile.TemporaryDirectory(prefix="ps-controller-") as controller, \
            tempfile.TemporaryDirectory(prefix="ps-credentials-") as credentials:
        extra, child_env = stage_credentials(options.agent, models, Path(credentials))
        if continue_from:
            extra += ["--mount", f"type=bind,src={Path(continue_from).resolve()},dst=/parent,readonly"]
        command = docker_command(name, Path(controller), output, extra, entry_args,
                                 memory=options.memory, cpus=options.cpus)
        if options.dry_run:
            print(json.dumps({"command": command, "run_spec": spec}, indent=2))
            return 0
        output.mkdir(parents=True, exist_ok=True)
        if resume and (output / "run_spec.json").is_file():
            previous = json.loads((output / "run_spec.json").read_text(encoding="utf-8"))
            spec["created_at"] = previous.get("created_at", spec["created_at"])
            spec["resumed_at"] = previous.get("resumed_at", []) + [datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")]
        (output / "run_spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
        (output / "launcher.json").write_text(json.dumps({
            "container": name, "image": IMAGE, "launcher": "harnesses", "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "command": command,
        }, indent=2), encoding="utf-8")
        stage_controller(Path(controller))
        if harness.prepare:
            harness.prepare(spec, output)
        print(f"[agents.launch] {harness.id} {options.agent} {options.model} -> {output} (container {name})",
              flush=True)
        return _run_owned(command, name, child_env)


def login(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.launch login")
    parser.add_argument("agent", choices=["antigravity"])
    parser.add_argument("--tui", action="store_true", help="interactive agy instead of print mode (no 60 s limit)")
    options = parser.parse_args(argv)
    print(f"Signing Antigravity into the Docker volume {AGY_VOLUME}.\n"
          "agy prints a Google sign-in URL: open it in a browser, approve, and paste the code back here"
          + (" (then type /quit)." if options.tui else " within 60 seconds (or rerun with --tui)."),
          flush=True)
    name = "ps-agy-login-" + uuid4().hex[:8]
    command = docker_command(name, None, None, ["--mount", f"type=volume,src={AGY_VOLUME},dst={CONTAINER_GEMINI}",
                                                "--entrypoint", "bash"],
                             ["-lc", login_script(options.tui)], interactive=True)
    return _run_owned(command, name)


def check(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.launch check")
    parser.add_argument("--agent", choices=AGENT_IDS)
    parser.add_argument("--deep", action="store_true", help="also probe the agy login inside a container")
    options = parser.parse_args(argv)
    image = docker_object_exists("image", IMAGE)
    agents = [entry for entry in list_agents(check_docker=True)
                 if not options.agent or entry["id"] == options.agent]
    for entry in agents:
        entry.pop("models", None)
    result: dict[str, Any] = {"docker": image is not None, "image": IMAGE, "image_present": bool(image),
                              "agy_volume": docker_object_exists("volume", AGY_VOLUME), "agents": agents}
    if options.deep and result["agy_volume"] and (not options.agent or options.agent == "antigravity"):
        name = "ps-agy-check-" + uuid4().hex[:8]
        command = docker_command(name, None, None, ["--mount", f"type=volume,src={AGY_VOLUME},dst={CONTAINER_GEMINI}",
                                                    "--entrypoint", "bash"],
                                 ["-lc", f"test -f ~/.gemini/{LOGIN_MARKER} && cd /tmp && timeout 40 agy models </dev/null"])
        try:
            probe = subprocess.run(command, capture_output=True, text=True, timeout=90)
            text = probe.stdout + probe.stderr
            result["agy_logged_in"] = probe.returncode == 0 and "Authentication required" not in text
        finally:
            _remove(name)
    print(json.dumps(result, indent=2))
    return 0 if all(entry["ready"] for entry in agents) else 1


def smoke(argv: list[str]) -> int:
    """Two tiny real turns of one agent inside the image (costs one cheap model call pair)."""
    parser = argparse.ArgumentParser(prog="python -m agents.launch smoke")
    parser.add_argument("--agent", required=True, choices=AGENT_IDS)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="low", choices=EFFORTS)
    parser.add_argument("--output-dir", default=str(ROOT / "output" / "agent-smoke"))
    options = parser.parse_args(argv)
    resolve_model_for(options.agent, options.model)
    output = Path(options.output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = "ps-agent-smoke-" + uuid4().hex[:8]
    with tempfile.TemporaryDirectory(prefix="ps-controller-") as controller, \
            tempfile.TemporaryDirectory(prefix="ps-credentials-") as credentials:
        stage_controller(Path(controller))
        extra, child_env = stage_credentials(options.agent, [options.model], Path(credentials))
        command = docker_command(name, Path(controller), output, extra,
                                 ["-m", "agents.smoke", "--agent", options.agent, "--model", options.model,
                                  "--effort", options.effort, "--analysis-dir", "/results"])
        return _run_owned(command, name, child_env)


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["login"]:
        raise SystemExit(login(argv[1:]))
    if argv[:1] == ["check"]:
        raise SystemExit(check(argv[1:]))
    if argv[:1] == ["smoke"]:
        raise SystemExit(smoke(argv[1:]))
    try:
        code = launch(argv)
    except AgentError as exc:
        print(f"agents.launch: {exc}", file=sys.stderr)
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()

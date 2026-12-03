"""Persistent agent session interface shared by every agent.

One ``CliSession`` is one agent conversation. ``start`` fixes the workspace, system
prompt, model and effort; every ``turn`` runs one autonomous agent turn (a CLI
process, or one in-process tool loop for ``bare``) and resumes the same session id.
Each turn writes its raw stdout to ``<analysis>/raw/turn-<n>.jsonl`` and normalized
events (contract section 1) to ``<analysis>/agent_events.jsonl``. Every model call of the
session goes through one ``CallRecorder`` and is saved in ``<analysis>/calls/`` exactly as
sent and received (agents/recorder.py); ``prepare`` points the CLI at it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import urlsplit

from agents.recorder import CallRecorder

SCHEMA = "agent-event-v1"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
EVENT_TYPES = ("message", "reasoning", "command", "file_change", "tool", "image", "usage", "error", "turn_end",
               "summary")
OUTPUT_LIMIT = 16_000
# Never handed to commands the agent runs through the in-process bare agent.
CREDENTIAL_ENV = ("OPENROUTER_API_KEY", "NANOGPT_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
                  "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")


class AgentError(RuntimeError):
    """Agent configuration or CLI failure (infrastructure, not an agent outcome)."""


@dataclass
class TurnResult:
    text: str
    session_id: str
    usage: dict[str, Any]
    events: list[dict[str, Any]] = field(default_factory=list)
    exit_code: int | None = 0
    timed_out: bool = False
    error: str = ""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def truncate(value: Any, limit: int = OUTPUT_LIMIT) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return text
    head = limit // 4
    return text[:head] + f"\n[... {len(text) - limit} characters omitted ...]\n" + text[-(limit - head):]


def usage_record(input: Any = 0, output: Any = 0, reasoning: Any = 0, cached: Any = 0, **extra: Any) -> dict[str, Any]:
    def number(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0
    record: dict[str, Any] = {"input": number(input), "output": number(output),
                              "reasoning": number(reasoning), "cached": number(cached)}
    record.update({key: value for key, value in extra.items() if value is not None})
    return record


def add_usage(total: dict[str, Any], part: dict[str, Any]) -> dict[str, Any]:
    for key, value in part.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total[key] = total.get(key, 0) + value
    return total


class EventLog:
    """Append-only normalized event log for one agent session."""

    def __init__(self, analysis_dir: Path, *, agent: str, model: str, role: str) -> None:
        self.root = Path(analysis_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "raw").mkdir(exist_ok=True)
        self.path = self.root / "agent_events.jsonl"
        self.agent, self.model, self.role = agent, model, role
        self._lock = threading.Lock()

    def raw_path(self, turn: int) -> Path:
        return self.root / "raw" / f"turn-{turn}.jsonl"

    def write(self, *, turn: int, type: str, session: str = "", **fields: Any) -> dict[str, Any]:
        if type not in EVENT_TYPES:
            raise ValueError(f"Unknown agent event type: {type}")
        record: dict[str, Any] = {"schema": SCHEMA, "t": utc_now(), "session": session, "role": self.role,
                                  "turn": turn, "type": type}
        for key, value in fields.items():
            if value is None or value == "":
                continue
            record[key] = truncate(value) if key in {"text", "output"} else value
        record["harness"] = self.agent
        record["model"] = self.model
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock, self.path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        return record


def kill_tree(process: subprocess.Popen) -> None:
    """Kill a CLI and every process it started."""
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass


def run_streaming(command: Sequence[str], *, cwd: Path, env: dict[str, str], timeout: float | None,
                  raw_path: Path, on_line, stdin_data: str | None = None,
                  should_stop=None) -> tuple[int | None, bool, str]:
    """Run one CLI turn; stream stdout lines to ``raw_path`` and ``on_line``.

    stdin is closed (or receives ``stdin_data`` then EOF). On timeout the whole
    process tree is killed. ``should_stop(line)``, when given, is asked after each
    line; True ends the turn there (process tree killed, exit code 0).
    Returns (exit_code, timed_out, stderr_tail).
    """
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path = raw_path.with_name(raw_path.stem + ".stderr.txt")
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    with raw_path.open("a", encoding="utf-8") as raw, stderr_path.open("a", encoding="utf-8") as errors:
        try:
            process = subprocess.Popen(list(command), cwd=str(cwd), env=env,
                                       stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
        except OSError as exc:  # e.g. E2BIG: a prompt passed as one argument over Linux's 128 KB limit
            size = max((len(str(part)) for part in command), default=0)
            raise AgentError(f"{Path(str(command[0])).name if command else 'the command'} could not start: "
                             f"{type(exc).__name__}: {exc} (longest argument {size} characters)") from exc
        failures: list[BaseException] = []
        stopped = threading.Event()
        # Set (under the lock) once the files below are about to close: a reader still alive after the join
        # (e.g. a grandchild holding the pipe open) then drops its output instead of writing to a closed file.
        closing, lock = threading.Event(), threading.Lock()

        def read_stdout() -> None:
            assert process.stdout is not None
            for chunk in iter(process.stdout.readline, b""):
                line = chunk.decode("utf-8", errors="replace").rstrip("\r\n")
                with lock:
                    if closing.is_set():
                        return
                    raw.write(line + "\n")
                    raw.flush()
                if line.strip() and not stopped.is_set():
                    try:
                        on_line(line)
                        if should_stop is not None and should_stop(line):
                            stopped.set()
                            kill_tree(process)
                    except Exception as exc:  # normalization must never stall the CLI pipe
                        failures.append(exc)

        def read_stderr() -> None:
            assert process.stderr is not None
            for chunk in iter(process.stderr.readline, b""):
                with lock:
                    if closing.is_set():
                        return
                    errors.write(chunk.decode("utf-8", errors="replace"))
                    errors.flush()

        readers = [threading.Thread(target=read_stdout, daemon=True), threading.Thread(target=read_stderr, daemon=True)]
        for reader in readers:
            reader.start()
        if stdin_data is not None:
            assert process.stdin is not None
            try:
                process.stdin.write(stdin_data.encode("utf-8"))
            except OSError:
                pass
            finally:
                process.stdin.close()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(process)
            process.wait()
        for reader in readers:
            reader.join(timeout=30)
        with lock:
            closing.set()
    if failures:
        raise AgentError(f"Event normalization failed: {type(failures[0]).__name__}: {failures[0]}") from failures[0]
    tail = stderr_path.read_text(encoding="utf-8", errors="replace")[-4000:] if stderr_path.exists() else ""
    return (0 if stopped.is_set() else process.returncode), timed_out, tail


def in_container() -> bool:
    return os.environ.get("HARNESS_CONTAINER") == "1" or Path("/.dockerenv").exists()


def require_container() -> None:
    """Permission prompts are off in every agent: never run one on the host by accident."""
    if not in_container() and os.environ.get("HARNESS_ALLOW_HOST") != "1":
        raise AgentError("Agents run inside the agents container; launch with "
                           "`python -m agents.launch` (set HARNESS_ALLOW_HOST=1 to override)")


def private_root() -> Path:
    """Per-session CLI state (config, session stores) lives outside the workspace."""
    root = Path(os.environ.get("HARNESS_PRIVATE_ROOT") or tempfile.gettempdir())
    root.mkdir(parents=True, exist_ok=True)
    return root


class CliSession:
    """Base class. Subclasses implement ``command`` and ``normalize``."""

    agent_id = ""
    # Whether ``game_tools`` become real tools of this agent; otherwise the caller names its scripts.
    native_tools = False
    # What the agent supports beyond plain tools: "after_tool" (calls ``after_tool`` after every tool
    # call), "context_summary" (summarizes its own history with ``summary_prompt`` when it is full,
    # and on request through ``request_summary``) and "restore_context" (goes on from a recorded
    # conversation of an earlier run; lean-loop's method is ``restore_conversation(messages, images)``,
    # OpenCode has ``restore_context(messages, images, usage)`` without declaring the capability).
    capabilities: frozenset[str] = frozenset()
    # The registry fills these from the model id.
    provider = ""
    native_model = ""

    def __init__(self) -> None:
        self.session_id = ""
        self.turn_number = 0
        self.started = False
        self.workspace = Path(".")
        self.system_prompt = ""
        self.model = ""
        self.effort = "medium"
        self.role = "player"
        self.analysis_dir = Path(".")
        self.pin_provider = ""
        self.env: dict[str, str] = {}
        self.private = Path(".")
        self.log: EventLog | None = None
        self._text_parts: list[str] = []
        self._final_text = ""
        self._usage: dict[str, Any] = {}
        self._turn_errors: list[str] = []
        # Optional: a caller-owned check that ends a turn once its goal is met (the turn-based
        # Baseline's submitted action). The run is cut at the next ``step_finished`` event.
        self.stop_check: Callable[[], bool] | None = None
        self.recorder: CallRecorder | None = None
        self.recorder_url = ""
        # Why an agent cannot send its calls through the recorder (set in ``prepare``).
        self.unrecorded = ""
        # Tools a caller adds next to the agent's own, set before ``start``: each
        # {name, description, command, argument?, argument_description?} runs ``command`` (plus the
        # argument) in the workspace and returns its output (harnesses/agentic/prompt.py).
        self.game_tools: list[dict[str, Any]] = []
        # Used only by an agent with the matching capability, both off by default. ``after_tool(name,
        # arguments, output)`` runs after every tool call; a returned string is appended to that tool's
        # output after a blank line. ``summary_prompt`` is the instruction for summarizing a full
        # context ("" = the agent's own default).
        self.after_tool: Callable[[str, dict, str], str | None] | None = None
        self.summary_prompt = ""

    def request_summary(self, prompt: str, then: Callable[[], str] | None = None) -> None:
        """Summarize the history before the next model call, whatever its size, with ``prompt``; the text
        ``then()`` returns at that moment follows the summary. Only an agent with "context_summary"."""
        raise AgentError(f"{self.agent_id} cannot summarize its history on request")

    # -- lifecycle -----------------------------------------------------------------
    def start(self, workspace: str | Path, system_prompt: str, model: str, effort: str, role: str,
              analysis_dir: str | Path, *, provider: str = "") -> "CliSession":
        from agents.registry import OPENCODE_AGENTS, resolve_model_for

        require_container()
        if effort not in EFFORTS:
            raise AgentError(f"Unsupported effort {effort!r}; use one of {', '.join(EFFORTS)}")
        self.provider, self.native_model = resolve_model_for(self.agent_id, model)
        if provider and not (self.provider == "openrouter" or (self.provider == "nanogpt" and self.agent_id in OPENCODE_AGENTS)):
            raise AgentError("Provider pinning is supported for OpenRouter models and for NanoGPT models on opencode")
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.system_prompt, self.model, self.effort, self.role = system_prompt, model, effort, role
        self.pin_provider = provider
        self.analysis_dir = Path(analysis_dir).resolve()
        self.log = EventLog(self.analysis_dir, agent=self.agent_id, model=model, role=role)
        self.private = Path(tempfile.mkdtemp(prefix=f"{self.agent_id}-", dir=private_root()))
        self._own_private = True
        self.env = self.base_env()
        # A self-hosted model's calls are held while the run is paused or the server is unreachable (a spot GPU
        # gone, a cold start) instead of failing; the run folder's control.json says how (agents/control.py).
        self.recorder = CallRecorder(self.analysis_dir / "calls", turn=lambda: self.turn_number,
                                     session=lambda: self.session_id,
                                     hold=self.analysis_dir if str(model).startswith("vast/") else None)
        self.recorder_url = self.recorder.start()
        try:
            self.prepare()
        except BaseException:  # nothing of a half-started session stays behind
            self.close()
            raise
        if not self.recorder.upstream:
            self.recorder.stop()
            self.recorder = None
        manifest = {
            "schema": "agent-session-v1", "harness": self.agent_id, "model": model, "provider": self.provider,
            "native_model": self.native_model, "openrouter_provider": provider or None, "effort": effort,
            "role": role, "workspace": str(self.workspace), "started_at": utc_now(),
            "system_prompt_sha256": hashlib.sha256(system_prompt.encode("utf-8")).hexdigest(),
            "web_tools": "disabled", "permission_prompts": "disabled (Docker container is the sandbox)",
            "calls": (f"calls/: every request to {self.recorder.upstream} and its reply, as sent" if self.recorder
                      else f"not recorded: {self.unrecorded or 'the agent did not route its calls'}"),
            "game_tools": [tool["name"] for tool in self.game_tools] if self.native_tools else [],
            "capabilities": sorted(self.capabilities),
            **getattr(self, "manifest_extra", {}),
        }
        (self.analysis_dir / "session.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (self.analysis_dir / "system_prompt.txt").write_text(system_prompt, encoding="utf-8")
        self.started = True
        return self

    def close(self) -> None:
        """Stop the recorder and delete the private directory (CLI config, OpenCode's copied node_modules,
        lean-loop's picture copies; nothing the run output needs: events, calls and raw stdout live in the
        analysis directory). Safe to call more than once."""
        if self.recorder is not None:
            self.recorder.stop()
            self.recorder = None
        if getattr(self, "_own_private", False):  # only the directory start() created, never Path(".")
            shutil.rmtree(self.private, ignore_errors=True)
            self._own_private = False
        self.started = False

    def save_input(self, turn: int, instruction: str, images: Sequence[Path]) -> None:
        """sent.jsonl: our message of each turn, as passed to the agent (system_prompt.txt is the rest)."""
        line = json.dumps({"turn": turn, "t": utc_now(), "instruction": instruction,
                           "images": [str(path) for path in images]}, ensure_ascii=False)
        with (self.analysis_dir / "sent.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    def record_calls(self, api_url: str) -> str:
        """Send the calls meant for ``api_url`` through the recorder: returns the URL to use instead,
        same path. Called by ``prepare``."""
        assert self.recorder is not None
        parts = urlsplit(api_url)
        self.recorder.upstream = f"{parts.scheme}://{parts.netloc}"
        return self.recorder_url + parts.path

    def __enter__(self) -> "CliSession":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- subclass hooks ------------------------------------------------------------
    def base_env(self) -> dict[str, str]:
        return dict(os.environ)

    def prepare(self) -> None:
        """Write private CLI config before the first turn."""

    def command(self, instruction: str, images: Sequence[Path]) -> list[str]:
        raise NotImplementedError

    def stdin_payload(self, instruction: str, images: Sequence[Path]) -> str | None:
        return None

    def normalize(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        """Map one raw CLI event to normalized events; may set session id / text / usage."""
        raise NotImplementedError

    def step_finished(self, event: dict[str, Any]) -> bool:
        """True when a raw CLI event closes a model step, so a turn can be cut there cleanly."""
        return True

    def final_text(self) -> str:
        return self._final_text or "\n".join(part for part in self._text_parts if part).strip()

    # -- turns ---------------------------------------------------------------------
    def turn(self, instruction: str, images: Iterable[str | Path] = (), timeout: float | None = None) -> TurnResult:
        if not self.started or self.log is None:
            raise AgentError("Session has not been started")
        self.turn_number += 1
        number = self.turn_number
        image_paths = [Path(image).resolve() for image in images]
        self._text_parts, self._final_text, self._usage, self._turn_errors = [], "", {}, []
        events: list[dict[str, Any]] = []
        log = self.log
        self.save_input(number, instruction, image_paths)

        def on_line(line: str) -> None:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                return
            if not isinstance(payload, dict):
                return
            for event in self.normalize(payload):
                kind = event.pop("type")
                events.append(log.write(turn=number, type=kind, session=self.session_id, **event))

        def should_stop(line: str) -> bool:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                return False
            return isinstance(payload, dict) and self.step_finished(payload) and bool(self.stop_check())

        command = self.command(instruction, image_paths)
        exit_code, timed_out, stderr = run_streaming(
            command, cwd=self.workspace, env=self.env, timeout=timeout, raw_path=log.raw_path(number),
            on_line=on_line, stdin_data=self.stdin_payload(instruction, image_paths),
            should_stop=should_stop if self.stop_check is not None else None)
        return self._finish_turn(number, events, exit_code, timed_out, stderr, timeout)

    def _finish_turn(self, number: int, events: list[dict[str, Any]], exit_code: int | None, timed_out: bool,
                     stderr: str, timeout: float | None) -> TurnResult:
        assert self.log is not None
        error = ""
        text = self.final_text()
        if timed_out:
            error = f"turn timed out after {int(timeout or 0)} s"
        elif exit_code not in (0, None):
            error = self._turn_errors[-1] if self._turn_errors else f"{self.agent_id} exited {exit_code}: {stderr[-1500:].strip()}"
        elif self._turn_errors and not text.strip():
            # A CLI can exit 0 after an API error (e.g. OpenCode on 402); with no reply that is a failed turn.
            error = self._turn_errors[-1]
        if error:
            events.append(self.log.write(turn=number, type="error", session=self.session_id, text=error))
        if self._usage:
            events.append(self.log.write(turn=number, type="usage", session=self.session_id, usage=self._usage))
        events.append(self.log.write(turn=number, type="turn_end", session=self.session_id, text=text,
                                     exit_code=exit_code, usage=self._usage or None))
        return TurnResult(text=text, session_id=self.session_id, usage=dict(self._usage), events=events,
                          exit_code=exit_code, timed_out=timed_out, error=error)

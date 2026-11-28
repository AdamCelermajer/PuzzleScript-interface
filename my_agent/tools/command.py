"""Run a program and return its output; and a tool made from a fixed command."""
import subprocess
from pathlib import Path

from my_agent.tools.base import Tool, schema

HEAD, TAIL = 4_000, 12_000


def run_command(args: list[str], cwd: str | Path, *, env: dict | None = None, timeout: float = 600) -> str:
    try:
        done = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return f"[timed out after {int(timeout)} s]\n" + trim((exc.stdout or b"").decode("utf-8", errors="replace"))
    text = trim(done.stdout.decode("utf-8", errors="replace"))
    return text if done.returncode == 0 else f"[exit code {done.returncode}]\n{text}"


def trim(text: str) -> str:
    if len(text) <= HEAD + TAIL:
        return text
    return text[:HEAD] + f"\n[... {len(text) - HEAD - TAIL} characters omitted ...]\n" + text[-TAIL:]


def command_tool(name: str, description: str, command: list[str], cwd: str | Path, *, argument: str | None = None,
                 argument_description: str = "", env: dict | None = None, timeout: float = 600) -> Tool:
    """A tool that runs ``command`` (plus its one argument, if any) in ``cwd``."""
    properties = {argument: {"type": "string", "description": argument_description}} if argument else {}

    def run(arguments: dict) -> str:
        extra = [str(arguments[argument])] if argument else []
        return run_command([*command, *extra], cwd, env=env, timeout=timeout).strip()

    return Tool(name, description, schema(properties, [argument] if argument else []), run)

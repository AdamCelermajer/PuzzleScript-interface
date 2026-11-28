"""General tools on one folder: shell, read_file, write_file."""
import os
from pathlib import Path

from my_agent.tools.base import Tool, schema
from my_agent.tools.command import run_command


def workspace_tools(root: str | Path, *, env: dict | None = None, timeout: float = 600) -> list[Tool]:
    root = Path(root).resolve()

    def inside(raw: str) -> Path:
        path = (root / raw).resolve()
        if path != root and root not in path.parents:
            raise ValueError("path must stay inside the workspace")
        return path

    def shell(arguments: dict) -> str:
        command = str(arguments["command"])
        args = (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command] if os.name == "nt"
                else ["bash", "-c", command])
        return run_command(args, root, env=env, timeout=timeout)

    def read_file(arguments: dict) -> str:
        return inside(str(arguments["path"])).read_text(encoding="utf-8", errors="replace")[:200_000]

    def write_file(arguments: dict) -> str:
        path = inside(str(arguments["path"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(arguments["content"]), encoding="utf-8")
        return f"Wrote {path.relative_to(root).as_posix()}"

    return [
        Tool("shell", "Run one shell command in the workspace; returns its output.",
             schema({"command": {"type": "string"}}, ["command"]), shell),
        Tool("read_file", "Read a text file from the workspace.",
             schema({"path": {"type": "string"}}, ["path"]), read_file),
        Tool("write_file", "Create or replace a workspace file with the given content.",
             schema({"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]), write_file),
    ]

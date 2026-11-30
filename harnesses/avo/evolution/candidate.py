from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from harnesses.avo.core.framework import JsonValue, _jsonable


# Every candidate is x_<name>: the prefix keeps ids apart from the campaign's own files and folders
# (evolution_summary.json, world_model.md, optimizer_analysis/, outer/, orphans/, ...), and no dot is allowed.
_CANDIDATE_ID = re.compile(r"x_[A-Za-z0-9_-]{1,78}")
# Agent configuration a seed must not carry into the player's workspace, at any depth and in any case:
# Codex (.codex, .agents, AGENTS.md), Claude Code (.claude, CLAUDE.md, .mcp.json), OpenCode (.opencode,
# opencode.json), Antigravity (.gemini, GEMINI.md), and the framework's own RPC folder.
RESERVED_DIRS = frozenset({".avo_rpc", "__pycache__", ".codex", ".agents", ".claude", ".opencode", ".gemini"})
RESERVED_FILES = frozenset({"agents.md", "agents.override.md", "claude.md", "claude.local.md", ".mcp.json",
                            "opencode.json", "opencode.jsonc", "gemini.md"})
# Framework files written at the workspace root of every session.
_FRAMEWORK_FILES = frozenset({"agent_interface.md", "mission.md", "agent_transcript.jsonl", "avo_tool.py"})


def reserved_seed_path(relative: Path) -> bool:
    """Whether a seed path (relative to the seed) is agent configuration or a framework file."""
    parts = [part.casefold() for part in relative.parts]
    return (any(part in RESERVED_DIRS for part in parts) or parts[-1] in RESERVED_FILES
            or (len(parts) == 1 and parts[0] in _FRAMEWORK_FILES))


def validate_candidate_id(candidate_id: str) -> str:
    value = candidate_id.strip()
    if not _CANDIDATE_ID.fullmatch(value):
        raise ValueError("candidate_id must be x_ followed by 1-78 letters, digits, _ or - (for example x_0002)")
    return value


@dataclass(frozen=True)
class RunCandidate:
    candidate_id: str
    parent_ids: tuple[str, ...]
    root: Path

    @classmethod
    def load(cls, root: str | Path) -> "RunCandidate":
        resolved = Path(root).resolve()
        manifest_path = resolved / "manifest.json"
        strategy_path = resolved / "STRATEGY.md"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise ValueError("Run candidate requires a regular manifest.json")
        if not strategy_path.is_file() or strategy_path.is_symlink():
            raise ValueError("Run candidate requires a regular STRATEGY.md")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError("manifest.json must contain valid JSON") from exc
        if not isinstance(manifest, Mapping) or manifest.get("schema_version") != 1:
            raise ValueError("manifest.json schema_version must be 1")

        candidate_id = validate_candidate_id(str(manifest.get("candidate_id", "")))
        raw_parents = manifest.get("parent_ids", [])
        if not isinstance(raw_parents, list):
            raise ValueError("manifest.json parent_ids must be a list")
        parent_ids = tuple(validate_candidate_id(str(item)) for item in raw_parents)
        if len(parent_ids) != len(set(parent_ids)):
            raise ValueError("manifest.json parent_ids must be unique")
        if candidate_id in parent_ids:
            raise ValueError("A run candidate cannot be its own parent")

        workspace = resolved / ("seed" if (resolved / "seed").exists() else "workspace")
        junction = getattr(workspace, "is_junction", lambda: False)()  # Path.is_junction: Python 3.12+
        if workspace.exists() and (not workspace.is_dir() or workspace.is_symlink() or junction):
            raise ValueError("workspace must be a regular directory")
        if workspace.is_dir():
            for path in workspace.rglob("*"):
                relative = path.relative_to(workspace)
                if path.is_symlink() or path.is_junction():
                    raise ValueError(f"Candidate workspace cannot contain symlinks: {relative}")
                if reserved_seed_path(relative):
                    raise ValueError(f"Candidate workspace contains reserved path: {relative}")
        return cls(candidate_id=candidate_id, parent_ids=parent_ids, root=resolved)

    @property
    def strategy_path(self) -> Path:
        return self.root / "STRATEGY.md"

    @property
    def workspace_path(self) -> Path:
        seed = self.root / "seed"
        return seed if seed.exists() else self.root / "workspace"

    def strategy(self) -> str:
        return self.strategy_path.read_text(encoding="utf-8").strip()

    def record(self) -> dict[str, JsonValue]:
        return {
            "candidate_id": self.candidate_id,
            "parent_ids": list(self.parent_ids),
            "path": str(self.root),
        }


@dataclass(frozen=True)
class CandidateEvaluation:
    evaluation_id: str
    candidate_id: str
    fitness: float
    success: bool
    terminal: bool
    score: Mapping[str, JsonValue]
    finish_reason: str
    environment_steps: int
    agent_turns: int
    run_dir: Path
    recorded_at: str

    def record(self) -> dict[str, JsonValue]:
        return {
            "evaluation_id": self.evaluation_id,
            "candidate_id": self.candidate_id,
            "fitness": self.fitness,
            "success": self.success,
            "terminal": self.terminal,
            "score": _jsonable(self.score),
            "finish_reason": self.finish_reason,
            "environment_steps": self.environment_steps,
            "agent_turns": self.agent_turns,
            "run_dir": str(self.run_dir),
            "recorded_at": self.recorded_at,
        }

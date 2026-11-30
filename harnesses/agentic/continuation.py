"""Explicit new-session continuation; never presented as the original thread.

Also the withheld move: the move that reaches the level target (its after-frame is the next level,
which the player must never see) is kept in ``withheld_move.json`` in the run folder from the moment it
is played until the end-of-game report is over, then appended to ``transitions.jsonl``. A run killed in
between keeps the file, and is not continued (it reached its level target).
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import sys
from pathlib import Path

from game.types import GameAction
from game.grid import last_grid

WITHHELD = "withheld_move.json"
# Recorded agent names of runs launched before the agents package.
LEGACY_AGENT = {"tools": "bare"}
# A run that ended for one of these reasons has finished its game: there is nothing to continue.
FINISHED = ("task_goal_reached", "level_target_reached")


def recorded_notes(config: dict) -> bool:
    """Runs recorded before the notes option name it through their condition."""
    if "notes" in config:
        return bool(config["notes"])
    return str(config.get("condition", "")).startswith("baseline-plus")


def check_parent_config(parent: str | Path, output: Path, expected: dict) -> dict:
    """The parent's run_config.json, after checking that the child keeps each ``expected`` setting
    (keys: model, reasoning_effort, game_id, start_level, stop_after_levels, provider, agent, driver,
    notes, memento) and writes to a fresh separate directory."""
    root = Path(parent).resolve()
    path = root / "run_config.json"
    if not path.is_file():
        raise ValueError(f"{root} is not a finished agentic run (no run_config.json)")
    config = json.loads(path.read_text(encoding="utf-8"))
    agent = config.get("harness", "codex")
    recorded = {"model": config.get("model"), "reasoning_effort": config.get("reasoning_effort"),
                "game_id": config.get("game_id"), "start_level": config.get("start_level", 1),
                "stop_after_levels": config.get("stop_after_levels") or 0, "provider": config.get("provider") or "",
                "agent": LEGACY_AGENT.get(agent, agent), "driver": config.get("driver", "controller"),
                "notes": recorded_notes(config), "memento": bool(config.get("memento"))}
    differ = [key for key, value in expected.items() if recorded[key] != value]
    if differ:
        raise ValueError("Continuation must preserve the parent's " + ", ".join(
            f"{key} ({recorded[key]!r}, not {expected[key]!r})" for key in differ))
    if Path(output).resolve() == root or (Path(output) / "run_config.json").exists():
        raise ValueError("Continuation requires a fresh separate output directory")
    return config


def recorded_parent(output: Path, parent: str | Path) -> str:
    """The parent as the run's spec names it on the host (inside the container it is mounted at /parent)."""
    try:
        spec = json.loads((Path(output) / "run_spec.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        spec = {}
    return str(spec.get("continued_from") or Path(parent).resolve())


def _history(root: Path) -> list[dict]:
    path = root / "transitions.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_parent(directory: str | Path) -> tuple[dict, list[dict]]:
    root = Path(directory).resolve()
    if not (root / "transitions.jsonl").is_file():
        raise ValueError(f"{root} has no transitions.jsonl: no moves to continue from")
    history = _history(root)
    if (root / "result.json").is_file():
        result = json.loads((root / "result.json").read_text(encoding="utf-8"))
        if result.get("solved") or result.get("reason") != "step_budget_exhausted":
            raise ValueError("Continue only an unsolved run that exhausted its action budget")
    else:
        if not (root / "error.json").is_file():
            raise ValueError(f"{root} has neither result.json nor error.json: it was stopped or killed before "
                             "it could record how it ended; continue it with carry_moves")
        error = json.loads((root / "error.json").read_text(encoding="utf-8"))
        if not error.get("message"):
            raise ValueError("Failed continuation requires a recorded error")
        config = json.loads((root / "run_config.json").read_text(encoding="utf-8"))
        if not history or history[-1]["after"]["state"] == "WIN" or len(history) >= config["max_steps"]:
            raise ValueError("Failed parent has no recoverable unsolved action budget")
        result = {"status": "failed", "reason": "recorded_error", "solved": False, "action_count": len(history)}
    if not history or len(history) != result["action_count"]:
        raise ValueError("Parent transition history is incomplete")
    return result, history


def load_moves(directory: str | Path) -> list[dict]:
    """The moves of a run that stopped early for any reason (a crash, a hang, failed turns); a run that
    finished its game (won, or reached its level target) has none left to play."""
    root = Path(directory).resolve()
    if not (root / "run_config.json").is_file():
        raise ValueError(f"{root} is not an agentic run (no run_config.json)")
    history = _history(root)
    config = json.loads((root / "run_config.json").read_text(encoding="utf-8"))
    if history and (history[-1]["after"]["state"] == "WIN" or len(history) >= config["max_steps"]):
        raise ValueError("The parent has no moves left to play")
    if (root / WITHHELD).is_file():
        raise ValueError("The parent reached its level target (its last move is still withheld): no moves left to play")
    if (root / "result.json").is_file():
        result = json.loads((root / "result.json").read_text(encoding="utf-8"))
        if result.get("solved") or result.get("reason") in FINISHED:
            raise ValueError(f"The parent finished its game ({result.get('reason')}): no moves left to play")
    return history


def withhold(output: Path, record: dict, png: bytes | None = None) -> None:
    """Keep the move that reached the level target on disk at once, outside transitions.jsonl."""
    payload = {"record": record, "png": base64.b64encode(png).decode() if png is not None else None}
    temporary = Path(output) / (WITHHELD + ".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.replace(Path(output) / WITHHELD)


def release_withheld(output: Path, frames: Path | None = None,
                     held: tuple[dict, bytes | None] | None = None) -> dict | None:
    """Append the withheld move to transitions.jsonl, drop the file once it is appended, then save its
    picture to ``frames``. ``held`` is the copy kept in memory (record, picture), used when the file is
    missing or unreadable; an unreadable file without one is left in place."""
    path = Path(output) / WITHHELD
    record, png = None, None
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            record = payload["record"]
            png = base64.b64decode(payload["png"]) if payload.get("png") else None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            record, png = None, None
            print(f"{WITHHELD} is unreadable ({type(exc).__name__}: {exc})"
                  + ("; the copy in memory is recorded" if held else ""), file=sys.stderr)
    if record is None and held is not None:
        record, png = held
    if record is None:
        return None
    with (Path(output) / "transitions.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, default=str) + "\n")
    path.unlink(missing_ok=True)
    if frames is not None and png is not None:
        try:
            (Path(frames) / f"{record['action_index']:03d}.png").write_bytes(png)
        except OSError as exc:  # the move is on record; only its picture is missing
            print(f"The withheld move's picture was not saved: {exc}", file=sys.stderr)
    return record


def carry_over(parent: str | Path, output: Path, history: list[dict]) -> None:
    """The child's record starts as the parent's: it holds the whole game, so a child can be resumed too."""
    root = Path(parent).resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "transitions.jsonl").write_text("".join(json.dumps(item) + "\n" for item in history), encoding="utf-8")
    if (root / "frames").is_dir():
        shutil.copytree(root / "frames", output / "frames", dirs_exist_ok=True)


def restore_folder(parent: str | Path, target: Path) -> None:
    """The player's files as it left them; a run without the file record has its notes."""
    if (Path(parent).resolve() / "agent_files" / "index.jsonl").is_file():
        restore_files(parent, target)
    else:
        seed_notes(parent, target)


def seed_notes(parent: str | Path, target: Path) -> None:
    source = Path(parent).resolve() / "workspace"
    target.mkdir(parents=True, exist_ok=True)
    for path in source.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Parent notes contain a link")
        if path.is_file() and path.suffix.lower() in {".md", ".txt"}:
            relative = path.relative_to(source)
            # Notes persist only under notes/; older runs kept them at the workspace root.
            if relative.parts[0] != "notes":
                relative = Path("notes") / relative
            destination = target / relative
            if destination.exists():
                raise ValueError("Continuation requires an empty note workspace")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)


def restore_game(env, frame, history: list[dict]):
    # Replaying on a new environment leaves the original run untouched. Check
    # every state, not just the last board; refuse nondeterministic restoration.
    for index, transition in enumerate(history, 1):
        if transition["action_index"] != index:
            raise ValueError("Parent action indices are not consecutive")
        if last_grid(frame.frame) != transition["before"]["grid"]:
            raise ValueError(f"Restoration mismatch before action {index}")
        action = GameAction[transition["action"]]
        frame = env.reset() if action is GameAction.RESET else env.step(action)
        actual = {"grid": last_grid(frame.frame), "state": getattr(frame.state, "value", str(frame.state)),
                  "levels_completed": frame.levels_completed, "win_levels": frame.win_levels}
        if actual != transition["after"]:
            raise ValueError(f"Restoration mismatch after action {index}")
    return frame


def restore_files(parent: str | Path, target: Path) -> None:
    """Every file the player had, at its last recorded version (agent_files/, not only its notes)."""
    root = Path(parent).resolve() / "agent_files"
    latest: dict[str, dict] = {}
    for line in (root / "index.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        latest[row["path"]] = row
    target.mkdir(parents=True, exist_ok=True)
    missing = []
    for path, row in latest.items():
        if row["status"] != "deleted" and row.get("file"):
            destination = (target / path).resolve()
            if not destination.is_relative_to(target.resolve()):
                raise ValueError(f"Parent file outside the folder: {path}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / row["file"], destination)
        elif row["status"] != "deleted":
            missing.append(path)  # too large to keep (agent_files.MAX_BYTES)
    if missing:
        print(f"Not restored (too large to keep): {', '.join(missing)}", file=sys.stderr)


def last_context(parent: str | Path) -> dict:
    """The last request that followed a complete answer: the conversation without the failed retries
    after it. A summary request is not the conversation, so it is never the one taken."""
    root = Path(parent).resolve() / "calls"
    calls = []
    for path in sorted(root.glob("[0-9][0-9][0-9][0-9].json")):
        call = json.loads(path.read_text(encoding="utf-8"))
        if call.get("method") == "POST":
            calls.append(call)
    def answered(call: dict) -> bool:
        response = call.get("response") or {}
        return not call.get("error") and not response.get("error") and response.get("finish_reason") in ("tool_calls", "stop")
    def summary(call: dict) -> bool:
        return "context summarization" in json.dumps((call.get("request") or {}).get("messages", [])[:1])[:400]
    for before, call in reversed(list(zip(calls, calls[1:]))):
        if answered(before) and not summary(before) and not summary(call):
            messages = call["request"]["messages"]
            content = messages[0].get("content")
            system = content if isinstance(content, str) else " ".join(str(p.get("text", "")) for p in content)
            found = re.search(r"Working directory: (/\S+)", system)
            if not found:
                raise ValueError("The recorded request does not name its working directory")
            return {"call": call.get("call"), "messages": messages, "directory": found[1],
                    "images": root, "usage": before["response"].get("usage")}
    raise ValueError("The parent has no complete answer followed by another request")


def history_prompt(history: list[dict]) -> str:
    """Each observation once: the starting one, then what each action led to (a move's before is the
    previous move's after)."""
    visible = ([{"start": history[0]["before"]}] if history else []) + [
        {"action_index": item["action_index"], "action": item["action"], "after": item["after"]} for item in history]
    return (
        f"This is a new-session continuation after {len(history)} prior game actions. "
        "The environment has been restored to the final recorded position. "
        "The action budget below is additional to those prior actions. "
        "Your saved notes have been carried over; read them before acting. "
        "The previous session's private reasoning is not available. "
        "Here is its recorded history (the starting observation, then each action and the observation after it):\n"
        + json.dumps(visible, separators=(",", ":")) + "\n\n"
    )

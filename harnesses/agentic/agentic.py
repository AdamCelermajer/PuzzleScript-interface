"""Baseline with ``driver=agent``: one coding-agent session that drives the game itself.

The other driver (``run.py``, ``driver=controller``) sends one frame per call and gets one action
back. Here, as in the Harness² paper, the agent gets one task and one working folder that persists
for the whole run (Harness² places its candidate harness, AGENTS.md, .opencode/, scripts/, there
first; this is Harness²'s player). It is told what the controller-driven player is told, word for word
(harnesses/agentic/prompt.py), but for the line on how to move. The game is a command in that folder,
``game.py do ACTION`` (RESET is one more action) in a folder of its own, outside the agent's, offered
as the ``do`` tool to an agent that takes tools (others get its path), and answered by a small server in
this process: it owns the game
session and the action budget, and records every move in the baseline shape (transitions.jsonl,
frames/, result.json) so the run page replays it. world_model.md, if the agent writes one, is copied
after every 100 actions, each completed level and the end (harnesses/world_model.py). If it ends
its turn with actions left, it is told to continue in the same session; at the end, with the game
closed, it writes world_model.md as a final report.
A turn the provider fails is followed by another turn (a fresh session in the same folder when
the conversation itself cannot go on, e.g. a full context); three failed turns in a row end the
run (a turn that worked and then failed without a move counts among them; it is not counted as idle).
The session gets at most ``--max-turns``
turns (default: ``max(40, max_steps // 5)``); a run that uses them all ends as ``turn_budget_exhausted``.
With ``--stop-after-levels N`` the game ends once N levels are completed and the next level
is never shown: not printed, not in frame.png; its record waits in withheld_move.json (continuation.py)
and goes into transitions.jsonl only after the session.
``--start-level k`` opens the game at level k (harnesses/levels.py); N then counts from k, so
``--start-level k --stop-after-levels 1`` is the one-level task, scored in result.json's ``levels``.
Writing the record after a move (transitions, pictures, snapshots, the notes mirror) is best effort: a
failure there is logged to harness_errors.log and the player still gets the observation of a move that
was played and counted.
"""
from __future__ import annotations

import argparse
import base64
import json
import shutil
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from game.arcade_env import ArcadeEnv
from game.types import FrameData, GameAction, GameState
from game.grid import last_grid
from harnesses import levels, world_model
from harnesses.agentic import agent_files, prompt as baseline_prompt
from harnesses.agentic.continuation import (RESUMED, carry_over, check_parent_config, load_moves, recorded_parent,
                                            release_withheld, restore_folder, restore_game, resume_context, withhold)
from harnesses.agentic.session import REPORT_SECONDS, TRANSIENT
from agents import control
from agents.registry import AGENT_IDS, create_session

RPC_DIR = ".game"
# Consecutive agent turns without a game action before the rollout ends as idle.
IDLE_TURNS = 2
# Provider errors worth retrying when the turn did no work: TRANSIENT, shared with the controller (session.py).
# Failed turns in a row (no work done, after those retries) before the run ends with an error.
FAILED_TURNS = 3
# Errors after which the conversation itself cannot go on, so the player continues in a fresh session
# in the same folder. NanoGPT answers a full context with the generic "Invalid request parameters"
# (20 Oct, Harness² rollout "final": 261k of the 27B's 262k tokens before the failing request).
SESSION_ENDED = ("invalid request parameters", "context length", "context window", "maximum context",
                 "too many tokens", "prompt is too long")
# REPORT_SECONDS (session.py): seconds the end-of-game report may take.
# Where post-move bookkeeping failures are logged (in the run folder), besides stderr.
ERROR_LOG = "harness_errors.log"


def turn_limit(max_steps: int) -> int:
    """The default cap on agent turns: 40, or one turn per five actions for a larger budget."""
    return max(40, max_steps // 5)

GAME_CLI = r'''"""The game. Usage: python game.py do ACTION"""
import json, sys, time, uuid
from pathlib import Path

WAIT = 900  # seconds without an answer before giving up
if len(sys.argv) < 2 or sys.argv[1] != "do" or (sys.argv[1] == "do") != (len(sys.argv) == 3):
    raise SystemExit(__doc__)
root = Path(__file__).resolve().parent / ".game"
name = uuid.uuid4().hex
(root / (name + ".tmp")).write_text(json.dumps({"command": sys.argv[1], "action": sys.argv[2] if len(sys.argv) > 2 else ""}))
(root / (name + ".tmp")).replace(root / (name + ".request"))
answer = root / (name + ".answer")
deadline = time.monotonic() + WAIT
while not answer.exists():
    if time.monotonic() > deadline:
        (root / (name + ".request")).unlink(missing_ok=True)
        print(f"game error: no answer from the game in {WAIT} seconds; the action may not have been played.")
        sys.exit(1)
    time.sleep(0.05)
time.sleep(0.02)
reply = json.loads(answer.read_text())
answer.unlink()
print(reply["text"])
sys.exit(0 if reply["ok"] else 1)
'''

CONTINUE_PROMPT = ("The game is not finished: levels {levels}/{total}{left}. "
                   "Keep playing.")
FAILED_PROMPT = ("The last reply failed; continue playing the game: levels {levels}/{total}{left}. "
                 "Keep playing.")
RESTART_PROMPT = ("This is a new session: the previous conversation could not continue. Your folder is as you left "
                  "it. The game is still running: levels {levels}/{total}{left}. "
                  "Keep playing.\n\n{observation}")


class GameServer:
    """Answers game.py requests: one game session, one action budget, the full record."""

    def __init__(self, env, workspace: Path, output_dir: Path, max_steps: int, max_wall_seconds: float = 0,
                 stop_after_levels: int = 0, hide_budget: bool = False, parent: Path | None = None) -> None:
        self.env, self.workspace, self.output = env, workspace, output_dir
        self.shown_budget = None if hide_budget else max_steps
        self.max_steps, self.deadline = max_steps, (time.monotonic() + max_wall_seconds) if max_wall_seconds else None
        self.stop_after_levels = stop_after_levels
        self.actions: list[str] = []
        self.closed = False  # set once play is over and only the final reports remain
        self._withheld: tuple[dict, bytes | None] | None = None  # the move that reached the level target
        self.frames = output_dir / "frames"
        self.frames.mkdir(parents=True, exist_ok=True)
        self.snapshots = world_model.Snapshots(workspace / world_model.NAME, output_dir)
        # Every file the player writes, version by version: looked at before each move and at the end.
        self.files = agent_files.FileHistory(workspace, output_dir)
        self.files.capture(0, "at the start")
        # Outside the agent's folder: the model plays through the do tool. (The agent shares the container
        # with this server and the game service, so this keeps it from playing only by prompt: see README.)
        self.home = Path(tempfile.mkdtemp(prefix="game-"))
        try:
            self.script = self.home / "game.py"
            self.rpc = self.home / RPC_DIR
            self.rpc.mkdir(parents=True, exist_ok=True)
            self.script.write_text(GAME_CLI, encoding="utf-8")
            self.frame: FrameData = env.reset()
            if parent is not None:  # the same game: the parent's moves count and stay on record
                history = load_moves(parent, max_steps)
                self.frame = restore_game(env, self.frame, history)
                self.actions = [item["action"] for item in history]
                carry_over(parent, output_dir, history)
            self._save_picture()
        except BaseException:
            shutil.rmtree(self.home, ignore_errors=True)
            raise
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    # -- state ----------------------------------------------------------------------
    @property
    def solved(self) -> bool:
        f = self.frame
        return f.state == GameState.WIN or bool(f.win_levels and f.levels_completed >= f.win_levels)

    @property
    def out_of_time(self) -> bool:
        return self.deadline is not None and time.monotonic() >= self.deadline

    @property
    def level_target_reached(self) -> bool:
        return bool(self.stop_after_levels) and self.frame.levels_completed >= self.stop_after_levels

    @property
    def finished(self) -> bool:
        return self.solved or self.level_target_reached or len(self.actions) >= self.max_steps or self.out_of_time

    @property
    def reason(self) -> str:
        if self.solved:
            return "task_goal_reached"
        if self.level_target_reached:
            return "level_target_reached"
        if len(self.actions) >= self.max_steps:
            return "step_budget_exhausted"
        return "wall_budget_exhausted" if self.out_of_time else "agent_stopped"

    def _status(self) -> str:
        f = self.frame
        if self.level_target_reached:  # the frame is the next level, which stays unseen
            budget = f"/{self.shown_budget}" if self.shown_budget is not None else ""
            return (f"state=OVER levels={f.levels_completed}/{f.win_levels} actions_used={len(self.actions)}{budget}"
                    "\nThe game is over: the level target is reached.")
        return baseline_prompt.observation(f, len(self.actions), self.shown_budget)

    def _png(self) -> bytes | None:
        data_url = str(getattr(self.frame.rendered_frame, "data_url", "") or "")
        prefix = "data:image/png;base64,"
        return base64.b64decode(data_url[len(prefix):]) if data_url.startswith(prefix) else None

    def _save_picture(self) -> None:
        png = self._png()
        if png is not None:
            (self.workspace / "frame.png").write_bytes(png)
            (self.frames / f"{len(self.actions):03d}.png").write_bytes(png)

    def _record(self, record: dict) -> None:
        with (self.output / "transitions.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")

    def release(self) -> None:
        """Record the move that reached the level target (its after-frame is the next level) once play is over:
        from withheld_move.json, or from memory if that file could not be written."""
        held, self._withheld = self._withheld, None
        release_withheld(self.output, self.frames, held)

    def _log(self, text: str) -> None:
        log_error(self.output, text)

    # -- commands ---------------------------------------------------------------------
    def handle(self, command: str, action: str) -> tuple[bool, str]:
        self.files.capture(len(self.actions), f"after {len(self.actions)} moves")
        if self.finished or self.closed:
            return False, f"The game session is over ({self.reason}). No more actions."
        try:
            game_action = GameAction[action.strip().upper()]
        except KeyError:
            return False, f"Unknown action {action!r}.\n{self._status()}"
        if game_action is GameAction.RESET:
            return self._act("RESET", self.env.reset)
        if self.frame.available_actions and game_action not in self.frame.available_actions:
            return False, f"{game_action.name} is not available.\n{self._status()}"
        return self._act(game_action.name, lambda: self.env.step(game_action))

    def _act(self, name: str, call) -> tuple[bool, str]:
        before, before_grid = self.frame, last_grid(self.frame.frame)
        self.frame = call()
        self.actions.append(name)
        after_grid = last_grid(self.frame.frame)
        changed = [{"row": r, "col": c, "before": b, "after": a}
                   for r, (rb, ra) in enumerate(zip(before_grid, after_grid))
                   for c, (b, a) in enumerate(zip(rb, ra)) if b != a]
        side = lambda f, grid: {"grid": grid, "state": getattr(f.state, "value", str(f.state)),
                                "levels_completed": f.levels_completed, "win_levels": f.win_levels}
        record = {"id": f"T{len(self.actions):06d}", "timestamp": datetime.now().isoformat(timespec="seconds"),
                  "decision": len(self.actions), "action_index": len(self.actions), "action": name,
                  "before": side(before, before_grid), "after": side(self.frame, after_grid),
                  "changed": before_grid != after_grid, "changed_cells": changed, "note": ""}
        # The move is played and counted: a failure in what follows is logged, and the agent still gets its
        # observation.
        if self.level_target_reached:  # on disk at once, into transitions.jsonl by release() after the session
            self._withheld = (record, None)

            def keep() -> None:
                self._withheld = (record, self._png())
                withhold(self.output, *self._withheld)

            guarded(self.output, "withholding the move", keep)
        else:
            guarded(self.output, "recording the move", lambda: self._record(record))
            guarded(self.output, "saving the picture", self._save_picture)
        guarded(self.output, "world-model snapshot", lambda: self.snapshots.after_action(
            len(self.actions), before.levels_completed, self.frame.levels_completed))
        # Mirror the agent's notes so the run page shows them while it plays (as baseline+ does).
        if (self.workspace / "notes").is_dir():
            guarded(self.output, "mirroring notes/", lambda: shutil.copytree(
                self.workspace / "notes", self.output / "workspace" / "notes", dirs_exist_ok=True))
        if self.level_target_reached:
            return True, (f"{name}: LEVEL COMPLETED ({self.frame.levels_completed}/{self.frame.win_levels}). "
                          "Level target reached; the game is over.")
        last = baseline_prompt.last_action(name, before.levels_completed, self.frame)
        return True, baseline_prompt.observation(self.frame, len(self.actions), self.shown_budget, last)

    # -- request loop -----------------------------------------------------------------
    def start(self) -> "GameServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:  # never let the thread die: game.py would wait for an answer that never comes
                if not self._serve_once():
                    self._stop.wait(0.05)
            except Exception as exc:
                self._log(f"game server: {type(exc).__name__}: {exc}")
                self._stop.wait(0.05)

    def _serve_once(self) -> bool:
        """Answer the waiting requests, oldest first; False if there were none."""
        waiting = []
        for path in self.rpc.glob("*.request"):
            try:
                waiting.append((path.stat().st_mtime, path))
            except OSError:  # game.py gave up on it and removed it
                continue
        for _, path in sorted(waiting):
            try:
                self._answer(path)
            except Exception as exc:  # one bad request must not keep the others waiting
                self._log(f"game server, {path.name}: {type(exc).__name__}: {exc}")
        return bool(waiting)

    def _answer(self, path: Path) -> None:
        ok, text = False, "game error: unreadable request (not an object)"
        try:
            request = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:  # unreadable: answered with an error, and removed like any other
            request, text = None, f"game error: unreadable request ({type(exc).__name__})"
        if not isinstance(request, dict):
            request = None
        path.unlink(missing_ok=True)
        if request is not None:
            try:
                ok, text = self.handle(str(request.get("command", "")), str(request.get("action", "")))
            except Exception as exc:  # report to the agent; never kill the server
                ok, text = False, f"game error: {type(exc).__name__}: {exc}"
        answer = path.with_suffix(".answer.tmp")
        answer.write_text(json.dumps({"ok": ok, "text": text}), encoding="utf-8")
        answer.replace(path.with_suffix(".answer"))


def log_error(output: Path, text: str) -> None:
    """A bookkeeping failure that must not end the run: to stderr and the run folder's harness_errors.log."""
    line = f"{datetime.now().isoformat(timespec='seconds')} {text}"
    print(line, file=sys.stderr, flush=True)
    try:
        with (Path(output) / ERROR_LOG).open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except OSError:
        pass


def guarded(output: Path, label: str, step) -> None:
    """Run one best-effort step; a failure is logged, never raised."""
    try:
        step()
    except Exception as exc:
        log_error(output, f"{label}: {type(exc).__name__}: {exc}")


def _worked(result) -> bool:
    return any(event["type"] in {"command", "tool"} for event in result.events)


def _turn(session, instruction: str, timeout: float | None):
    """One agent turn, retried (same instruction, same session) after a provider hiccup that did no work."""
    for attempt in range(4):
        result = session.turn(instruction, timeout=timeout)
        error = (result.error or "").lower()
        if not error or result.timed_out or _worked(result) or not any(word in error for word in TRANSIENT):
            return result
        time.sleep(2 ** (attempt + 1))
    return result


def play(env, output_dir: Path, *, agent: str, model: str, effort: str, provider: str, max_steps: int,
         max_wall_seconds: float, harness_dir: Path | None, max_turns: int | None = None,
         stop_after_levels: int = 0, start_level: int = 1, hide_budget: bool = False,
         temperature: float | None = None, parent: Path | None = None, restore_context: bool = False) -> dict:
    """``env`` already opens at ``start_level``; ``stop_after_levels`` counts from it. ``max_turns`` None:
    ``turn_limit(max_steps)``. ``restore_context`` (with ``parent``): the conversation goes on as the parent left
    it (continuation.resume_context), in a folder at the parent's path, so every path in it still holds."""
    output_dir.mkdir(parents=True, exist_ok=True)
    max_turns = max_turns or turn_limit(max_steps)
    context = resume_context(parent) if restore_context and parent is not None else None
    if context is not None and context.get("directory"):
        workspace = Path(context["directory"])
        if workspace.exists() and any(workspace.iterdir()):
            raise ValueError(f"{workspace} (the parent's folder) is not empty")
        workspace.mkdir(parents=True, exist_ok=True)
    else:
        workspace = Path(tempfile.mkdtemp(prefix="agent-player-"))
    if context is not None:
        (output_dir / RESUMED).write_text(json.dumps(context), encoding="utf-8")
    try:
        if harness_dir is not None:
            shutil.copytree(harness_dir, workspace, dirs_exist_ok=True)
        if parent is not None:
            restore_folder(parent, workspace)
        server = GameServer(env, workspace, output_dir, max_steps, max_wall_seconds,
                            levels.stop_target(start_level, stop_after_levels), hide_budget, parent).start()
    except BaseException:  # nothing was played: the caller records the error (main writes error.json)
        shutil.rmtree(workspace, ignore_errors=True)
        raise

    def open_session(turn_number: int = 0, restored: dict | None = None):
        new = create_session(agent)
        if temperature is not None:
            if not hasattr(new, "temperature"):
                raise ValueError(f"{agent} cannot set a temperature")
            new.temperature = temperature
        new.game_tools = baseline_prompt.game_tools("agent", new, str(server.script))
        # agents.control stop: the turn ends after its current step (a caller's own stop_check, if any, still counts)
        own = getattr(new, "stop_check", None)
        new.stop_check = lambda: control.stopped(output_dir) or bool(own and own())
        if "after_tool" in getattr(new, "capabilities", ()):  # agents.control steer: shown under the next tool result
            def after_tool(name: str, arguments: dict, output: str, own_hook=getattr(new, "after_tool", None)):
                texts = [own_hook(name, arguments, output) if own_hook else "",
                         control.take_steers(output_dir, f"under the {name} result after move {len(server.actions)}")]
                return "\n\n".join(text for text in texts if text) or None
            new.after_tool = after_tool
        new.start(workspace, baseline_prompt.system_prompt("agent", bool(new.game_tools), str(server.script)), model,
                  effort, "player", output_dir, provider=provider)
        if restored is not None:
            if hasattr(new, "restore_context"):
                new.restore_context(restored["messages"], output_dir, restored.get("usage"))
            elif hasattr(new, "restore_conversation"):
                new.restore_conversation(restored["messages"], output_dir)
            else:
                raise ValueError(f"{agent} cannot restore a recorded conversation")
        new.turn_number = turn_number  # raw/turn-<n>.jsonl keeps counting across sessions
        return new

    def status() -> dict:
        f = server.frame
        left = "" if hide_budget else f", {max_steps - len(server.actions)} of {max_steps} actions left"
        return {"levels": f.levels_completed, "total": f.win_levels, "left": left}

    def fresh_session() -> str:
        """The conversation cannot go on: a new session in the same folder; returns its first message."""
        nonlocal session
        session.close()
        if (output_dir / "session.json").is_file():  # keep the ended session's manifest
            (output_dir / "session.json").replace(output_dir / f"session-{turns}.json")
        session = open_session(session.turn_number)
        return RESTART_PROMPT.format(**status(), observation=server._status())

    session = None
    turns, idle, failed_in_a_row = 0, 0, 0
    reason, error = "error", "interrupted"  # replaced when play ends or fails
    failed_turns: list[dict] = []
    try:
        session = open_session(restored=context)
        instruction = (CONTINUE_PROMPT.format(**status()) if context is not None  # as after any turn
                       else RESTART_PROMPT.format(**status(), observation=server._status()) if server.actions
                       else baseline_prompt.first_message(server.shown_budget, start_level, server.frame))
        while not server.finished and turns < max_turns and idle < IDLE_TURNS and not control.stopped(output_dir):
            steer = control.take_steers(output_dir, f"with the instruction of turn {turns + 1}")
            if steer:
                instruction += "\n\n" + steer
            used = len(server.actions)
            remaining = None if server.deadline is None else max(1.0, server.deadline - time.monotonic())
            result = _turn(session, instruction, remaining)
            turns += 1
            failed = bool(result.error) and not result.timed_out
            restart = failed and any(word in result.error.lower() for word in SESSION_ENDED)
            moved = len(server.actions) > used
            if failed:
                # A failed turn that played no move counts toward FAILED_TURNS (it did no work, or worked and
                # then failed); it is not an idle turn. A move resets both counts.
                failed_in_a_row = 0 if moved else failed_in_a_row + 1
                if moved:
                    idle = 0
                entry = {"turn": turns, "action_count": len(server.actions), "error": result.error,
                         "new_session": restart and failed_in_a_row < FAILED_TURNS}
                failed_turns.append({**entry, "after_work": True} if _worked(result) else entry)
                if failed_in_a_row >= FAILED_TURNS:
                    raise RuntimeError(f"{agent} turn {turns} failed ({failed_in_a_row} in a row without a move): "
                                       f"{result.error}")
                instruction = fresh_session() if restart else FAILED_PROMPT.format(**status())
                continue
            failed_in_a_row = 0
            idle = 0 if moved else idle + 1
            instruction = CONTINUE_PROMPT.format(**status())
        reason = server.reason if server.finished else (
            "stopped" if control.stopped(output_dir) else "agent_idle" if idle >= IDLE_TURNS else "turn_budget_exhausted")
        error = ""
        # Missing reports leave the rollout's score intact; the coach then sees no world_model.md.
        server.closed = True
        if reason != "stopped":  # a stopped run asks for no report (no more model calls)
            _turn(session, baseline_prompt.REPORT_PROMPT.format(reason=reason, levels=server.frame.levels_completed,
                                                                total=server.frame.win_levels), REPORT_SECONDS)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        reason = "error"
    finally:  # every step on its own: one failure must not cost the record of the others
        guarded(output_dir, "stopping the game server", server.stop)
        if session is not None:
            guarded(output_dir, "closing the session", session.close)
        guarded(output_dir, "recording the withheld move", server.release)
        for name in (world_model.NAME, "solver.py"):
            if (workspace / name).is_file():
                guarded(output_dir, f"copying {name}",
                        lambda name=name: shutil.copyfile(workspace / name, output_dir / name))
        scores: dict = {}
        guarded(output_dir, "scoring the levels", lambda: scores.update(levels.result_fields(
            output_dir / "transitions.jsonl", getattr(env, "game_id", ""), start_level, stop_after_levels)))
        result = {"status": "error" if error else "completed", "reason": reason, "error": error or None,
                  "solved": server.solved, "actions": server.actions, "action_count": len(server.actions),
                  "agent_turns": turns, "max_turns": max_turns,
                  "final_state": getattr(server.frame.state, "value", str(server.frame.state)),
                  "levels_completed": server.frame.levels_completed, "win_levels": server.frame.win_levels,
                  "stop_after_levels": stop_after_levels or None, "failed_turns": failed_turns,
                  "world_model": str(output_dir / "world_model.md") if (output_dir / "world_model.md").is_file() else None,
                  "solver": str(output_dir / "solver.py") if (output_dir / "solver.py").is_file() else None,
                  **scores}
        # Before the larger copies, so a failure or a kill there leaves the outcome on record.
        guarded(output_dir, "writing result.json", lambda: (output_dir / "result.json").write_text(
            json.dumps(result, indent=2), encoding="utf-8"))
        guarded(output_dir, "final world-model snapshot", server.snapshots.final)
        guarded(output_dir, "recording the files", lambda: server.files.capture(
            len(server.actions) + 1, f"at the end ({len(server.actions)} moves)"))
        guarded(output_dir, "keeping the folder", lambda: shutil.copytree(
            workspace, output_dir / "workspace", dirs_exist_ok=True))
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(server.home, ignore_errors=True)
    return result


def write_error(output: Path, exc: BaseException) -> None:
    """error.json, as the controller writes it, for a run that ended without result.json."""
    if (output / "result.json").is_file():
        return
    (output / "error.json").write_text(json.dumps({
        "type": type(exc).__name__, "message": str(exc),
        "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    }, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", choices=AGENT_IDS, default="opencode")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--provider", default="")
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--max-steps", type=int, default=200)
    parser.add_argument("--max-wall-seconds", type=int, default=0)
    parser.add_argument("--max-turns", type=int, default=0,
                        help="Agent turns before the run ends as turn_budget_exhausted (0: max(40, max_steps // 5)).")
    parser.add_argument("--harness-dir", type=Path,
                        help="Files placed in the folder before the session (Harness² harness, Baseline start folder).")
    parser.add_argument("--start", default="", help="The Baseline start folder's name, recorded in run_config.json.")
    parser.add_argument("--start-level", type=int, default=1,
                        help="Open the game at this level (1-based, message screens not counted).")
    parser.add_argument("--stop-after-levels", type=int, default=0,
                        help="End the game once this many levels are completed, counted from the start level; "
                             "the next level stays unseen.")
    parser.add_argument("--notes", action="store_true",
                        help="Recorded only: since 2 Nov 2026 the shared baseline prompt always offers the folder for notes.")
    parser.add_argument("--temperature", type=float, default=None, help="Sampling temperature; default: the agent's own.")
    parser.add_argument("--hide-budget", action="store_true",
                        help="Do not tell the player how many actions it has; the limit still applies.")
    parser.add_argument("--continue-from", type=Path, default=None,
                        help="A run that stopped early: the same board, files and move count, in a new conversation.")
    parser.add_argument("--restore-context", action="store_true",
                        help="With --continue-from: the parent's conversation goes on as it left it.")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.start_level < 1:
        parser.error("--start-level must be 1 or more")
    if args.max_turns < 0:
        parser.error("--max-turns must be 0 (automatic) or more")
    output = args.output_dir.resolve()
    if args.continue_from:  # the same game, settings and agent; a parent that finished its game is refused
        try:
            check_parent_config(args.continue_from, output, {
                "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id,
                "start_level": args.start_level, "stop_after_levels": args.stop_after_levels,
                "provider": args.provider, "agent": args.agent, "driver": "agent"})
            load_moves(args.continue_from, args.max_steps)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"error: {exc}") from exc
    output.mkdir(parents=True, exist_ok=True)
    (output / "run_config.json").write_text(json.dumps({
        "driver": "agent", "notes": args.notes, "condition": "baseline-plus" if args.notes else "baseline",
        "harness": args.agent,
        "provider": args.provider, "model": args.model, "reasoning_effort": args.effort, "game_id": args.game_id,
        "backend_url": args.backend_url, "max_steps": args.max_steps, "max_wall_seconds": args.max_wall_seconds,
        "max_turns": args.max_turns or turn_limit(args.max_steps),
        "start": args.start or None, "stop_after_levels": args.stop_after_levels or None,
        "start_level": args.start_level, "hide_budget": args.hide_budget, "temperature": args.temperature,
        "continuation_from": recorded_parent(output, args.continue_from) if args.continue_from else None,
        "restore_context": bool(args.continue_from and args.restore_context),
    }, indent=2), encoding="utf-8")
    env = None
    try:  # a level beyond the game's last one, or a game service without start levels
        env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url, start_level=args.start_level)
        result = play(env, output, agent=args.agent, model=args.model, effort=args.effort,
                      provider=args.provider, max_steps=args.max_steps, max_wall_seconds=args.max_wall_seconds,
                      harness_dir=args.harness_dir, max_turns=args.max_turns or None,
                      stop_after_levels=args.stop_after_levels, start_level=args.start_level,
                      hide_budget=args.hide_budget, temperature=args.temperature, parent=args.continue_from,
                      restore_context=args.restore_context)
    except (ValueError, RuntimeError) as exc:
        write_error(output, exc)
        raise SystemExit(f"error: {exc}") from exc
    except BaseException as exc:
        write_error(output, exc)
        raise
    finally:
        if hasattr(env, "close"):  # frees the game service's sessions
            env.close()
    print(f"levels_completed={result['levels_completed']} actions={result['action_count']} reason={result['reason']}")
    if result["status"] == "error":
        raise SystemExit(f"error: {result['error']}")


if __name__ == "__main__":
    main()

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import threading
from typing import Any, Callable
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from .catalog import GameCatalogEntry, build_catalog, resolve_game_entry
from .client import PuzzleScriptClient
from .scorecards import ScorecardStore


ACTION_IDS = {
    "RESET": 0,
    "ACTION1": 1,
    "ACTION2": 2,
    "ACTION3": 3,
    "ACTION4": 4,
    "ACTION5": 5,
    "ACTION7": 7,
}


def _arc_state(state: str) -> str:
    normalized = (state or "").upper()
    if normalized == "WIN":
        return "WIN"
    if normalized == "GAME_OVER":
        return "GAME_OVER"
    if normalized == "NOT_STARTED":
        return "NOT_STARTED"
    return "NOT_FINISHED"


def _available_actions(payload: dict[str, Any]) -> list[int]:
    mapped_actions = []
    for action_name in payload.get("available_actions") or []:
        action_id = ACTION_IDS.get(str(action_name).upper())
        if action_id is None or action_id == 0:
            continue
        mapped_actions.append(action_id)
    return mapped_actions or [1, 2, 3, 4, 5]


@dataclass
class SessionBinding:
    guid: str
    card_id: str
    game_id: str
    source_name: str
    session_id: str
    win_levels: int
    start_level: int | None = None
    start_level_index: int | None = None
    # Commands applied on this guid (the client's optional `seq`) and runtime /action calls (the
    # runtime's `seq`); the last response is kept so a retried command is answered without replaying it.
    seq: int = 0
    runtime_seq: int = 0
    last_command: tuple[str, dict[str, Any]] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class OpenScorecardRequest(BaseModel):
    source_url: str | None = None
    tags: list[str] = Field(default_factory=list)
    opaque: dict[str, Any] | None = None


class CloseScorecardRequest(BaseModel):
    card_id: str


class ResetRequest(BaseModel):
    game_id: str
    card_id: str
    guid: str | None = None
    # Raw index into the game's level list (message screens count); `level` is 1-based over playable levels.
    level_index: int | None = Field(default=None, ge=0)
    level: int | None = Field(default=None, ge=1)
    # Optional, with a guid: the number of commands already applied on it (see ActionRequest.seq).
    seq: int | None = Field(default=None, ge=0)


class ActionRequest(BaseModel):
    game_id: str
    guid: str
    reasoning: Any | None = None
    x: int | None = None
    y: int | None = None
    # Optional: the number of commands (actions and guid RESETs) already applied on this guid. A repeat of
    # the last applied seq with the same command returns the stored response instead of acting twice, so
    # a client may retry after a timeout; any other mismatch is a 409. X-Action-Seq reports the count.
    seq: int | None = Field(default=None, ge=0)


class StateSaveRequest(BaseModel):
    game_id: str
    guid: str


class StateRestoreRequest(StateSaveRequest):
    snapshot_id: str


def _games_root() -> Path:
    return Path(__file__).resolve().parents[1] / "games"


def _frame_response(
    payload: dict[str, Any], binding: SessionBinding, action_name: str
) -> dict[str, Any]:
    response = {
        "game_id": binding.game_id,
        "guid": binding.guid,
        "frame": payload.get("frame", []),
        "state": _arc_state(payload.get("state", "PLAYING")),
        "levels_completed": int(payload.get("levels_completed", 0)),
        "win_levels": binding.win_levels,
        "action_input": {"id": ACTION_IDS[action_name], "data": {}},
        "available_actions": _available_actions(payload),
        "legend": payload.get("legend", {}),
        "projection": payload.get("projection", {}),
    }
    rendered_frame = payload.get("rendered_frame")
    if rendered_frame:
        response["rendered_frame"] = rendered_frame
    if payload.get("again_truncated"):
        response["again_truncated"] = True
    return response


SEQ_LOST_ANSWER = (
    "This happens when a command was applied but its answer was lost (every retry failed) and a "
    "different command came next: the client no longer knows the game state. Start a new session "
    "(RESET without a guid)."
)
SESSION_GONE = (
    "The game session no longer exists in the runtime: its scorecard was closed, the runtime restarted, "
    "or it sat idle longer than PUZZLESCRIPT_SESSION_TTL_HOURS (default 24 h). "
    "Start a new session (RESET without a guid)."
)


def _advertise_seq(client: Any, http_response: Response, binding: SessionBinding) -> None:
    # Only when the runtime itself detects repeated commands: X-Action-Seq makes clients retry,
    # and a retry through to a runtime without that support could apply an action twice.
    if getattr(client, "supports_action_seq", False):
        http_response.headers["X-Action-Seq"] = str(binding.seq)


def _sequenced(
    client: Any,
    binding: SessionBinding,
    command: str,
    seq: int | None,
    http_response: Response,
    apply: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    with binding.lock:
        if seq is not None:
            last = binding.last_command
            if last is not None and seq == binding.seq - 1 and last[0] == command:
                _advertise_seq(client, http_response, binding)
                return last[1]
            if seq != binding.seq:
                raise HTTPException(
                    status_code=409,
                    detail=f"seq {seq} does not match the next command {binding.seq} of this guid. "
                    + SEQ_LOST_ANSWER,
                )
        result = apply()
        binding.seq += 1
        binding.last_command = (command, result) if seq is not None else None
        _advertise_seq(client, http_response, binding)
        return result


def _resolve_game_entry_or_404(
    catalog: list[GameCatalogEntry], game_id: str
) -> GameCatalogEntry:
    try:
        return resolve_game_entry(catalog, game_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Game not found") from exc


def create_app(
    *,
    catalog: list[GameCatalogEntry] | None = None,
    puzzlescript_client: PuzzleScriptClient | None = None,
) -> FastAPI:
    game_catalog = catalog or build_catalog(_games_root())
    only_game = os.getenv("PUZZLESCRIPT_ONLY_GAME_ID", "").strip()
    if only_game:
        game_catalog = [entry for entry in game_catalog if entry.game_id == only_game]
        if not game_catalog:
            raise ValueError(f"PuzzleScript game is not in the catalog: {only_game}")
    client = puzzlescript_client or PuzzleScriptClient()
    scorecards = ScorecardStore()
    sessions_by_guid: dict[str, SessionBinding] = {}

    def call_runtime(guid: str, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Runs a runtime call for a guid; a session the runtime no longer has drops the binding."""
        try:
            return call()
        except HTTPException as exc:
            if exc.status_code == 404 and str(exc.detail).startswith("Session not found"):
                sessions_by_guid.pop(guid, None)
                raise HTTPException(status_code=404, detail=SESSION_GONE) from exc
            raise

    app = FastAPI(
        title="PuzzleScript ARC Service",
        description="ARC-compatible PuzzleScript backend",
        version="1.0.0",
    )

    @app.get("/api/games")
    def games() -> list[dict[str, str]]:
        return [
            {"game_id": entry.game_id, "title": entry.title} for entry in game_catalog
        ]

    @app.get("/api/games/{game_id}")
    def game_info(game_id: str) -> dict[str, Any]:
        entry = _resolve_game_entry_or_404(game_catalog, game_id)
        return {"game_id": entry.game_id, "title": entry.title}

    @app.post("/api/scorecard/open")
    def open_scorecard(request: OpenScorecardRequest | None = None) -> dict[str, str]:
        payload = request or OpenScorecardRequest()
        card = scorecards.open(
            tags=payload.tags, source_url=payload.source_url, opaque=payload.opaque
        )
        return {"card_id": card.card_id}

    @app.get("/api/scorecard/{card_id}")
    def get_scorecard(card_id: str) -> dict[str, Any]:
        try:
            return scorecards.get(card_id).to_summary()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Scorecard not found") from exc

    @app.post("/api/scorecard/close")
    def close_scorecard(request: CloseScorecardRequest) -> dict[str, Any]:
        try:
            summary = scorecards.close(request.card_id).to_summary()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Scorecard not found") from exc
        # Free the card's game sessions; best effort, the card is closed either way
        # (a runtime from before /session/close answers 404).
        for guid in scorecards.release_runs(request.card_id):
            binding = sessions_by_guid.pop(guid, None)
            if binding is None:
                continue
            try:
                client.close_session(binding.session_id)
            except Exception:  # noqa: BLE001 - cleanup must not fail the close
                pass
        return summary

    @app.post("/api/cmd/RESET")
    def reset_command(request: ResetRequest, http_response: Response) -> dict[str, Any]:
        try:
            scorecards.require_open(request.card_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Scorecard not found") from exc

        entry = _resolve_game_entry_or_404(game_catalog, request.game_id)
        if request.guid:
            binding = sessions_by_guid.get(request.guid)
            if not binding:
                raise HTTPException(status_code=404, detail="Session guid not found")
            if binding.card_id != request.card_id:
                raise HTTPException(status_code=400, detail="card_id mismatch")
            if binding.game_id != entry.game_id:
                raise HTTPException(status_code=400, detail="game_id mismatch")
            # A guid RESET always returns to the level the session started on.
            if (request.level is not None and request.level != binding.start_level) or (
                request.level_index is not None
                and request.level_index != binding.start_level_index
            ):
                raise HTTPException(
                    status_code=400,
                    detail="A RESET with a guid returns to the session's start level; "
                    "open a new session (RESET without guid) for another level",
                )

            def apply_reset() -> dict[str, Any]:
                payload = call_runtime(request.guid, lambda: client.reset_session(
                    binding.session_id, seq=binding.runtime_seq))
                binding.runtime_seq += 1
                scorecards.update_run(
                    request.guid,
                    levels_completed=int(payload.get("levels_completed", 0)),
                    state=_arc_state(payload.get("state", "PLAYING")),
                    increment_resets=1,
                )
                return _frame_response(payload, binding, "RESET")

            return _sequenced(client, binding, "RESET", request.seq, http_response, apply_reset)

        if request.level is not None:
            if request.level_index is not None:
                raise HTTPException(
                    status_code=400, detail="Give level or level_index, not both"
                )
            payload = client.start_game(entry.source_name, level=request.level)
        elif request.level_index is None:
            payload = client.start_game(entry.source_name)
        else:
            payload = client.start_game(
                entry.source_name,
                level_index=request.level_index,
            )
        session_id = payload.get("sessionId")
        if not session_id:
            raise HTTPException(
                status_code=502, detail="PuzzleScript server did not return sessionId"
            )

        guid = str(uuid4())
        binding = SessionBinding(
            guid=guid,
            card_id=request.card_id,
            game_id=entry.game_id,
            source_name=entry.source_name,
            session_id=str(session_id),
            win_levels=int(payload.get("win_levels", 1)),
            start_level=request.level,
            start_level_index=request.level_index,
        )
        sessions_by_guid[guid] = binding
        scorecards.register_run(
            request.card_id,
            guid=guid,
            game_id=entry.game_id,
            session_id=binding.session_id,
            win_levels=binding.win_levels,
            levels_completed=int(payload.get("levels_completed", 0)),
            state=_arc_state(payload.get("state", "PLAYING")),
        )
        _advertise_seq(client, http_response, binding)
        return _frame_response(payload, binding, "RESET")

    @app.post("/api/cmd/{action_name}")
    def action_command(
        action_name: str, request: ActionRequest, http_response: Response
    ) -> dict[str, Any]:
        action = action_name.upper()
        if action == "ACTION6":
            raise HTTPException(
                status_code=400, detail="ACTION6 is not supported by PuzzleScript"
            )
        if action not in {
            "ACTION1",
            "ACTION2",
            "ACTION3",
            "ACTION4",
            "ACTION5",
            "ACTION7",
        }:
            raise HTTPException(
                status_code=400, detail=f"Unsupported action '{action}'"
            )

        binding = sessions_by_guid.get(request.guid)
        if not binding:
            raise HTTPException(status_code=404, detail="Session guid not found")
        try:
            scorecards.require_open_for_guid(request.guid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Scorecard not found") from exc
        if (
            binding.game_id
            != _resolve_game_entry_or_404(game_catalog, request.game_id).game_id
        ):
            raise HTTPException(status_code=400, detail="game_id mismatch")

        def apply_action() -> dict[str, Any]:
            payload = call_runtime(request.guid, lambda: client.apply_action(
                binding.session_id, action, seq=binding.runtime_seq))
            binding.runtime_seq += 1
            scorecards.update_run(
                request.guid,
                levels_completed=int(payload.get("levels_completed", 0)),
                state=_arc_state(payload.get("state", "PLAYING")),
                increment_actions=1,
            )
            return _frame_response(payload, binding, action)

        return _sequenced(client, binding, action, request.seq, http_response, apply_action)

    @app.post("/api/state/save")
    def save_state(request: StateSaveRequest) -> dict[str, str]:
        binding = sessions_by_guid.get(request.guid)
        if not binding or binding.game_id != request.game_id:
            raise HTTPException(status_code=404, detail="Session guid not found")
        try:
            scorecards.require_open_for_guid(request.guid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Scorecard not found") from exc
        payload = call_runtime(request.guid, lambda: client.save_state(binding.session_id))
        return {"snapshot_id": str(payload["snapshotId"])}

    @app.post("/api/state/restore")
    def restore_state(request: StateRestoreRequest) -> dict[str, Any]:
        binding = sessions_by_guid.get(request.guid)
        if not binding or binding.game_id != request.game_id:
            raise HTTPException(status_code=404, detail="Session guid not found")
        try:
            scorecards.require_open_for_guid(request.guid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Scorecard not found") from exc
        with binding.lock:
            payload = call_runtime(
                request.guid, lambda: client.restore_state(binding.session_id, request.snapshot_id)
            )
        scorecards.update_run(
            request.guid,
            levels_completed=int(payload.get("levels_completed", 0)),
            state=_arc_state(payload.get("state", "PLAYING")),
        )
        return _frame_response(payload, binding, "RESET")

    return app


app = create_app()

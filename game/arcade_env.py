import os
import time
from types import SimpleNamespace
from urllib.parse import urlparse

import requests
from arc_agi import Arcade, OperationMode
from arcengine import GameAction as ArcGameAction, GameState as ArcGameState

from game.base_env import BaseEnv
from game.types import (
    ActionInput,
    FrameData,
    GameAction,
    GameState,
    RenderedFrame,
)


def _to_namespace(value):
    if isinstance(value, dict):
        return SimpleNamespace(
            **{key: _to_namespace(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return [_to_namespace(item) for item in value]
    return value


def _to_plain(value):
    if isinstance(value, SimpleNamespace):
        return {key: _to_plain(item) for key, item in vars(value).items()}
    if isinstance(value, dict):
        return {str(key): _to_plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_to_plain(item) for item in value]
    return value


OFFICIAL_ARC_HOST = "three.arcprize.org"
RETRY_ATTEMPTS = 3
RETRY_STATUSES = {502, 503, 504}


def _is_official_arc_url(url: str) -> bool:
    try:
        return (urlparse(str(url or "").strip()).hostname or "") == OFFICIAL_ARC_HOST
    except ValueError:
        return False


def _normalize_legend(value) -> dict[int, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        try:
            value = vars(value)
        except TypeError:
            return {}
    legend: dict[int, str] = {}
    for raw_key, raw_name in value.items():
        try:
            key = int(raw_key)
        except (TypeError, ValueError):
            continue
        name = str(raw_name).strip()
        if name:
            legend[key] = name
    return legend


class LocalArcEnvironmentWrapper:
    """Direct local ARC-compatible HTTP wrapper that preserves extension fields.

    No API key is sent: the local service has none and ARC_API_KEY belongs to the official ARC only.
    A service that answers with X-Action-Seq gets a `seq` on every guid command; such commands (and
    restores) are retried after a timeout or a 502/503/504, because the service answers a repeated
    seq from its stored response instead of acting twice. Older services get no seq and no retries.
    """

    def __init__(
        self,
        game_id: str,
        base_url: str,
        api_key: str,
        http_session=None,
        start_level: int = 1,
    ) -> None:
        self.game_id = game_id
        self.base_url = base_url.rstrip("/")
        self.headers = {"Accept": "application/json"}
        self._session = http_session or requests.Session()
        self.start_level = start_level
        self._seq: int | None = None  # commands applied on the guid, as reported by the service
        self.scorecard_id: str | None = self._open_scorecard()
        self.guid: str | None = None

    def _request(self, method: str, path: str, payload: dict | None = None, *, retry: bool = False):
        attempts = RETRY_ATTEMPTS if retry else 1
        for attempt in range(attempts):
            last_attempt = attempt == attempts - 1
            try:
                response = self._session.request(
                    method,
                    f"{self.base_url}{path}",
                    json=payload,
                    headers=self.headers,
                    timeout=45,
                )
            except (requests.Timeout, requests.ConnectionError):
                if last_attempt:
                    raise
                time.sleep(attempt + 1)
                continue
            if response.status_code in RETRY_STATUSES and not last_attempt:
                time.sleep(attempt + 1)
                continue
            break
        seq = (getattr(response, "headers", None) or {}).get("X-Action-Seq")
        if seq is not None and response.status_code < 400:
            self._seq = int(seq)
        if response.status_code == 400:  # e.g. a start level beyond the game's last level
            try:
                detail = response.json().get("detail")
            except (ValueError, AttributeError):
                detail = None
            raise ValueError(f"{self.game_id}: {detail or response.text}")
        response.raise_for_status()
        return response.json()

    def _open_scorecard(self) -> str:
        payload = self._request("POST", "/api/scorecard/open", {})
        return str(payload["card_id"])

    def _sequenced(self, path: str, payload: dict):
        if self._seq is None:
            return self._request("POST", path, payload)
        return self._request("POST", path, {**payload, "seq": self._seq}, retry=True)

    def reset(self):
        payload = {"card_id": self.scorecard_id, "game_id": self.game_id}
        first = not self.guid
        if self.guid:
            payload["guid"] = self.guid
            frame = self._sequenced("/api/cmd/RESET", payload)
        else:
            if self.start_level > 1:  # later resets stay on the start level
                payload["level"] = self.start_level
            self._seq = None
            frame = self._request("POST", "/api/cmd/RESET", payload)
        if first and self.start_level > 1 and frame.get("levels_completed") != self.start_level - 1:
            # A game service started before start levels existed ignores the field and opens level 1.
            raise RuntimeError(
                f"{self.game_id}: asked for level {self.start_level} but the game service opened the board "
                f"after {frame.get('levels_completed')} completed levels; this game service predates start levels "
                "(use one started from the current code, see docs/research/per-level-interface.md)"
            )
        self.guid = str(frame.get("guid") or self.guid or "")
        return _to_namespace(frame)

    def step(self, action: GameAction, data: dict | None = None):
        if not self.guid:
            raise RuntimeError("Cannot step before reset")
        payload = {"game_id": self.game_id, "guid": self.guid}
        if data:
            payload.update(data)
        frame = self._sequenced(f"/api/cmd/{action.name}", payload)
        return _to_namespace(frame)

    def save_state(self) -> str:
        if not self.guid:
            raise RuntimeError("Cannot save state before reset")
        payload = self._request(
            "POST",
            "/api/state/save",
            {"game_id": self.game_id, "guid": self.guid},
        )
        return str(payload["snapshot_id"])

    def restore_state(self, snapshot_id: str):
        if not self.guid:
            raise RuntimeError("Cannot restore state before reset")
        frame = self._request(
            "POST",
            "/api/state/restore",
            {
                "game_id": self.game_id,
                "guid": self.guid,
                "snapshot_id": snapshot_id,
            },
            retry=self._seq is not None,  # restoring a snapshot twice gives the same board
        )
        return _to_namespace(frame)

    def close(self) -> None:
        """Close the scorecard; the service then frees its game sessions. Best effort, idempotent."""
        card_id, self.scorecard_id, self.guid = self.scorecard_id, None, None
        if not card_id:
            return
        try:
            self._request("POST", "/api/scorecard/close", {"card_id": card_id})
        except (requests.RequestException, ValueError):
            pass


class ArcadeEnv(BaseEnv):
    """Thin adapter from ARC toolkit environments to the local engine types."""

    def __init__(
        self,
        game_id: str,
        backend_url: str = "https://three.arcprize.org",
        api_key: str | None = None,
        render_mode: str | None = None,
        renderer=None,
        arcade_factory=Arcade,
        http_session=None,
        start_level: int = 1,
    ) -> None:
        """``start_level`` (1-based, local PuzzleScript only) opens the game at that playable level;
        resets return to it, and ``levels_completed`` counts the earlier levels as completed."""
        self.game_id = game_id
        self.backend_url = backend_url
        # ARC_API_KEY is only ever sent to the official ARC service.
        self.api_key = (
            api_key
            if api_key is not None
            else (os.getenv("ARC_API_KEY", "") if _is_official_arc_url(backend_url) else "")
        )
        self.render_mode = render_mode
        self.renderer = renderer
        self._render_step = 0
        self.arcade = None
        if arcade_factory is Arcade and not _is_official_arc_url(self.backend_url):
            self._env = LocalArcEnvironmentWrapper(
                self.game_id,
                self.backend_url,
                self.api_key,
                http_session=http_session,
                start_level=start_level,
            )
        elif start_level != 1:
            raise ValueError("A start level is supported only for local PuzzleScript games")
        else:
            self.arcade = arcade_factory(
                operation_mode=OperationMode.ONLINE,
                arc_base_url=self.backend_url,
                arc_api_key=self.api_key,
            )
            self._env = self.arcade.make(
                self.game_id,
                render_mode=self.render_mode,
            )
        if self._env is None:
            raise ValueError(f"Could not create ARC environment for {self.game_id}")
        self.session_id = self.game_id

    def _render_frame(self, frame_data) -> None:
        if self.renderer is None or frame_data is None:
            return
        self._render_step += 1
        self.renderer(self._render_step, frame_data)

    def _convert_state(self, state) -> GameState:
        normalized = getattr(state, "name", str(state or "")).upper()
        if state == ArcGameState.WIN or normalized == "WIN":
            return GameState.WIN
        if state == ArcGameState.GAME_OVER or normalized == "GAME_OVER":
            return GameState.GAME_OVER
        return GameState.PLAYING

    def _convert_action(self, action_value) -> GameAction:
        if isinstance(action_value, GameAction):
            return action_value
        if hasattr(action_value, "name"):
            return GameAction[str(getattr(action_value, "name"))]
        return GameAction(int(action_value))

    def _convert_rendered_frame(self, rendered_frame) -> RenderedFrame | None:
        if not rendered_frame:
            return None
        if isinstance(rendered_frame, RenderedFrame):
            return rendered_frame
        if isinstance(rendered_frame, dict):
            get_value = rendered_frame.get
        else:
            get_value = lambda key, default=None: getattr(
                rendered_frame, key, default
            )

        mime_type = get_value("mime_type")
        data_url = get_value("data_url")
        if not mime_type or not data_url:
            return None
        return RenderedFrame(
            mime_type=str(mime_type),
            data_url=str(data_url),
            width=get_value("width"),
            height=get_value("height"),
        )

    def _convert_frame(self, frame_data) -> FrameData:
        frame_layers = [
            layer.tolist() if hasattr(layer, "tolist") else layer
            for layer in getattr(frame_data, "frame", [])
        ]
        available_actions = []
        for action_id in getattr(frame_data, "available_actions", []):
            try:
                available_actions.append(self._convert_action(action_id))
            except (KeyError, ValueError, TypeError):
                continue

        action_input_data = getattr(frame_data, "action_input", None)
        action_input = (
            ActionInput(
                action=self._convert_action(getattr(action_input_data, "id", 0)),
                data=_to_plain(getattr(action_input_data, "data", None)) or {},
            )
            if action_input_data is not None
            else ActionInput(action=GameAction.RESET)
        )

        return FrameData(
            frame=frame_layers,
            state=self._convert_state(
                getattr(frame_data, "state", ArcGameState.NOT_FINISHED)
            ),
            levels_completed=int(getattr(frame_data, "levels_completed", 0)),
            game_id=getattr(frame_data, "game_id", self.game_id),
            win_levels=int(getattr(frame_data, "win_levels", 0)),
            guid=getattr(frame_data, "guid", "") or "",
            full_reset=bool(getattr(frame_data, "full_reset", False)),
            available_actions=available_actions,
            action_input=action_input,
            legend=_normalize_legend(getattr(frame_data, "legend", {})),
            projection=_to_plain(getattr(frame_data, "projection", {}) or {}),
            rendered_frame=self._convert_rendered_frame(
                getattr(frame_data, "rendered_frame", None)
            ),
        )

    def reset(self) -> FrameData:
        frame_data = self._env.reset()
        if frame_data is None:
            raise RuntimeError(f"Failed to reset ARC environment {self.game_id}")
        self._render_frame(frame_data)
        return self._convert_frame(frame_data)

    def step(self, action: GameAction, data: dict | None = None) -> FrameData:
        runtime_action = (
            action
            if isinstance(self._env, LocalArcEnvironmentWrapper)
            else ArcGameAction[action.name]
        )
        frame_data = self._env.step(runtime_action, data=data)
        if frame_data is None:
            raise RuntimeError(
                f"Failed to step ARC environment {self.game_id} with {action.name}"
            )
        self._render_frame(frame_data)
        return self._convert_frame(frame_data)

    def save_state(self) -> str:
        method = getattr(self._env, "save_state", None)
        if method is None:
            raise RuntimeError("This ARC environment does not support state checkpoints")
        return str(method())

    def restore_state(self, snapshot_id: str) -> FrameData:
        method = getattr(self._env, "restore_state", None)
        if method is None:
            raise RuntimeError("This ARC environment does not support state checkpoints")
        frame_data = method(snapshot_id)
        self._render_frame(frame_data)
        return self._convert_frame(frame_data)

    def close(self) -> None:
        """Close the scorecard this environment opened, which frees its sessions on the local service.
        Call it when the run ends; it is safe to call more than once."""
        if isinstance(self._env, LocalArcEnvironmentWrapper):
            self._env.close()
            return
        if getattr(self, "_closed", False):
            return
        self._closed = True
        close_scorecard = getattr(self.arcade, "close_scorecard", None)
        if close_scorecard is not None:
            close_scorecard()

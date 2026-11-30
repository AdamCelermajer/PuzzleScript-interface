import os
import time
from typing import Any

from fastapi import HTTPException
import requests


REQUEST_TIMEOUT = 30
RETRY_ATTEMPTS = 3
RETRY_STATUSES = {502, 503, 504}


class PuzzleScriptClient:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (
            base_url or os.getenv("PUZZLESCRIPT_SERVER_URL", "http://127.0.0.1:3543")
        ).rstrip("/")
        # Set once the runtime answers with X-Action-Seq: it then detects a repeated action
        # sequence number, so an action may be retried after a timeout without applying it twice.
        self.supports_action_seq = False

    def _send(self, method: str, url: str, payload: dict[str, Any] | None):
        if method.upper() == "GET":
            return requests.request(method, url, params=payload, timeout=REQUEST_TIMEOUT)
        return requests.request(method, url, json=payload, timeout=REQUEST_TIMEOUT)

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        retry: bool = False,
    ) -> dict[str, Any]:
        """``retry`` only for requests that are safe to repeat (reads, restore, sequenced actions)."""
        url = f"{self.base_url}{path}"
        attempts = RETRY_ATTEMPTS if retry else 1
        for attempt in range(attempts):
            last_attempt = attempt == attempts - 1
            try:
                response = self._send(method, url, payload)
            except requests.RequestException as exc:
                if not last_attempt:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise HTTPException(
                    status_code=502,
                    detail=f"PuzzleScript backend request failed: {exc}",
                ) from exc
            if response.status_code in RETRY_STATUSES and not last_attempt:
                time.sleep(0.5 * (attempt + 1))
                continue
            break

        if response.headers.get("X-Action-Seq") is not None:
            self.supports_action_seq = True

        if response.status_code >= 400:
            detail = response.text
            try:
                data = response.json()
                if isinstance(data, dict) and "error" in data:
                    detail = str(data["error"])
            except ValueError:
                pass
            raise HTTPException(status_code=response.status_code, detail=detail)

        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("PuzzleScript server returned a non-object response")
        return data

    def start_game(
        self,
        source_name: str,
        *,
        level_index: int | None = None,
        level: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"gameName": source_name}
        if level_index is not None:
            payload["levelIndex"] = level_index
        if level is not None:
            payload["level"] = level
        return self._request("POST", "/init", payload)

    def _action(self, session_id: str, action_name: str, seq: int | None) -> dict[str, Any]:
        payload: dict[str, Any] = {"sessionId": session_id, "action": action_name}
        if seq is not None:
            payload["seq"] = seq
        return self._request(
            "POST", "/action", payload, retry=seq is not None and self.supports_action_seq
        )

    def reset_session(self, session_id: str, *, seq: int | None = None) -> dict[str, Any]:
        return self._action(session_id, "RESET", seq)

    def apply_action(
        self, session_id: str, action_name: str, *, seq: int | None = None
    ) -> dict[str, Any]:
        return self._action(session_id, action_name, seq)

    def observe(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", "/observe", {"sessionId": session_id}, retry=True)

    def save_state(self, session_id: str) -> dict[str, Any]:
        return self._request("POST", "/snapshot", {"sessionId": session_id})

    def restore_state(self, session_id: str, snapshot_id: str) -> dict[str, Any]:
        # Restoring the same snapshot twice gives the same board, so a retry is safe.
        return self._request(
            "POST",
            "/restore",
            {"sessionId": session_id, "snapshotId": snapshot_id},
            retry=True,
        )

    def close_session(self, session_id: str) -> dict[str, Any]:
        return self._request("POST", "/session/close", {"sessionId": session_id})

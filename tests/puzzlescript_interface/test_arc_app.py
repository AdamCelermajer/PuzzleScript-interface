import os
import sys
import unittest

from arcengine import FrameData
from fastapi import HTTPException
from fastapi.testclient import TestClient


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from puzzlescript_interface.api.app import create_app  # type: ignore[import-not-found]
from puzzlescript_interface.api.catalog import (  # type: ignore[import-not-found]
    GameCatalogEntry,
)


class FakePuzzleScriptClient:
    def __init__(self) -> None:
        self.supports_action_seq = True  # a runtime that detects repeated seqs
        self.started_games: list[str] = []
        self.started_levels: list[int | None] = []
        self.started_playable_levels: list[int | None] = []
        self.actions: list[tuple[str, str]] = []
        self.seqs: list[int | None] = []
        self.closed_sessions: list[str] = []
        self.fail_next_start: tuple[int, str] | None = None

    def start_game(
        self,
        source_name: str,
        *,
        level_index: int | None = None,
        level: int | None = None,
    ) -> dict:
        if self.fail_next_start is not None:
            status_code, detail = self.fail_next_start
            self.fail_next_start = None
            raise HTTPException(status_code=status_code, detail=detail)
        self.started_games.append(source_name)
        self.started_levels.append(level_index)
        self.started_playable_levels.append(level)
        return {
            "sessionId": "ps-session-1",
            "frame": [[[0, 1], [1, 0]]],
            "rendered_frame": {
                "mime_type": "image/png",
                "data_url": "data:image/png;base64,iVBORw0KGgo=",
                "width": 10,
                "height": 10,
            },
            "state": "PLAYING",
            "levels_completed": 0,
            "win_levels": 2,
            "legend": {0: "Background", 2: "Player", 4: "Crate + Target"},
            "available_actions": [
                "ACTION1",
                "ACTION2",
                "ACTION3",
                "ACTION4",
                "ACTION5",
                "ACTION7",
            ],
        }

    def reset_session(self, session_id: str, *, seq: int | None = None) -> dict:
        self.seqs.append(seq)
        return {
            "frame": [[[0, 1], [1, 0]]],
            "state": "PLAYING",
            "levels_completed": 0,
            "win_levels": 2,
            "legend": {0: "Background", 2: "Player", 4: "Crate + Target"},
            "available_actions": [
                "ACTION1",
                "ACTION2",
                "ACTION3",
                "ACTION4",
                "ACTION5",
                "ACTION7",
            ],
        }

    def apply_action(self, session_id: str, action_name: str, *, seq: int | None = None) -> dict:
        self.actions.append((session_id, action_name))
        self.seqs.append(seq)
        return {
            "frame": [[[1, 0], [0, 1]]],
            "state": "PLAYING",
            "levels_completed": 1,
            "win_levels": 2,
            "legend": {0: "Background", 2: "Player", 4: "Crate + Target"},
            "available_actions": [
                "ACTION1",
                "ACTION2",
                "ACTION3",
                "ACTION4",
                "ACTION5",
                "ACTION7",
            ],
        }

    def close_session(self, session_id: str) -> dict:
        self.closed_sessions.append(session_id)
        return {"closed": True}

    def save_state(self, session_id: str) -> dict:
        return {"snapshotId": "snap-1"}

    def restore_state(self, session_id: str, snapshot_id: str) -> dict:
        return {"frame": [[[0, 1], [1, 0]]], "state": "WIN", "levels_completed": 2, "win_levels": 2,
                "available_actions": ["ACTION1"]}

    def observe(self, session_id: str) -> dict:
        return {
            "frame": [[[1, 0], [0, 1]]],
            "state": "PLAYING",
            "levels_completed": 1,
            "win_levels": 2,
            "legend": {0: "Background", 2: "Player", 4: "Crate + Target"},
            "available_actions": [
                "ACTION1",
                "ACTION2",
                "ACTION3",
                "ACTION4",
                "ACTION5",
                "ACTION7",
            ],
        }


class ArcServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = [
            GameCatalogEntry(
                game_id="ps_sokoban_basic-v1",
                title="sokoban-basic",
                source_name="ps_sokoban_basic-v1",
                file_path=os.path.join(
                    ROOT,
                    "puzzlescript_interface",
                    "games",
                    "ps_sokoban_basic-v1",
                    "script.txt",
                ),
            ),
            GameCatalogEntry(
                game_id="ps_midas-v1",
                title="midas",
                source_name="ps_midas-v1",
                file_path=os.path.join(
                    ROOT,
                    "puzzlescript_interface",
                    "games",
                    "ps_midas-v1",
                    "script.txt",
                ),
            ),
        ]
        self.fake_client = FakePuzzleScriptClient()
        self.client = TestClient(
            create_app(catalog=self.catalog, puzzlescript_client=self.fake_client)
        )

    def test_games_endpoint_returns_public_arc_safe_game_ids(self) -> None:
        response = self.client.get("/api/games")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {"game_id": "ps_sokoban_basic-v1", "title": "sokoban-basic"},
                {"game_id": "ps_midas-v1", "title": "midas"},
            ],
        )

    def test_default_games_endpoint_uses_public_arc_safe_ids(self) -> None:
        client = TestClient(create_app())

        response = client.get("/api/games")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            {"game_id": "ps_sokoban_basic-v1", "title": "sokoban-basic"},
            response.json(),
        )
        self.assertNotIn(
            {"game_id": "ps_bouncers-v1", "title": "bouncers"},
            response.json(),
        )

    def test_game_info_endpoint_accepts_public_id_stem_lookup(self) -> None:
        response = self.client.get("/api/games/ps_sokoban_basic")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["game_id"], "ps_sokoban_basic-v1")
        self.assertEqual(response.json()["title"], "sokoban-basic")

    def test_game_info_endpoint_accepts_legacy_folder_name_lookup(self) -> None:
        response = self.client.get("/api/games/sokoban-basic")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["game_id"], "ps_sokoban_basic-v1")
        self.assertEqual(response.json()["title"], "sokoban-basic")

    def test_scorecard_lifecycle_tracks_reset_and_actions(self) -> None:
        open_response = self.client.post(
            "/api/scorecard/open", json={"tags": ["local"]}
        )
        self.assertEqual(open_response.status_code, 200)
        card_id = open_response.json()["card_id"]

        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        self.assertEqual(reset_response.status_code, 200)
        reset_body = reset_response.json()
        FrameData.model_validate(reset_body)
        self.assertEqual(self.fake_client.started_games, ["ps_sokoban_basic-v1"])
        self.assertEqual(reset_body["game_id"], "ps_sokoban_basic-v1")
        self.assertEqual(reset_body["available_actions"], [1, 2, 3, 4, 5, 7])
        self.assertEqual(reset_body["legend"]["2"], "Player")
        self.assertEqual(reset_body["legend"]["4"], "Crate + Target")
        self.assertEqual(reset_body["rendered_frame"]["mime_type"], "image/png")
        self.assertTrue(
            reset_body["rendered_frame"]["data_url"].startswith(
                "data:image/png;base64,"
            )
        )

        guid = reset_body["guid"]
        action_response = self.client.post(
            "/api/cmd/ACTION1",
            json={
                "game_id": "ps_sokoban_basic-v1",
                "guid": guid,
                "reasoning": {"policy": "test"},
            },
        )
        self.assertEqual(action_response.status_code, 200)
        action_body = action_response.json()
        FrameData.model_validate(action_body)
        self.assertEqual(self.fake_client.actions, [("ps-session-1", "ACTION1")])

        scorecard_response = self.client.get(f"/api/scorecard/{card_id}")
        self.assertEqual(scorecard_response.status_code, 200)
        scorecard_body = scorecard_response.json()
        self.assertEqual(scorecard_body["total_actions"], 1)
        self.assertEqual(scorecard_body["total_environments"], 1)
        self.assertEqual(scorecard_body["total_levels"], 2)
        self.assertEqual(scorecard_body["tags"], ["local"])

        close_response = self.client.post(
            "/api/scorecard/close", json={"card_id": card_id}
        )
        self.assertEqual(close_response.status_code, 200)
        self.assertIn("published_at", close_response.json())

    def test_reset_command_accepts_public_id_stem_lookup(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]

        response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["game_id"], "ps_sokoban_basic-v1")
        self.assertEqual(self.fake_client.started_games[-1], "ps_sokoban_basic-v1")

    def test_reset_command_can_start_at_a_catalog_reference_level(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]

        response = self.client.post(
            "/api/cmd/RESET",
            json={
                "card_id": card_id,
                "game_id": "ps_sokoban_basic-v1",
                "level_index": 2,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.fake_client.started_levels[-1], 2)

    def test_reset_command_can_start_at_a_playable_level(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        body = {"card_id": card_id, "game_id": "ps_sokoban_basic-v1", "level": 3}

        self.assertEqual(self.client.post("/api/cmd/RESET", json=body).status_code, 200)
        self.assertEqual(self.fake_client.started_playable_levels[-1], 3)
        self.assertEqual(self.client.post("/api/cmd/RESET", json={**body, "level_index": 1}).status_code, 400)
        self.assertEqual(self.client.post("/api/cmd/RESET", json={**body, "level": 0}).status_code, 422)
        self.fake_client.fail_next_start = (400, "level must be between 1 and 2, not 3.")
        response = self.client.post("/api/cmd/RESET", json=body)
        self.assertEqual(response.status_code, 400)
        self.assertIn("between 1 and 2", response.json()["detail"])

    def test_extended_visible_texture_ids_and_dictionary_survive_public_api(self) -> None:
        from unittest.mock import patch
        payload = self.fake_client.start_game("ps_sokoban_basic-v1")
        payload["frame"] = [[[0, 128, 65535]]]
        payload["projection"] = {
            "mode": "visible-cell-v1", "max_combinations": 65536,
            "patterns": {"65535": [[[1, 2, 3, 255]]]},
        }
        card = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        with patch.object(self.fake_client, "start_game", return_value=payload):
            response = self.client.post("/api/cmd/RESET", json={
                "card_id": card, "game_id": "ps_sokoban_basic-v1",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["frame"], payload["frame"])
        self.assertEqual(response.json()["projection"], payload["projection"])

    def test_action_command_accepts_legacy_folder_name_lookup(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]

        response = self.client.post(
            "/api/cmd/ACTION1",
            json={"game_id": "sokoban-basic", "guid": guid},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.fake_client.actions[-1], ("ps-session-1", "ACTION1"))

    def test_reset_command_rejects_unknown_game_id_cleanly(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]

        response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_missing-v1"},
        )

        self.assertEqual(response.status_code, 404)

    def test_action_command_rejects_unknown_game_id_cleanly(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]

        response = self.client.post(
            "/api/cmd/ACTION1",
            json={"game_id": "ps_missing-v1", "guid": guid},
        )

        self.assertEqual(response.status_code, 404)

    def test_action6_is_rejected(self) -> None:
        open_response = self.client.post("/api/scorecard/open", json={})
        card_id = open_response.json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]

        response = self.client.post(
            "/api/cmd/ACTION6",
            json={"game_id": "ps_sokoban_basic-v1", "guid": guid},
        )

        self.assertEqual(response.status_code, 400)

    def test_action7_is_forwarded_to_the_backend(self) -> None:
        open_response = self.client.post("/api/scorecard/open", json={})
        card_id = open_response.json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]

        response = self.client.post(
            "/api/cmd/ACTION7",
            json={"game_id": "ps_sokoban_basic-v1", "guid": guid},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.fake_client.actions[-1], ("ps-session-1", "ACTION7"))

    def test_closed_scorecards_reject_new_resets(self) -> None:
        open_response = self.client.post("/api/scorecard/open", json={})
        card_id = open_response.json()["card_id"]

        close_response = self.client.post(
            "/api/scorecard/close", json={"card_id": card_id}
        )
        self.assertEqual(close_response.status_code, 200)

        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )

        self.assertEqual(reset_response.status_code, 404)

    def test_guid_reset_requires_matching_card_id(self) -> None:
        first_card = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        second_card = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": first_card, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]

        mismatched_reset = self.client.post(
            "/api/cmd/RESET",
            json={
                "card_id": second_card,
                "game_id": "ps_sokoban_basic-v1",
                "guid": guid,
            },
        )

        self.assertEqual(mismatched_reset.status_code, 400)

    def test_guid_reset_requires_matching_game_id(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]

        mismatched_reset = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_midas-v1", "guid": guid},
        )

        self.assertEqual(mismatched_reset.status_code, 400)

    def test_actions_after_scorecard_close_are_rejected_cleanly(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]
        close_response = self.client.post(
            "/api/scorecard/close", json={"card_id": card_id}
        )
        self.assertEqual(close_response.status_code, 200)

        action_response = self.client.post(
            "/api/cmd/ACTION1",
            json={"game_id": "ps_sokoban_basic-v1", "guid": guid},
        )

        self.assertEqual(action_response.status_code, 404)

    def test_backend_http_failures_are_preserved_in_arc_service_responses(self) -> None:
        self.fake_client.fail_next_start = (404, 'Game "missing" not found.')
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]

        response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertIn('Game "missing" not found.', response.json()["detail"])

    def test_game_over_runs_do_not_count_as_completed(self) -> None:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        reset_response = self.client.post(
            "/api/cmd/RESET",
            json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"},
        )
        guid = reset_response.json()["guid"]
        self.fake_client.apply_action = lambda session_id, action_name, **kwargs: {
            "frame": [[[1, 0], [0, 1]]],
            "state": "GAME_OVER",
            "levels_completed": 0,
            "win_levels": 2,
            "available_actions": ["ACTION1", "ACTION2", "ACTION3", "ACTION4"],
        }

        action_response = self.client.post(
            "/api/cmd/ACTION1",
            json={"game_id": "ps_sokoban_basic-v1", "guid": guid},
        )
        self.assertEqual(action_response.status_code, 200)

        scorecard_response = self.client.get(f"/api/scorecard/{card_id}")
        scorecard_body = scorecard_response.json()
        self.assertEqual(scorecard_body["total_environments_completed"], 0)
        self.assertEqual(scorecard_body["total_levels_completed"], 0)

    def _start(self, **extra) -> tuple[str, str]:
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        response = self.client.post(
            "/api/cmd/RESET", json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1", **extra}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Action-Seq"], "0")
        return card_id, response.json()["guid"]

    def test_a_win_survives_a_later_reset_on_the_scorecard(self) -> None:
        card_id, guid = self._start()
        self.fake_client.apply_action = lambda session_id, action_name, **kwargs: {
            "frame": [[[1]]], "state": "WIN", "levels_completed": 2, "win_levels": 2,
            "available_actions": ["ACTION1"],
        }
        self.client.post("/api/cmd/ACTION1", json={"game_id": "ps_sokoban_basic-v1", "guid": guid})
        reset = self.client.post(
            "/api/cmd/RESET", json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1", "guid": guid}
        )
        self.assertEqual(reset.json()["levels_completed"], 0)  # the frame itself is not changed
        summary = self.client.get(f"/api/scorecard/{card_id}").json()
        self.assertEqual(summary["total_environments_completed"], 1)
        self.assertEqual(summary["total_levels_completed"], 2)
        run = summary["environments"][0]["runs"][0]
        self.assertEqual((run["completed"], run["levels_completed"], run["state"]), (True, 2, "NOT_FINISHED"))

    def test_restore_updates_the_scorecard(self) -> None:
        card_id, guid = self._start()
        snapshot = self.client.post("/api/state/save", json={"game_id": "ps_sokoban_basic-v1", "guid": guid})
        restored = self.client.post(
            "/api/state/restore",
            json={"game_id": "ps_sokoban_basic-v1", "guid": guid, **snapshot.json()},
        )
        self.assertEqual(restored.status_code, 200)
        summary = self.client.get(f"/api/scorecard/{card_id}").json()
        self.assertEqual(summary["total_levels_completed"], 2)
        self.assertEqual(summary["total_environments_completed"], 1)

    def test_closing_a_scorecard_frees_its_sessions(self) -> None:
        card_id, guid = self._start()
        self.assertEqual(self.client.post("/api/scorecard/close", json={"card_id": card_id}).status_code, 200)
        self.assertEqual(self.fake_client.closed_sessions, ["ps-session-1"])
        action = self.client.post("/api/cmd/ACTION1", json={"game_id": "ps_sokoban_basic-v1", "guid": guid})
        self.assertEqual(action.status_code, 404)
        self.assertEqual(self.client.get(f"/api/scorecard/{card_id}").status_code, 200)

    def test_close_succeeds_when_the_runtime_cannot_free_sessions(self) -> None:
        card_id, _guid = self._start()

        def refuse(session_id: str) -> dict:
            raise HTTPException(status_code=404, detail="Cannot POST /session/close")

        self.fake_client.close_session = refuse
        self.assertEqual(self.client.post("/api/scorecard/close", json={"card_id": card_id}).status_code, 200)

    def test_guid_reset_rejects_a_different_start_level(self) -> None:
        card_id, guid = self._start(level_index=2)
        body = {"card_id": card_id, "game_id": "ps_sokoban_basic-v1", "guid": guid}
        self.assertEqual(self.client.post("/api/cmd/RESET", json={**body, "level_index": 2}).status_code, 200)
        self.assertEqual(self.client.post("/api/cmd/RESET", json={**body, "level_index": 3}).status_code, 400)
        self.assertEqual(self.client.post("/api/cmd/RESET", json={**body, "level": 2}).status_code, 400)
        self.assertEqual(self.client.post("/api/cmd/RESET", json=body).status_code, 200)

    def test_a_repeated_seq_is_answered_without_acting_twice(self) -> None:
        _card_id, guid = self._start()
        body = {"game_id": "ps_sokoban_basic-v1", "guid": guid}
        first = self.client.post("/api/cmd/ACTION1", json={**body, "seq": 0})
        again = self.client.post("/api/cmd/ACTION1", json={**body, "seq": 0})
        self.assertEqual(first.json(), again.json())
        self.assertEqual((first.headers["X-Action-Seq"], again.headers["X-Action-Seq"]), ("1", "1"))
        self.assertEqual(len(self.fake_client.actions), 1)
        self.assertEqual(self.client.post("/api/cmd/ACTION2", json={**body, "seq": 0}).status_code, 409)
        self.assertEqual(self.client.post("/api/cmd/ACTION2", json={**body, "seq": 5}).status_code, 409)
        self.assertEqual(self.client.post("/api/cmd/ACTION2", json={**body, "seq": 1}).status_code, 200)
        self.assertEqual(self.fake_client.seqs, [0, 1])  # runtime sequence numbers
        summary = self.client.get(f"/api/scorecard/{_card_id}").json()
        self.assertEqual(summary["total_actions"], 2)

    def test_no_seq_header_in_front_of_a_runtime_without_seq_support(self) -> None:
        self.fake_client.supports_action_seq = False
        card_id = self.client.post("/api/scorecard/open", json={}).json()["card_id"]
        reset = self.client.post("/api/cmd/RESET", json={"card_id": card_id, "game_id": "ps_sokoban_basic-v1"})
        action = self.client.post(
            "/api/cmd/ACTION1", json={"game_id": "ps_sokoban_basic-v1", "guid": reset.json()["guid"]}
        )
        self.assertNotIn("X-Action-Seq", reset.headers)
        self.assertNotIn("X-Action-Seq", action.headers)

    def test_an_expired_runtime_session_drops_the_guid_with_a_clear_error(self) -> None:
        _card_id, guid = self._start()

        def gone(session_id, action_name, **kwargs):
            raise HTTPException(status_code=404, detail="Session not found (closed, or idle longer than ...)")

        self.fake_client.apply_action = gone
        body = {"game_id": "ps_sokoban_basic-v1", "guid": guid}
        first = self.client.post("/api/cmd/ACTION1", json=body)
        self.assertEqual(first.status_code, 404)
        self.assertIn("PUZZLESCRIPT_SESSION_TTL_HOURS", first.json()["detail"])
        second = self.client.post("/api/cmd/ACTION1", json=body)
        self.assertEqual(second.json()["detail"], "Session guid not found")

    def test_truncated_again_chains_are_reported(self) -> None:
        _card_id, guid = self._start()
        self.fake_client.apply_action = lambda session_id, action_name, **kwargs: {
            "frame": [[[1]]], "state": "PLAYING", "levels_completed": 0, "again_truncated": True,
        }
        body = self.client.post("/api/cmd/ACTION1", json={"game_id": "ps_sokoban_basic-v1", "guid": guid}).json()
        self.assertTrue(body["again_truncated"])


if __name__ == "__main__":
    unittest.main()

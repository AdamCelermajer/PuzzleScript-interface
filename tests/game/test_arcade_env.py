import os
import sys
import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import patch

import requests

from arcengine import GameAction as ArcGameAction, GameState as ArcGameState
import numpy as np


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from game.arcade_env import ArcadeEnv, _is_official_arc_url  # type: ignore[import-not-found]
from game.types import GameAction, GameState  # type: ignore[import-not-found]


@dataclass
class FakeActionInput:
    id: int
    data: dict


@dataclass
class FakeFrameDataRaw:
    game_id: str
    frame: list
    state: ArcGameState
    levels_completed: int
    win_levels: int
    action_input: FakeActionInput
    guid: str
    full_reset: bool
    available_actions: list[int]
    rendered_frame: dict | None = None


class FakeEnvironmentWrapper:
    def __init__(self) -> None:
        self.stepped_actions: list[ArcGameAction] = []
        self.reset_calls = 0

    def reset(self) -> FakeFrameDataRaw:
        self.reset_calls += 1
        return FakeFrameDataRaw(
            game_id="ps_sokoban_basic-v1",
            frame=[np.array([[0, 1], [1, 0]], dtype=np.int8)],
            state=ArcGameState.NOT_FINISHED,
            levels_completed=0,
            win_levels=2,
            action_input=FakeActionInput(id=ArcGameAction.RESET, data={}),
            guid="guid-1",
            full_reset=True,
            available_actions=[1, 2, 7],
        )

    def step(
        self, action: ArcGameAction, data=None, reasoning=None
    ) -> FakeFrameDataRaw:
        self.stepped_actions.append(action)
        return FakeFrameDataRaw(
            game_id="ps_sokoban_basic-v1",
            frame=[np.array([[1, 0], [0, 1]], dtype=np.int8)],
            state=ArcGameState.WIN,
            levels_completed=2,
            win_levels=2,
            action_input=FakeActionInput(id=action, data=data or {}),
            guid="guid-1",
            full_reset=False,
            available_actions=[7],
        )


class FakeArcade:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.wrapper = FakeEnvironmentWrapper()
        self.make_calls: list[tuple[str, dict]] = []

    def make(self, game_id: str, **kwargs):
        self.make_calls.append((game_id, kwargs))
        return self.wrapper


class FakeHttpResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self.payload


class FakeHttpSession:
    def __init__(self, levels_completed: int = 0) -> None:
        self.requests: list[tuple[str, str, dict]] = []
        self.levels_completed = levels_completed

    def request(self, method: str, url: str, **kwargs):
        self.requests.append((method, url, kwargs))
        if url.endswith("/api/scorecard/open"):
            return FakeHttpResponse({"card_id": "card-1"})
        if url.endswith("/api/cmd/RESET"):
            return FakeHttpResponse(
                {
                    "game_id": "ps_sokoban_basic-v1",
                    "guid": "guid-1",
                    "frame": [[[0, 1], [1, 0]]],
                    "state": "NOT_FINISHED",
                    "levels_completed": self.levels_completed,
                    "win_levels": 2,
                    "action_input": {"id": 0, "data": {}},
                    "available_actions": [1, 2, 7],
                    "rendered_frame": {
                        "mime_type": "image/png",
                        "data_url": "data:image/png;base64,iVBORw0KGgo=",
                        "width": 10,
                        "height": 10,
                    },
                }
            )
        raise AssertionError(f"Unexpected request: {method} {url}")


class ArcadeEnvTests(unittest.TestCase):
    def test_reset_uses_arcade_wrapper_and_converts_actions(self) -> None:
        env = ArcadeEnv(
            game_id="ps_sokoban_basic-v1",
            backend_url="http://localhost:8000",
            api_key="local-dev",
            arcade_factory=FakeArcade,
        )

        frame = env.reset()

        self.assertEqual(frame.state, GameState.PLAYING)
        self.assertEqual(frame.guid, "guid-1")
        self.assertEqual(frame.frame, [[[0, 1], [1, 0]]])
        self.assertEqual(
            frame.available_actions,
            [GameAction.ACTION1, GameAction.ACTION2, GameAction.ACTION7],
        )
        self.assertEqual(env._env.reset_calls, 1)

    def test_init_does_not_keep_wrapper_auto_reset_as_visible_turn(self) -> None:
        env = ArcadeEnv(
            game_id="ps_sokoban_basic-v1",
            backend_url="http://localhost:8000",
            api_key="local-dev",
            arcade_factory=FakeArcade,
        )

        self.assertEqual(env._env.reset_calls, 0)

    def test_step_forwards_arcengine_actions_and_maps_terminal_state(self) -> None:
        env = ArcadeEnv(
            game_id="ps_sokoban_basic-v1",
            backend_url="http://localhost:8000",
            api_key="local-dev",
            arcade_factory=FakeArcade,
        )
        env.reset()

        frame = env.step(GameAction.ACTION3)

        self.assertEqual(frame.state, GameState.WIN)
        self.assertEqual(env._env.stepped_actions, [ArcGameAction.ACTION3])
        self.assertEqual(frame.action_input.action, GameAction.ACTION3)

    def test_step_forwards_click_data(self) -> None:
        env = ArcadeEnv(
            game_id="ps_sokoban_basic-v1",
            backend_url="http://localhost:8000",
            api_key="local-dev",
            arcade_factory=FakeArcade,
        )
        env.reset()

        frame = env.step(GameAction.ACTION6, data={"x": 1, "y": 0})

        self.assertEqual(env._env.stepped_actions, [ArcGameAction.ACTION6])
        self.assertEqual(frame.action_input.data, {"x": 1, "y": 0})

    def test_renderer_is_forwarded_to_arcade_make(self) -> None:
        renderer = lambda steps, frame_data: None

        env = ArcadeEnv(
            game_id="ps_sokoban_basic-v1",
            backend_url="http://localhost:8000",
            api_key="local-dev",
            arcade_factory=FakeArcade,
            renderer=renderer,
        )

        self.assertEqual(
            env.arcade.make_calls[0],
            ("ps_sokoban_basic-v1", {"render_mode": None}),
        )

    def test_convert_frame_preserves_optional_rendered_frame(self) -> None:
        env = ArcadeEnv.__new__(ArcadeEnv)
        env.game_id = "ps_sokoban_basic-v1"
        raw = FakeFrameDataRaw(
            game_id="ps_sokoban_basic-v1",
            frame=[np.array([[0]], dtype=np.int8)],
            state=ArcGameState.NOT_FINISHED,
            levels_completed=0,
            win_levels=1,
            action_input=FakeActionInput(id=ArcGameAction.RESET, data={}),
            guid="guid-1",
            full_reset=True,
            available_actions=[1],
            rendered_frame={
                "mime_type": "image/png",
                "data_url": "data:image/png;base64,iVBORw0KGgo=",
                "width": 10,
                "height": 10,
            },
        )

        converted = env._convert_frame(raw)

        self.assertIsNotNone(converted.rendered_frame)
        self.assertEqual(converted.rendered_frame.mime_type, "image/png")
        self.assertTrue(
            converted.rendered_frame.data_url.startswith("data:image/png;base64,")
        )
        self.assertEqual(converted.rendered_frame.width, 10)
        self.assertEqual(converted.rendered_frame.height, 10)

    def test_convert_frame_preserves_numeric_legend(self) -> None:
        env = ArcadeEnv.__new__(ArcadeEnv)
        env.game_id = "demo"
        converted = env._convert_frame(
            SimpleNamespace(
                frame=[[[0, 2, 4]]],
                state=ArcGameState.NOT_FINISHED,
                levels_completed=0,
                game_id="demo",
                win_levels=1,
                guid="guid",
                full_reset=False,
                available_actions=[1],
                action_input=SimpleNamespace(id=0, data={}),
                legend=SimpleNamespace(**{"0": "Background", "2": "Player", "4": "Crate + Target"}),
                projection={},
                rendered_frame=None,
            )
        )

        self.assertEqual(
            converted.legend,
            {0: "Background", 2: "Player", 4: "Crate + Target"},
        )

    def test_local_backend_preserves_rendered_frame_without_arc_toolkit(self) -> None:
        session = FakeHttpSession()
        env = ArcadeEnv(
            game_id="ps_sokoban_basic-v1",
            backend_url="http://127.0.0.1:8601",
            api_key="local-dev",
            http_session=session,
        )

        frame = env.reset()

        self.assertIsNotNone(frame.rendered_frame)
        self.assertEqual(frame.rendered_frame.mime_type, "image/png")
        self.assertEqual(frame.rendered_frame.width, 10)
        self.assertEqual(frame.rendered_frame.height, 10)
        self.assertTrue(
            any(url.endswith("/api/cmd/RESET") for _method, url, _kwargs in session.requests)
        )

    def test_start_level_is_sent_on_the_first_reset_only(self) -> None:
        session = FakeHttpSession(levels_completed=1)
        env = ArcadeEnv(game_id="ps_sokoban_basic-v1", backend_url="http://127.0.0.1:8601", api_key="local-dev",
                        http_session=session, start_level=2)

        self.assertEqual(env.reset().levels_completed, 1)
        env.reset()

        resets = [kwargs["json"] for _method, url, kwargs in session.requests if url.endswith("/api/cmd/RESET")]
        self.assertEqual(resets[0], {"card_id": "card-1", "game_id": "ps_sokoban_basic-v1", "level": 2})
        self.assertEqual(resets[1], {"card_id": "card-1", "game_id": "ps_sokoban_basic-v1", "guid": "guid-1"})

    def test_a_service_that_ignores_the_start_level_is_an_error(self) -> None:
        env = ArcadeEnv(game_id="ps_sokoban_basic-v1", backend_url="http://127.0.0.1:8601", api_key="local-dev",
                        http_session=FakeHttpSession(levels_completed=0), start_level=2)

        with self.assertRaisesRegex(RuntimeError, "predates start levels"):
            env.reset()

    def test_an_out_of_range_start_level_is_a_clean_error(self) -> None:
        session = FakeHttpSession()
        session.request = lambda method, url, **kwargs: (
            FakeHttpResponse({"card_id": "card-1"}) if url.endswith("/open")
            else FakeHttpResponse({"detail": "level must be between 1 and 2, not 9."}, status_code=400))
        env = ArcadeEnv(game_id="ps_sokoban_basic-v1", backend_url="http://127.0.0.1:8601", api_key="local-dev",
                        http_session=session, start_level=9)

        with self.assertRaisesRegex(ValueError, "level must be between 1 and 2, not 9"):
            env.reset()

    def test_official_arc_has_no_start_level(self) -> None:
        with self.assertRaisesRegex(ValueError, "only for local PuzzleScript"):
            ArcadeEnv(game_id="ls20", arcade_factory=FakeArcade, start_level=2)



class SequencedHttpSession:
    """A local service; `seq_header` mimics one that answers X-Action-Seq."""

    def __init__(self, seq_header: bool = True, fail_steps: int = 0) -> None:
        self.requests: list[tuple[str, str, dict]] = []
        self.seq_header = seq_header
        self.fail_steps = fail_steps
        self.applied = 0

    def request(self, method: str, url: str, **kwargs):
        self.requests.append((method, url, kwargs))
        if url.endswith("/api/scorecard/open"):
            return FakeHttpResponse({"card_id": "card-1"})
        if url.endswith("/api/scorecard/close"):
            return FakeHttpResponse({"card_id": "card-1"})
        if "/api/cmd/" in url and not url.endswith("/RESET"):
            if self.fail_steps:
                self.fail_steps -= 1
                self.applied += 1  # the service acted, the answer was lost
                raise requests.Timeout("slow")
            body = kwargs["json"]
            if body.get("seq") != self.applied:  # a retry of the command that was applied
                self.applied = body["seq"] + 1
            else:
                self.applied += 1
        response = FakeHttpResponse({
            "game_id": "ps_sokoban_basic-v1", "guid": "guid-1", "frame": [[[0]]], "state": "NOT_FINISHED",
            "levels_completed": 0, "win_levels": 1, "action_input": {"id": 0, "data": {}},
            "available_actions": [1],
        })
        response.headers = {"X-Action-Seq": str(self.applied)} if self.seq_header else {}
        return response


class LocalServiceSafetyTests(unittest.TestCase):
    def _env(self, session) -> ArcadeEnv:
        return ArcadeEnv(game_id="ps_sokoban_basic-v1", backend_url="http://127.0.0.1:8601", http_session=session)

    def test_no_api_key_is_sent_to_a_local_service(self) -> None:
        session = FakeHttpSession()
        with patch.dict(os.environ, {"ARC_API_KEY": "secret"}):
            env = self._env(session)
            env.reset()
        self.assertEqual(env.api_key, "")
        self.assertTrue(all("X-API-Key" not in kwargs["headers"] for _m, _u, kwargs in session.requests))

    def test_only_the_official_host_counts_as_official_arc(self) -> None:
        self.assertTrue(_is_official_arc_url("https://three.arcprize.org"))
        self.assertTrue(_is_official_arc_url("https://THREE.arcprize.org/api"))
        self.assertFalse(_is_official_arc_url("http://evil.test/three.arcprize.org"))
        self.assertFalse(_is_official_arc_url("http://three.arcprize.org.evil.test"))

    def test_a_timed_out_action_is_retried_with_the_same_seq(self) -> None:
        session = SequencedHttpSession(fail_steps=1)
        env = self._env(session)
        env.reset()
        with patch("game.arcade_env.time.sleep"):
            env.step(GameAction.ACTION1)
        steps = [kwargs["json"] for _m, url, kwargs in session.requests if url.endswith("/ACTION1")]
        self.assertEqual([step["seq"] for step in steps], [0, 0])
        self.assertEqual(session.applied, 1)
        env.step(GameAction.ACTION2)
        last = session.requests[-1][2]["json"]
        self.assertEqual(last["seq"], 1)

    def test_an_old_service_gets_no_seq_and_no_retry(self) -> None:
        session = SequencedHttpSession(seq_header=False, fail_steps=1)
        env = self._env(session)
        env.reset()
        with self.assertRaises(requests.Timeout):
            env.step(GameAction.ACTION1)
        steps = [kwargs["json"] for _m, url, kwargs in session.requests if url.endswith("/ACTION1")]
        self.assertEqual(len(steps), 1)
        self.assertNotIn("seq", steps[0])

    def test_close_closes_the_scorecard_once(self) -> None:
        session = SequencedHttpSession()
        env = self._env(session)
        env.reset()
        env.close()
        env.close()
        closes = [kwargs["json"] for _m, url, kwargs in session.requests if url.endswith("/api/scorecard/close")]
        self.assertEqual(closes, [{"card_id": "card-1"}])

    def test_action_input_data_from_json_becomes_a_plain_dict(self) -> None:
        env = ArcadeEnv.__new__(ArcadeEnv)
        env.game_id = "demo"
        for data, expected in ((SimpleNamespace(), {}), (SimpleNamespace(x=1, y=2), {"x": 1, "y": 2})):
            converted = env._convert_frame(SimpleNamespace(
                frame=[[[0]]], state="NOT_FINISHED", levels_completed=0, game_id="demo", win_levels=1,
                guid="g", full_reset=False, available_actions=[1],
                action_input=SimpleNamespace(id=1, data=data), legend={}, projection={}, rendered_frame=None,
            ))
            self.assertEqual(converted.action_input.data, expected)


if __name__ == "__main__":
    unittest.main()

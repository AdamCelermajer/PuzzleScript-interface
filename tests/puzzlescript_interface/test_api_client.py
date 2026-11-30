import unittest
from unittest.mock import patch

from fastapi import HTTPException
import requests

from puzzlescript_interface.api.client import PuzzleScriptClient


class PuzzleScriptClientTests(unittest.TestCase):
    def test_start_game_can_select_a_reference_level(self):
        client = PuzzleScriptClient("http://runtime.test")
        with patch.object(
            client,
            "_request",
            return_value={"sessionId": "session"},
        ) as request:
            client.start_game("ps_test-v1", level_index=3)

        request.assert_called_once_with(
            "POST",
            "/init",
            {"gameName": "ps_test-v1", "levelIndex": 3},
        )

    def test_start_game_omits_level_index_for_normal_arc_runs(self):
        client = PuzzleScriptClient("http://runtime.test")
        with patch.object(
            client,
            "_request",
            return_value={"sessionId": "session"},
        ) as request:
            client.start_game("ps_test-v1")

        request.assert_called_once_with(
            "POST",
            "/init",
            {"gameName": "ps_test-v1"},
        )


class _Response:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.headers = headers or {}
        self.text = ""

    def json(self):
        return self._payload


class PuzzleScriptClientRetryTests(unittest.TestCase):
    def _client(self):
        client = PuzzleScriptClient("http://runtime.test")
        return client

    def test_a_sequenced_action_is_retried_after_a_timeout_once_the_runtime_supports_seq(self):
        client = self._client()
        calls = []

        def fake(method, url, **kwargs):
            calls.append(kwargs.get("json"))
            if len(calls) == 2:
                raise requests.Timeout("slow")
            return _Response(payload={"frame": []}, headers={"X-Action-Seq": str(len(calls))})

        with patch("puzzlescript_interface.api.client.requests.request", side_effect=fake),                 patch("puzzlescript_interface.api.client.time.sleep"):
            client.apply_action("s", "ACTION1", seq=0)  # learns that the runtime answers X-Action-Seq
            client.apply_action("s", "ACTION2", seq=1)
        self.assertEqual([call["seq"] for call in calls], [0, 1, 1])

    def test_no_retry_without_seq_or_before_the_runtime_confirmed_support(self):
        for seq, supported in ((None, True), (0, False)):
            client = self._client()
            client.supports_action_seq = supported
            with patch("puzzlescript_interface.api.client.requests.request",
                       side_effect=requests.Timeout("slow")) as request,                     patch("puzzlescript_interface.api.client.time.sleep"):
                with self.assertRaises(HTTPException) as raised:
                    client.apply_action("s", "ACTION1", seq=seq)
            self.assertEqual(raised.exception.status_code, 502)
            self.assertEqual(request.call_count, 1)

    def test_close_session_posts_to_the_runtime(self):
        client = self._client()
        with patch.object(client, "_request", return_value={"closed": True}) as request:
            client.close_session("s")
        request.assert_called_once_with("POST", "/session/close", {"sessionId": "s"})


if __name__ == "__main__":
    unittest.main()

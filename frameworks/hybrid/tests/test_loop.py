"""A full hybrid run against a local PuzzleScript service, with a fake model's scripted JSON answers.

Needs a running game service; set HYBRID_TEST_BACKEND (e.g. http://127.0.0.1:8200). Skipped otherwise.
The fake model first proposes a wrong goal next to the right one (the controller must refute it by
playing), then a goal that names both target tiles. A reply over the 15k limit is dropped, and the run
goes on.
"""
from __future__ import annotations

import json
import os

import pytest

from frameworks.hybrid.run import play
from frameworks.lean.tests.fake_model import FakeModel

BACKEND = os.environ.get("HYBRID_TEST_BACKEND", "")
WRONG_THEN_RIGHT = json.dumps({"goals": [{"type": "some_on", "things": [5, 6, 7], "places": [4]},
                                         {"type": "all_on", "things": [3], "places": [0]}]})
BOTH_TARGETS = json.dumps({"goals": [{"type": "all_on", "things": [3, 8, 10], "places": [0, 9]}]})
SCRIPT = [
    {"thinking": "The crate should go on the hollow square.", "text": WRONG_THEN_RIGHT, "reasoning_tokens": 600},
    {"thinking": "x" * 100, "text": BOTH_TARGETS, "reasoning_tokens": 16_000},   # over the limit: dropped
    {"thinking": "Targets on both floors.", "text": BOTH_TARGETS, "reasoning_tokens": 900},
]


def run(tmp_path, monkeypatch, script, levels, max_steps=800):
    from game.arcade_env import ArcadeEnv

    fake = FakeModel(script).start()
    monkeypatch.setenv("VAST_LLM_BASE_URL", fake.url)
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    try:
        env = ArcadeEnv(game_id="ps_modality-v1", backend_url=BACKEND)
        result = play(env, tmp_path, model="vast/fake", effort="xhigh", provider="", max_steps=max_steps,
                      max_wall_seconds=0, stop_after_levels=levels)
    finally:
        fake.stop()
    return result, fake


@pytest.mark.skipif(not BACKEND, reason="set HYBRID_TEST_BACKEND to a running PuzzleScript ARC service")
def test_modality_full_game_with_fake_model(tmp_path, monkeypatch):
    result, fake = run(tmp_path, monkeypatch, SCRIPT, levels=0)
    assert result["error"] is None, result["error"]
    print(json.dumps({k: result[k] for k in ("levels_completed", "action_count", "reason")}),
          json.dumps(result["hybrid"]["moves_per_level"]), json.dumps(result["hybrid"]["moves_by_kind"]))
    assert result["levels_completed"] == 4 and result["reason"] == "task_goal_reached"
    rows = [json.loads(line) for line in (tmp_path / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(row["purpose"] == "goal" for row in rows)
    assert any(row.get("thinking_fail") and row.get("dropped") for row in rows)  # the 16k reply: logged, dropped
    goals = {g["type"] + str(g["places"]): g for g in json.loads((tmp_path / "goals.json").read_text(encoding="utf-8"))}
    assert goals["some_on[4]"]["status"] == "refuted"
    assert result["lean"]["fails_15k"] and result["lean"]["thinking_tokens"]["max"] > 15_000  # cut while streaming
    content = fake.requests[0]["messages"][1]["content"]
    assert content[1]["type"] == "image_url" and "You (the player" in content[0]["text"]  # the picture and the legend

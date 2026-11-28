"""A full lean run against the local PuzzleScript service, with the fake model's scripted replies.

Needs a running game service; set LEAN_TEST_BACKEND (e.g. http://127.0.0.1:8100). Skipped otherwise.
The script plays Modality level 1: it explores, installs a wrong rule file (the sequence stops at the
first surprise), sends a reply with no block (a forced reply with thinking off follows), asks for a
plan that does not exist, then plays the winning moves.
"""
from __future__ import annotations

import json
import os

import pytest

from frameworks.lean import prompt
from frameworks.lean.run import play
from frameworks.lean.tests.fake_model import FakeModel

BACKEND = os.environ.get("LEAN_TEST_BACKEND", "")
STILL = "def step(board, action):\n    return copy(board)\n\ndef won(board):\n    return False\n"
UNKNOWN = "def step(board, action):\n    return None\n\ndef won(board):\n    return False\n"
SCRIPT = [
    {"thinking": "Let me try each action once.", "text": "<notes>exploring</notes>\n<act>ACTION1 ACTION2 ACTION3 ACTION4</act>",
     "reasoning_tokens": 40},
    {"thinking": "Maybe nothing moves.", "text": f"<rules>\n{STILL}</rules>\n<act>ACTION3 ACTION3</act>", "reasoning_tokens": 900},
    {"thinking": "Hmm, I am not sure what to do.", "text": "I need to think more.", "reasoning_tokens": 5200},
    {"thinking": "", "text": "<act>RESET</act>", "reasoning_tokens": 0},
    {"thinking": "Ask for the log and a plan.", "text": "<query>action ACTION3</query>\n<act>PLAN</act>", "reasoning_tokens": 300},
    {"thinking": "Play it.", "text": f"<rules>\n{UNKNOWN}</rules>\n<act>ACTION3*3 ACTION2 ACTION3 ACTION1</act>",
     "reasoning_tokens": 100},
]


@pytest.mark.skipif(not BACKEND, reason="set LEAN_TEST_BACKEND to a running PuzzleScript ARC service")
def test_full_run_with_fake_model(tmp_path, monkeypatch):
    from game.arcade_env import ArcadeEnv

    fake = FakeModel(SCRIPT).start()
    monkeypatch.setenv("VAST_LLM_BASE_URL", fake.url)
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    try:
        env = ArcadeEnv(game_id="ps_modality-v1", backend_url=BACKEND)
        result = play(env, tmp_path, model="vast/fake", effort="xhigh", provider="", max_steps=50,
                      max_wall_seconds=0, tools=prompt.Tools(), thinking_cap="unlimited", cap_method="auto",
                      max_replies=20, stop_after_levels=1)
    finally:
        fake.stop()
    assert result["error"] is None, result["error"]
    assert result["levels_completed"] == 1 and result["reason"] == "level_target_reached"
    assert result["action_count"] == 4 + 1 + 1 + 6
    contents = [request["messages"][1]["content"] for request in fake.requests]
    assert all(isinstance(content, list) and content[1]["type"] == "image_url" for content in contents)  # the picture
    users = [content[0]["text"] for content in contents]
    assert len(users) == 6
    assert "(no move yet)" in users[0] and "(none yet)" in users[0]
    assert "#1 ACTION1: tile" in users[1] and "exploring" in users[1]
    assert "stopped at move 5 (ACTION3, step 1 of 2): your rules predicted another board" in users[2]
    assert "contradict them" in users[2]
    assert "Reply now with at least one move" in users[3] and fake.requests[3]["chat_template_kwargs"]["enable_thinking"] is False
    assert "same board as before move" in users[4]  # RESET named without knowing what it is
    assert "query 'action ACTION3'" in users[5] and "PLAN: there is no plan to play" in users[5]
    assert "No plan: your rules reach 1 board from here and none satisfies won()" in users[5]
    replies = [json.loads(line) for line in (tmp_path / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["played"] for row in replies if not row.get("error")] == [4, 1, 0, 1, 0, 6]
    stats = result["lean"]
    assert stats["replies"] == 6 and stats["thinking_tokens"]["max"] == 5200
    assert stats["thinking_tokens"]["share_of_replies_over_4k"] == pytest.approx(1 / 5)
    assert stats["calls"] == 6 and stats["forced_action_replies"] == 1
    assert len(list((tmp_path / "calls").glob("[0-9][0-9][0-9][0-9].json"))) == 6
    rows = (tmp_path / "transitions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 12
    assert (tmp_path / "rules.py").read_text(encoding="utf-8") == UNKNOWN
    assert "exploring" in (tmp_path / "world_model.md").read_text(encoding="utf-8")
    assert (tmp_path / "agent_files" / "index.jsonl").is_file()

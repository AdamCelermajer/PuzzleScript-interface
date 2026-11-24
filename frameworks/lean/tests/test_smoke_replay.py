"""Offline replay of the 24 Nov smoke run (item 12 of the council's work order), with no model call.

data/smoke-20261124/ holds the run's 14 recorded moves, its 7 replies (thinking, answer, token counts)
and the 7 prompts it sent then. The replies are streamed by the fake model server through the real
harness and the recorded moves answer the game, so the test shows what the model would see with the
current code, and what the 15k limit does to that run.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from frameworks.lean import prompt, rules, stats
from frameworks.lean.player import LeanPlayer
from frameworks.lean.reply import parse
from frameworks.lean.tests.fake_model import FakeModel
from frameworks.lean.tests.test_recorded import RecordedServer
from harnesses.lean import LeanSession

DATA = Path(__file__).with_name("data") / "smoke-20261124"
ROWS = [json.loads(line) for line in (DATA / "transitions.jsonl").read_text(encoding="utf-8").splitlines()]
with gzip.open(DATA / "replies.json.gz", "rt", encoding="utf-8") as stream:
    REPLIES = json.load(stream)
OLD_PROMPTS = json.loads((DATA / "prompts-old.json").read_text(encoding="utf-8"))


class ReplayServer(RecordedServer):
    """The recorded moves; past the last one it refuses moves but the game goes on."""

    def handle(self, command: str, action: str):
        if len(self.actions) >= len(self.rows):
            return False, "no recorded move past this point (offline replay)"
        ok, text = super().handle(command, action)
        self.finished = False
        return ok, text


def script() -> list[dict]:
    # chunks: Chutes streams about 0.38 thinking chunks per token (stage1-chunks.json); the smoke run kept no count
    return [{"thinking": reply["thinking"], "text": reply["text"], "reasoning_tokens": reply["reasoning_tokens"],
             "chunks": round(reply["reasoning_tokens"] * 0.38), "finish": reply["finish"], "pause": 0}
            for reply in REPLIES]


@pytest.fixture
def fake(monkeypatch):
    model = FakeModel(script()).start()
    monkeypatch.setenv("VAST_LLM_BASE_URL", model.url)
    monkeypatch.setenv("HARNESS_ALLOW_HOST", "1")
    yield model
    model.stop()


def replay(tmp_path: Path, limit: int):
    session = LeanSession()
    session.driver, session.thinking_fail_limit = "lean", limit
    tools = prompt.Tools(picture=False, rules="required")  # the smoke run asked for a rule file
    session.start(tmp_path / "work", prompt.system_prompt(tools), "vast/fake", "xhigh", "player", tmp_path / "out")
    player = LeanPlayer(ReplayServer(ROWS), session, tools, tmp_path / "work", tmp_path / "out", max_replies=7)
    reason = player.run()
    session.close()
    return reason, player, session


def test_the_15k_limit_fails_the_smoke_run_at_reply_4(fake, tmp_path):
    reason, player, session = replay(tmp_path, 15_000)
    assert reason == "thinking_over_15k"
    assert player.fail["reply"] == 4 and player.fail["thinking_tokens"] == 17_739 and not player.fail["estimated"]
    assert player.fail["moves_used"] == 9 and len(player.server.actions) == 9  # nothing of reply 4 was played
    assert len(fake.requests) == 4
    why = (tmp_path / "out" / "fail" / "why.md").read_text(encoding="utf-8")
    assert "17,739 tokens (the server count)" in why
    print("\n" + why[:3000])


def test_replay_prompts_with_the_new_code(fake, tmp_path, capsys):
    reason, player, _ = replay(tmp_path, 0)  # the limit off, to see every prompt
    assert player.server.actions == [row["action"] for row in ROWS]  # the same 14 moves as the run
    prompts = [request["messages"][1]["content"] for request in fake.requests]
    assert len(prompts) == 7
    # item 5: the level's move log in every prompt
    for index in (10, 11, 12, 13):
        assert f"\n#{index} " in prompts[5]
    for index in range(1, 15):
        assert f"\n#{index} " in prompts[6]
    assert "--- moves played after your last reply:" in prompts[6]
    # item 4: prompt 7's planner report on the rules of reply 6
    planner = prompts[6].split("# Planner")[1].split("\n# ")[0]
    assert "your rules reach 8 boards" in planner and "no depth limit" in planner
    assert "step returned None" in planner and "the planner cannot pass a None" in planner
    assert len(planner.strip().splitlines()) <= 4  # title line + at most 3 report lines
    # item 6: prompt 7's rule check lists the moves the rules of reply 6 leave out
    check = prompts[6].split("# Rule check")[1].split("\n# ")[0]
    assert "step returned None for" in check and "#12" in check and "#13" in check
    # item 12: sizes
    sizes = [(len(old), len(new)) for old, new in zip(OLD_PROMPTS, prompts)]
    with capsys.disabled():
        print("\nprompt  old chars  new chars  new about-tokens")
        for number, (old, new) in enumerate(sizes, 1):
            print(f"{number:>6}  {old:>9}  {new:>9}  {new // 4:>16}")
    assert all(new // 4 < 4000 for _, new in sizes)


def test_reply_6_rules_leave_moves_12_and_13_unchecked():
    code = parse(REPLIES[5]["text"]).rules
    moves = [{"i": row["action_index"], "action": row["action"], "before": row["before"]["grid"],
              "after": row["after"]["grid"], "level_up": False} for row in ROWS]
    result = rules.check(code, moves)
    assert 12 in result["none_moves"] and 13 in result["none_moves"]


def test_planner_on_prompt_7():
    code = parse(REPLIES[5]["text"]).rules
    result = rules.plan(code, ROWS[13]["after"]["grid"], ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"],
                        100_000, 10)
    assert not result["found"] and result["exhausted"] and result["explored"] == 8 and result["nones"]


def test_completion_tokens_per_move_from_the_smoke_replies():
    summary = stats.summarize(DATA / "replies.jsonl", moves=14, levels=0)
    assert summary["output_tokens"] == 162_915
    assert summary["completion_per_move"] == round(162_915 / 14, 1)


def test_state_limit_report_gives_the_depth(tmp_path):
    counter = "def step(board, action):\n    b = copy(board)\n    b[0][0] += 1 if action == 'ACTION1' else 2\n    return b\n\n" \
              "def won(board):\n    return False\n"
    player = LeanPlayer(SimpleNamespace(), SimpleNamespace(replies=[]), prompt.Tools(plan_states=50), tmp_path, tmp_path,
                        max_replies=1)
    player.code = counter
    player.plan = rules.plan(counter, [[0]], ["ACTION1", "ACTION2"], 50, 10)
    lines = player.plan_lines()
    assert lines[0].startswith("No plan of ") and "moves or fewer under your rules" in lines[0]
    assert "longer plans were not searched" in lines[0] and len(lines) <= 3

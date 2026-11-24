"""Diagnostic: with a correct plan handed to it, does Qwen think briefly and play it?

    uv run python scripts/lean_plan_probe.py --backend-url http://127.0.0.1:8100 --env-file .env [--calls 3] [--dry-run]

Replays the recorded 5 Nov 2026 Modality moves (the agent run, read from ``--transitions``) up to the
start of level 3 and, separately, of level 4, checking every replayed board against the record. Then it
loads the hand-written correct rule file (frameworks/lean/tests/data/modality_rules.py, test data only:
it never ships), so the lean state message carries the planner's plan, and makes ``--calls`` Qwen calls
per state through the lean harness (OpenRouter pinned to Chutes, 15k rule on, picture on). The replies
are not played. ``--dry-run`` checks the replays and writes the prompts without any model call.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frameworks.baseline.agentic import GameServer  # noqa: E402
from frameworks.lean import prompt  # noqa: E402
from frameworks.lean.player import LeanPlayer  # noqa: E402
from frameworks.lean.reply import parse  # noqa: E402
from game.arcade_env import ArcadeEnv  # noqa: E402
from harnesses.lean import LeanSession  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "frameworks/lean/tests/data/modality_rules.py"
DEFAULT_TRANSITIONS = (r"C:/Users/adamc/Desktop/syncall/uni/adam_project/PuzzleScript-interface/output/workbench/"
                       r"20261105T080749-vast-4x5090-800-xhigh-merged/run-0001/transitions.jsonl")


def replay(backend: str, rows: list[dict], level: int, out: Path):
    """A lean player whose game has played the recorded moves until ``level`` completed levels."""
    env = ArcadeEnv(game_id="ps_modality-v1", backend_url=backend)
    workspace = Path(tempfile.mkdtemp(prefix="plan-probe-"))
    server = GameServer(env, workspace, out, 800)
    player = LeanPlayer(server, None, prompt.Tools(), workspace, out, max_replies=1)
    for index, row in enumerate(rows, 1):
        if player.board != row["before"]["grid"]:
            raise SystemExit(f"replay diverged before move {index}")
        move = player.play_one(row["action"])
        if move is None or player.board != row["after"]["grid"] or player.level != row["after"]["levels_completed"]:
            raise SystemExit(f"replay diverged at move {index} ({row['action']})")
        if player.level >= level:
            player.since = [move]  # the level just completed shows as NEW LEVEL
            return player, index
    raise SystemExit(f"the record never reaches {level} completed levels")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--transitions", type=Path, default=Path(DEFAULT_TRANSITIONS))
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--calls", type=int, default=3)
    parser.add_argument("--output-dir", type=Path, default=Path("output/lean/probe-plan-20261124"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.transitions.read_text(encoding="utf-8").splitlines() if line.strip()]
    # comments stripped: the file must read like one the model wrote, not name the game or say it is correct
    code = "\n".join(re.sub(r"\s+#.*$", "", line) for line in RULES.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("#")).strip() + "\n"
    summary = []
    for level in (2, 3):  # completed levels: the start of level 3, the start of level 4
        out = args.output_dir / f"level{level + 1}"
        out.mkdir(parents=True, exist_ok=True)
        player, moves = replay(args.backend_url, rows, level, out / "replay")
        player.code = code
        player.refresh()
        plan = (player.plan or {}).get("plan") or []
        state = player.render()
        (out / "state.md").write_text(state, encoding="utf-8")
        check = player.check or {}
        print(f"level {level + 1} start: replay matched {moves} recorded moves; plan {len(plan)} moves "
              f"({(player.plan or {}).get('explored')} boards); check: {check.get('checked')} predicted, "
              f"{check.get('mismatch_count')} wrong; prompt {len(state):,} characters", flush=True)
        if args.dry_run:
            continue
        if args.env_file:
            from dotenv import dotenv_values
            os.environ.setdefault("OPENROUTER_API_KEY", str(dotenv_values(args.env_file).get("OPENROUTER_API_KEY") or ""))
        os.environ["HARNESS_ALLOW_HOST"] = "1"
        session = LeanSession()
        session.driver = "lean"
        session.start(player.workspace, prompt.system_prompt(player.tools), "openrouter/qwen/qwen3.8-27b", "xhigh",
                      "player", out, provider="chutes")
        for call in range(args.calls):
            result = session.turn(state, player.picture())
            record = session.replies[-1]
            reply = parse(result.text)
            played_plan = reply.moves[:1] == ["PLAN"] or (reply.moves and reply.moves == plan[:len(reply.moves)])
            row = {"level": level + 1, "call": call + 1, "thinking_tokens": record.get("thinking_tokens"),
                   "estimated": record.get("estimated"), "fail": bool(record.get("thinking_fail")),
                   "cut": record.get("cut") or "", "moves": reply.moves[:12], "plays_the_plan": bool(played_plan),
                   "rules_rewritten": reply.rules is not None, "cost_usd": record.get("cost_usd"),
                   "error": result.error or None, "answer_head": re.sub(r"\s+", " ", result.text)[:300]}
            summary.append(row)
            print(json.dumps(row), flush=True)
        session.close()
    (args.output_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if summary:
        cost = sum(float(row["cost_usd"] or 0) for row in summary)
        print(f"calls={len(summary)} cost_usd={cost:.4f}")


if __name__ == "__main__":
    main()

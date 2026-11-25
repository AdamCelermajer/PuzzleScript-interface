"""Exercise hybrid2's Qwen path for free: the controller plays a development game against a scripted fake
Qwen session, then the script checks what the paid runs depend on.

    uv run python scripts/hybrid2_fake_qwen.py --game-id ps_sticky-v1 --backend-url http://127.0.0.1:8200 \
        --out output/hybrid2/fake/sticky [--max-steps 200]

The fake answers: the first call of the run is over the 15k thinking limit (a FAIL: its files must be
written and its answer dropped); every goal question picks the last letter offered (``--pick-first``: the
first, which leaves code's order as it is, so the run must replay the no-Qwen run action for action);
every same-object question names the two most common tile numbers on the board as one object (a wrong
merge, which code must reject unless it really explains more moves). No model is called. A sealed test
game is refused.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import frameworks.hybrid2.run as run_module  # noqa: E402
from game.arcade_env import ArcadeEnv  # noqa: E402

SPLIT = json.loads((Path(__file__).resolve().parents[1] / "frameworks/hybrid2/games.json").read_text(encoding="utf-8"))


class FakeSession:
    def __init__(self, pick_first: bool = False) -> None:
        self.pick_first = pick_first
        self.replies: list[dict] = []
        self.last_request: dict = {}
        self.last_thinking = ""
        self.system_prompt = ""
        self.thinking_fail_limit = 15000

    def start(self, workspace, system, model, effort, role, output, provider="") -> None:
        self.system_prompt = system

    def close(self) -> None:
        pass

    def turn(self, text: str, pictures=()) -> SimpleNamespace:
        self.last_request = {"system": self.system_prompt, "user": text, "images": [str(p) for p in pictures]}
        n = len(self.replies) + 1
        if n == 1:
            self.last_thinking = "Let me think about this board. " * 3000
            self.replies.append({"turn": n, "thinking_on": True, "thinking_tokens": 16000, "thinking_fail": True,
                                 "cut": "thinking_limit", "estimated": False, "cost_usd": 0.0})
            return SimpleNamespace(text="", timed_out=False, error="")
        self.last_thinking = "short"
        self.replies.append({"turn": n, "thinking_on": True, "thinking_tokens": 100, "cost_usd": 0.0})
        if '"pick"' in text:
            letters = re.findall(r"^([A-X]): ", text, re.M)
            return SimpleNamespace(text=json.dumps({"pick": letters[:1] if self.pick_first else letters[-1:]}),
                                   timed_out=False, error="")
        board = [int(x) for line in text.split("\n\n")[0].splitlines()[2:] for x in line.split()[1:]]
        common = [t for t, _ in Counter(board).most_common(2)]
        return SimpleNamespace(text=json.dumps({"same": [common]}), timed_out=False, error="")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-steps", type=int, default=200)
    parser.add_argument("--pick-first", action="store_true", help="always pick letter A (code's own first goal)")
    args = parser.parse_args()
    if args.game_id in SPLIT["sealed_test"]:
        raise SystemExit(f"refused: {args.game_id} is a sealed test game")
    run_module.create_session = lambda harness: FakeSession(args.pick_first)
    env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url)
    result = run_module.play(env, args.out, model="fake", effort="xhigh", provider="", max_steps=args.max_steps,
                             max_wall_seconds=1800)
    replies = [json.loads(line) for line in (args.out / "replies.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    log = [json.loads(line) for line in (args.out / "hybrid_log.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    fails = sorted(str(p.relative_to(args.out)) for p in (args.out / "fails").rglob("*") if p.is_file()) \
        if (args.out / "fails").is_dir() else []
    print(f"levels {result['levels_completed']}/{result['win_levels']}, moves {result['action_count']}, error {result['error']}")
    print("calls:", [(r["reply"], r["purpose"], r.get("dropped")) for r in replies])
    print("FAIL files:", fails)
    print("goal orders:", [(e["move"], e.get("qwen_picks"), e.get("problem")) for e in log if e["kind"] == "goal_order"])
    print("same answers:", [(e["move"], e.get("groups"), [(v["group"], v["kept"], v["explained"], v["right"])
                                                         for v in e.get("verdicts", [])]) for e in log if e["kind"] == "same_answer"])


if __name__ == "__main__":
    main()

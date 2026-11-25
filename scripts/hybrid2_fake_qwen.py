"""Hybrid2 with a scripted fake Qwen (free): the controller plays a game at Qwen's trigger, the fake answers.

    uv run python scripts/hybrid2_fake_qwen.py --mode echo|random|checks --game-id GAME \
        --backend-url http://127.0.0.1:8200 --out OUT [--seed 0] [--max-steps 800] [--question state|pick]

Modes:
- ``echo``: state code's own first candidate (the first goal of the prompt's list; letter A for the closed
  pick). The level's order stays as it was, so the run must replay the Qwen-off run move for move.
- ``random``: state 1 to 3 random goals of the grammar over the board's tile numbers (seeded by --seed):
  the control arm for what any reordering does, without knowledge.
- ``checks``: the first reply is over the 15k thinking limit (a FAIL: its files are written and its answer
  dropped), the second is malformed, then echo.

Prints every call's move and answer, and every level where a call was skipped for a confirmed goal. No
model is called. A sealed test game is refused unless --sealed is given (only after the code freeze).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import frameworks.hybrid2.run as run_module  # noqa: E402
from frameworks.hybrid2.goals import KINDS  # noqa: E402
from game.arcade_env import ArcadeEnv  # noqa: E402

SPLIT = json.loads((Path(__file__).resolve().parents[1] / "frameworks/hybrid2/games.json").read_text(encoding="utf-8"))


def board_tiles(text: str) -> list[int]:
    return sorted({int(x) for line in text.splitlines() if re.match(r"^r\d+\s", line) for x in line.split()[1:]})


def first_candidate(text: str) -> list[dict]:
    match = re.search(r"The program's own guesses for this level.*?: (\[.*\])\s*$", text, re.M)
    options = json.loads(match.group(1)) if match else []
    return options[:1]


class FakeSession:
    def __init__(self, mode: str, seed: int) -> None:
        self.mode, self.rng = mode, random.Random(seed)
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
        if self.mode == "checks" and n == 1:
            self.last_thinking = "Let me think about this board. " * 3000
            self.replies.append({"turn": n, "thinking_on": True, "thinking_tokens": 16000, "thinking_fail": True,
                                 "cut": "thinking_limit", "estimated": False, "cost_usd": 0.0})
            return SimpleNamespace(text="", timed_out=False, error="")
        self.last_thinking = "short"
        self.replies.append({"turn": n, "thinking_on": True, "thinking_tokens": 100, "cost_usd": 0.0})
        if self.mode == "checks" and n == 2:
            return SimpleNamespace(text="The level ends when the crates are home, I think.", timed_out=False, error="")
        if '"pick"' in text:   # the closed pick
            letters = re.findall(r"^([A-X]): ", text, re.M)
            answer = {"pick": letters[:1] if self.mode != "random" else self.rng.sample(letters, min(len(letters), 1))}
        elif self.mode == "random":
            tiles = board_tiles(text)
            goals = []
            for _ in range(self.rng.randint(1, 3)):
                kind = self.rng.choice(KINDS)
                things = [self.rng.choice(tiles)]
                places = [] if kind == "none_left" else [self.rng.choice(tiles)]
                goals.append({"type": kind, "things": things, "places": places})
            answer = {"goals": goals}
        else:
            answer = {"goals": first_candidate(text)}
        return SimpleNamespace(text=json.dumps(answer), timed_out=False, error="")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mode", choices=("echo", "random", "checks"), required=True)
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=0, help="the controller's seed (and the random fake's)")
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--max-wall-seconds", type=int, default=3600)
    parser.add_argument("--question", choices=("state", "pick"), default="state")
    parser.add_argument("--sealed", action="store_true")
    args = parser.parse_args()
    if args.game_id in SPLIT["sealed_test"] + SPLIT.get("sealed_test_2", []) and not args.sealed:
        raise SystemExit(f"refused: {args.game_id} is a sealed test game")
    run_module.create_session = lambda harness: FakeSession(args.mode, args.seed)
    env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "run_config.json").write_text(json.dumps({"framework": "hybrid2", "fake_qwen": args.mode,
                                                          "game_id": args.game_id, "seed": args.seed,
                                                          "question": args.question}), encoding="utf-8")
    result = run_module.play(env, args.out, model="fake", effort="xhigh", provider="", max_steps=args.max_steps,
                             max_wall_seconds=args.max_wall_seconds, seed=args.seed, question=args.question)
    replies = [json.loads(line) for line in (args.out / "replies.jsonl").read_text(encoding="utf-8").splitlines()
               if line.strip()] if (args.out / "replies.jsonl").is_file() else []
    log = [json.loads(line) for line in (args.out / "hybrid_log.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    fails = sorted(str(p.relative_to(args.out)) for p in (args.out / "fails").rglob("*") if p.is_file()) \
        if (args.out / "fails").is_dir() else []
    print(f"levels {result['levels_completed']}/{result['win_levels']}, moves {result['action_count']}, error {result['error']}")
    print("calls (reply, move, level, dropped):", [(r["reply"], r["moves_total"], r["level"] + 1, r.get("dropped")) for r in replies])
    print("stated:", [(e["move"], e.get("stated"), e.get("problem")) for e in log if e["kind"] == "goal_stated"])
    print("skipped for a confirmed goal (move, level):", [(e["move"], e["level"]) for e in log if e["kind"] == "goal_call_skipped"])
    print("FAIL files:", fails)


if __name__ == "__main__":
    main()

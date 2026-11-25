"""Record a seeded random walk in one game, as transitions.jsonl, to test the hybrid rule induction on it.

    uv run python scripts/hybrid_random_walk.py --game-id ps_okosban-v1 --backend-url http://127.0.0.1:8200 \
        --moves 300 --seed 1 --output-dir output/hybrid/walk-okosban
    uv run python scripts/hybrid_offline.py predict output/hybrid/walk-okosban

The walk plays the game's own actions (no RESET) uniformly at random, so the data does not depend on
what the controller has learned. No model call.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from game.arcade_env import ArcadeEnv  # noqa: E402
from game.grid import last_grid  # noqa: E402
from game.types import GameAction  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--backend-url", required=True)
    parser.add_argument("--moves", type=int, default=300)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)
    env = ArcadeEnv(game_id=args.game_id, backend_url=args.backend_url)
    frame = env.reset()
    actions = [a for a in (frame.available_actions or []) if a.name != "RESET"]
    lines = []
    for index in range(1, args.moves + 1):
        action = rng.choice(actions)
        before, levels = last_grid(frame.frame), frame.levels_completed
        frame = env.step(action)
        side = lambda grid, f: {"grid": grid, "levels_completed": f.levels_completed, "win_levels": f.win_levels}  # noqa: E731
        lines.append(json.dumps({"action_index": index, "action": action.name,
                                 "before": {"grid": before, "levels_completed": levels, "win_levels": frame.win_levels},
                                 "after": side(last_grid(frame.frame), frame)}))
        if getattr(frame.state, "name", "") in ("WIN", "GAME_OVER"):
            break
    (args.output_dir / "transitions.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (args.output_dir / "walk.json").write_text(json.dumps({"game_id": args.game_id, "moves": len(lines), "seed": args.seed,
                                                           "actions": [a.name for a in actions],
                                                           "levels_completed": frame.levels_completed}), encoding="utf-8")
    print(f"{args.game_id}: {len(lines)} moves, levels completed {frame.levels_completed}")


if __name__ == "__main__":
    main()

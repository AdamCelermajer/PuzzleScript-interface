"""Draw the hybrid2 game split once, before any hybrid2 code: a sealed test set and a larger development pool.

    uv run python scripts/hybrid2_split.py output/hybrid/game-controls.json frameworks/hybrid2/games.json

Candidates: the games whose actions are exactly the four moves and undo (ACTION1-4, ACTION7; RESET always)
with at least one level, read from one RESET each through the ARC API (game-controls.json, no frame kept).
The development games of the first hybrid round (Modality, IceCrates, Knightoban) and its four held-out games
(now seen) are taken out first and go into the development pool. The rest are sorted by name and shuffled
with the seed; the first TEST games are the sealed test set, the next DEV are added to the development pool.
The next SECOND games of the same order (registered on 26 Nov, council instruction 15, before the freeze;
no output folder named them) are a second sealed set.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

SEED = 2026112502
TEST = 6
DEV = 20
SECOND = 24
SEEN_DEV = ["ps_modality-v1", "ps_icecrates-v1", "ps_knightoban-v1"]
SEEN_HELDOUT = ["ps_alternatey-v1", "ps_okosban-v1", "ps_side_painting-v1", "ps_stalemate_yourself-v1"]


def main() -> None:
    controls = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    seen = set(SEEN_DEV) | set(SEEN_HELDOUT)
    candidates = sorted(g for g, v in controls.items()
                        if v.get("actions") == [1, 2, 3, 4, 7] and v.get("win_levels", 0) >= 1 and g not in seen)
    order = list(candidates)
    random.Random(SEED).shuffle(order)
    test, dev = order[:TEST], order[TEST:TEST + DEV]
    second = order[TEST + DEV:TEST + DEV + SECOND]
    out = {"seed": SEED, "rule": "actions exactly [1,2,3,4,7] (moves + undo; RESET always), win_levels >= 1, "
                                 "not one of the 7 games seen in the first hybrid round; sorted, shuffled with the seed; "
                                 f"first {TEST} = sealed test, next {DEV} = development draw, next {SECOND} = second sealed test",
           "candidates": len(candidates),
           "sealed_test": test,
           "sealed_test_2": second,
           "sealed_rule": "never read these 30 games' scripts or run them until the hybrid2 code is frozen; then run "
                          "each arm once on all 30: Qwen off with seeds 0-4, exploration only with seeds 0-2, the "
                          "random-goal fake with seeds 0-2, Qwen on with seeds 0-2 (paid, on Adam's go); report the "
                          "first 6 (sealed_test) separately from the next 24 (sealed_test_2); void a pair when either "
                          "run ends on the wall clock; any change after that needs a new draw",
           "development": SEEN_DEV + SEEN_HELDOUT + dev,
           "development_draw": dev,
           "win_levels": {g: controls[g]["win_levels"] for g in test + second + SEEN_DEV + SEEN_HELDOUT + dev}}
    Path(sys.argv[2]).parent.mkdir(parents=True, exist_ok=True)
    Path(sys.argv[2]).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"{len(candidates)} candidates; test {test}; development draw {dev}")


if __name__ == "__main__":
    main()

"""Run a hybrid controller without Qwen over the development games, in parallel, and print one line per game.

    uv run python scripts/hybrid2_dev.py --module frameworks.hybrid2.run --out output/hybrid2/dev/r1 \
        --backend-url http://127.0.0.1:8200 [--games g1,g2] [--jobs 6] [--max-steps 800] [-- extra run args]

Free (no model call): each run is ``python -m <module> --no-qwen`` on the host (HARNESS_ALLOW_HOST=1).
The games come from frameworks/hybrid2/games.json ("development"); a sealed test game is refused unless
``--sealed`` is given (only after the code is frozen).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPLIT = json.loads((ROOT / "frameworks/hybrid2/games.json").read_text(encoding="utf-8"))


def run_one(module: str, game: str, out: Path, backend: str, max_steps: int, wall: int, extra: list[str]) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", module, "--model", "openrouter/qwen/qwen3.8-27b", "--provider", "chutes",
            "--effort", "xhigh", "--game-id", game, "--backend-url", backend, "--max-steps", str(max_steps),
            "--max-wall-seconds", str(wall), "--no-qwen", "--output-dir", str(out)] + extra
    env = {**os.environ, "HARNESS_ALLOW_HOST": "1"}
    started = time.monotonic()
    proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=wall + 120)
    (out / "stdout.txt").write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    result = json.loads((out / "result.json").read_text(encoding="utf-8")) if (out / "result.json").is_file() else {}
    return {"game": game, "levels": result.get("levels_completed"), "of": result.get("win_levels"),
            "moves": result.get("action_count"), "reason": result.get("reason"), "error": result.get("error"),
            "seconds": round(time.monotonic() - started, 1),
            "kinds": (result.get("hybrid") or {}).get("moves_by_kind"),
            "unexplained": (result.get("hybrid") or {}).get("unexplained_moves")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--module", default="frameworks.hybrid2.run")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--backend-url", default="http://127.0.0.1:8200")
    parser.add_argument("--games", default="")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--wall", type=int, default=600)
    parser.add_argument("--sealed", action="store_true", help="allow sealed test games (only after the code freeze)")
    args, extra = parser.parse_known_args()
    extra = [a for a in extra if a != "--"]
    games = [g.strip() for g in args.games.split(",") if g.strip()] or SPLIT["development"]
    sealed = [g for g in games if g in SPLIT["sealed_test"] + SPLIT.get("sealed_test_2", [])]
    if sealed and not args.sealed:
        raise SystemExit(f"refused: sealed test games {sealed} (pass --sealed only after the code freeze)")
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(lambda g: run_one(args.module, g, args.out / g.removeprefix("ps_").removesuffix("-v1"),
                                               args.backend_url, args.max_steps, args.wall, extra), games))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    total = sum(r["levels"] or 0 for r in rows)
    for r in rows:
        print(f"{r['game']:<40} {r['levels']}/{r['of']}  moves {r['moves']}  {r['reason']}  {r['seconds']}s  "
              f"unexpl {r['unexplained']}  {r['kinds']}" + (f"  ERROR {r['error']}" if r["error"] else ""))
    print(f"total levels {total} over {len(rows)} games")


if __name__ == "__main__":
    main()

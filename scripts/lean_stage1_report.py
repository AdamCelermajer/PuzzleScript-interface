"""Stage 1 of the lean pilot: one table row per run, and the money spent so far.

    uv run python scripts/lean_stage1_report.py output/lean/stage1/A1 output/lean/stage1/B1 ... [--env-file .env]

Works for lean runs (replies.jsonl, result.json) and for the old OpenCode baseline run (calls/ only).
Cost comes from every recorded call in ``calls/``: the usage OpenRouter streamed, or, for a call cut
early or without usage, OpenRouter's generation record (``GET /api/v1/generation?id=...``; no model
call). Thinking per reply is the server's ``reasoning_tokens``.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frameworks.lean.stats import percentile  # noqa: E402
from harnesses.model_provider import api_key  # noqa: E402

LIMIT = 15_000


def generation_id(stem: Path) -> str:
    raw = stem.with_suffix(".response.txt")
    if not raw.is_file():
        return ""
    for line in raw.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("data:"):
            try:
                return str(json.loads(line[5:]).get("id") or "")
            except ValueError:
                continue
        elif line.strip().startswith("{"):
            try:
                return str(json.loads(line).get("id") or "")
            except ValueError:
                continue
    return ""


def billed(key: str, generation: str, cache: dict) -> dict:
    if not generation:
        return {}
    if generation in cache:
        return cache[generation]
    request = urllib.request.Request(f"https://openrouter.ai/api/v1/generation?id={generation}",
                                     headers={"Authorization": f"Bearer {key}"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                cache[generation] = json.loads(response.read().decode("utf-8")).get("data") or {}
                return cache[generation]
        except Exception:
            time.sleep(2 + 2 * attempt)
    return {}


def calls(run: Path, key: str, cache: dict) -> list[dict]:
    """Every recorded call: started time, reasoning, completion, cost, provider."""
    out = []
    for path in sorted((run / "calls").glob("[0-9][0-9][0-9][0-9].json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        response = record.get("response") or {}
        usage = response.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        row = {"started": record.get("started"), "reasoning": details.get("reasoning_tokens"),
               "completion": usage.get("completion_tokens"), "cost": usage.get("cost"),
               "provider": response.get("provider"), "status": record.get("status")}
        if row["cost"] is None or row["completion"] is None:
            data = billed(key, generation_id(path.with_suffix("")), cache)
            if data:
                row["cost"] = data.get("total_cost") if row["cost"] is None else row["cost"]
                row["completion"] = data.get("native_tokens_completion") if row["completion"] is None else row["completion"]
                row["reasoning"] = data.get("native_tokens_reasoning") if row["reasoning"] is None else row["reasoning"]
                row["provider"] = row["provider"] or data.get("provider_name")
                row["billed_record"] = True
        out.append(row)
    return out


def seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def row_for(run: Path, key: str, cache: dict) -> dict:
    result = json.loads((run / "result.json").read_text(encoding="utf-8")) if (run / "result.json").is_file() else {}
    recorded = calls(run, key, cache)
    cost = sum(float(call["cost"] or 0) for call in recorded)
    providers = sorted({str(call["provider"]) for call in recorded if call["provider"]})
    replies_file = run / "replies.jsonl"
    if replies_file.is_file():  # a lean run
        rows = [json.loads(line) for line in replies_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        thinking = [int(r.get("thinking_tokens") or 0) for r in rows if r.get("thinking_on")]
        solved_at = next((index for index, r in enumerate(rows) if int(r.get("level") or 0) >= 1), None)
        to_solve = sum(int(r.get("output") or 0) for r in rows[:solved_at + 1]) if solved_at is not None else None
        fails = [r for r in rows if r.get("thinking_fail")]
        kind, replies = "lean", len(rows)
        fail = f"reply {fails[0]['reply']} ({fails[0]['thinking_tokens']:,})" if fails else "none"
        thinking_total = sum(thinking)
    else:  # the old OpenCode baseline: one reply = one call
        thinking = [int(call["reasoning"] or 0) for call in recorded]
        transitions = [json.loads(line) for line in (run / "transitions.jsonl").read_text(encoding="utf-8").splitlines()] \
            if (run / "transitions.jsonl").is_file() else []
        solve = next((t for t in transitions if t["after"]["levels_completed"] >= 1), None)
        if solve is not None:
            limit = datetime.fromisoformat(solve["timestamp"]).replace(tzinfo=timezone.utc).timestamp() + 1
            offset = 0.0
            to_solve = sum(int(call["completion"] or 0) for call in recorded if seconds(call["started"]) + offset <= limit)
        else:
            to_solve = None
        over = [index + 1 for index, value in enumerate(thinking) if value > LIMIT]
        kind, replies = ("lean_oc" if (run / "run_config.json").is_file() and
                         json.loads((run / "run_config.json").read_text(encoding="utf-8")).get("framework") == "lean_oc"
                         else "opencode"), len(recorded)
        if result.get("fail"):
            fail = f"FAIL ({result['fail']['thinking_tokens']:,}{', estimate' if result['fail'].get('estimated') else ''})"
        else:
            fail = (f"{len(over)} calls over 15k: first call {over[0]}" if over else "none")
        thinking_total = sum(thinking)
    completion = sum(int(call["completion"] or 0) for call in recorded)
    moves, levels = int(result.get("action_count") or 0), int(result.get("levels_completed") or 0)
    return {"run": run.name, "kind": kind, "thinking_total": thinking_total,
            "thinking_per_move": round(thinking_total / moves) if moves else None,
            "completion_per_level": round(completion / levels) if levels else None, "reason": result.get("reason"), "levels": result.get("levels_completed"),
            "moves": result.get("action_count"), "replies": replies, "calls": len(recorded),
            "median": percentile(thinking, 0.5), "p90": round(percentile(thinking, 0.9)), "max": max(thinking, default=0),
            "fail": fail, "completion_to_solve": to_solve, "completion_total": completion, "cost_usd": round(cost, 4),
            "providers": providers, "wall_seconds": result.get("wall_seconds")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()
    key = api_key("openrouter", env_file=args.env_file)
    cache: dict = {}
    rows = [row_for(run, key, cache) for run in args.runs if run.is_dir()]
    print("| Run | Harness | Levels | Moves | Replies (calls) | Thinking per reply: median / p90 / max | Thinking per move | "
          "15k fails | Completion tokens to the level-1 solve | Completion tokens per solved level | Cost | End |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for row in rows:
        solve = f"{row['completion_to_solve']:,}" if row["completion_to_solve"] is not None else \
            f"not solved ({row['completion_total']:,} in all)"
        per_level = f"{row['completion_per_level']:,}" if row["completion_per_level"] is not None else "—"
        per_move = f"{row['thinking_per_move']:,}" if row["thinking_per_move"] is not None else "—"
        print(f"| {row['run']} | {row['kind']} | {row['levels']} | {row['moves']} | {row['replies']} ({row['calls']}) | "
              f"{row['median']:,.0f} / {row['p90']:,} / {row['max']:,} | {per_move} | {row['fail']} | {solve} | "
              f"{per_level} | ${row['cost_usd']:.4f} | {row['reason']} |")
    total = sum(row["cost_usd"] for row in rows)
    print(f"\ntotal cost: ${total:.4f}; providers: {sorted({p for row in rows for p in row['providers']})}")
    if args.json:
        args.json.write_text(json.dumps({"rows": rows, "total_cost_usd": total}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

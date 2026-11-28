"""Thinking and tokens of a lean run, per reply, per move and per solved level.

Reads ``replies.jsonl`` (one line per model reply, written by the player). The per-reply numbers are
the ones the thinking audit reported for the old runs (median, p90, max, share of replies over 4k,
share of thinking beyond each reply's 4,000th token), so the two can be set side by side. Plans of
many moves per reply raise the per-reply numbers even when thinking falls, so thinking per move and
per solved level are given too, and completion tokens (thinking plus answer) per move and per solved
level: an answer written with thinking off can reason too, and counts as zero thinking. The fail
fields say whether a reply passed the 15k limit. Cost: the calls that returned a usage (or, for a cut
call, OpenRouter's billed record); for a whole pilot, add up ``calls/``.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any


def percentile(values: list[float], share: float) -> float:
    """Linear interpolation between closest ranks (NumPy's default), as in the audit."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def summarize(path: Path, *, moves: int, levels: int) -> dict[str, Any]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.is_file() else []
    thinking = [int(row.get("thinking_tokens") or 0) for row in rows if row.get("thinking_on")]
    total = sum(thinking)
    sums = {key: sum(int(row.get(key) or 0) for row in rows)
            for key in ("input", "output", "cached", "calls", "thinking_off_tokens", "forced_answer_tokens")}
    fails = [row for row in rows if row.get("thinking_fail")]
    cost = sum(float(row.get("cost_usd") or 0) for row in rows)
    per = lambda value, count: round(value / count, 1) if count else None  # noqa: E731
    return {
        "replies": len(rows), "replies_thinking_on": len(thinking),
        "forced_action_replies": sum(1 for row in rows if row.get("forced_action_reply")),
        "budget_forced_replies": sum(1 for row in rows if row.get("forced")),
        "replies_over_cap": sum(1 for row in rows if row.get("over_cap")),
        "thinking_estimated": any(row.get("estimated") for row in rows),
        "thinking_tokens": {
            "total": total, "median": percentile(thinking, 0.5), "p90": round(percentile(thinking, 0.9), 1),
            "max": max(thinking, default=0),
            "share_of_replies_over_4k": round(sum(1 for t in thinking if t > 4000) / len(thinking), 4) if thinking else None,
            "share_beyond_4k": round(sum(max(0, t - 4000) for t in thinking) / total, 4) if total else None,
            "per_move": per(total, moves), "per_solved_level": per(total, levels)},
        "moves": moves, "levels_completed": levels,
        "moves_per_reply": per(moves, len(rows)),
        "calls": sums["calls"], "input_tokens": sums["input"], "cached_input_tokens": sums["cached"],
        "output_tokens": sums["output"], "cost_usd": round(cost, 6),
        "input_per_solved_level": per(sums["input"], levels), "output_per_solved_level": per(sums["output"], levels),
        "input_per_call": per(sums["input"], sums["calls"]),
        "completion_per_move": per(sums["output"], moves), "completion_per_solved_level": per(sums["output"], levels),
        "thinking_off_tokens": sums["thinking_off_tokens"], "forced_answer_tokens": sums["forced_answer_tokens"],
        "player_forced_answer_tokens": sum(int(row.get("output") or 0) for row in rows if row.get("player_forced")),
        "thinking_fail": bool(fails),
        "fail": ({"reply": fails[0].get("reply"), "thinking_tokens": fails[0].get("thinking_tokens"),
                  "estimated": bool(fails[0].get("estimated")), "cut": fails[0].get("cut") or ""} if fails else None),
    }

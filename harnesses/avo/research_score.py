"""AVO's score: a candidate scores the most levels its research session completed, fewer actions breaking ties.

There is no solver: the research session tries to advance through the game itself, keeping
world_model.md. Solver-scored AVO was archived on 2 Nov 2026 (archive/avo-solver/).
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence


def _progress(observation: Any) -> Mapping[str, Any]:
    progress = getattr(observation, "progress", None)
    return progress if isinstance(progress, Mapping) else {}


def best_progress(history: Sequence[Any], start: Any = None) -> dict[str, int]:
    """The most levels completed at any point of a session, and the action that first went beyond its start.

    A reset or a restored checkpoint can send the board back, so the last observation alone undercounts.
    A session opened at level k (continue_levels) already shows k-1 levels completed: progress counts from
    the session's first observation (``history[0].before``, or ``start`` when no action was taken), and
    ``actions_to_best`` is set only when the session gained a level (0 and ``levels_gained`` 0 otherwise).
    """
    first = history[0].before if history else start
    baseline = int(_progress(first).get("levels_completed") or 0)
    win_levels = int(_progress(first).get("win_levels") or 0)
    best, at = baseline, 0
    for number, transition in enumerate(history, start=1):
        progress = _progress(transition.after)
        levels = int(progress.get("levels_completed") or 0)
        win_levels = max(win_levels, int(progress.get("win_levels") or 0))
        if levels > best:
            best, at = levels, number
    return {"best_levels_completed": best, "actions_to_best": at, "win_levels": win_levels,
            "levels_gained": best - baseline}


def rank(evaluation: Mapping[str, Any]) -> tuple[float, bool, float]:
    """max() key for the best evaluation: fitness, then a session that gained a level, then fewer actions.

    A session that gained nothing has no ``actions_to_best`` worth rewarding, so it loses ties to one that
    reached the same level itself. Evaluations recorded before ``levels_gained`` existed count as gaining, and
    archived solver-scored evaluations have no ``actions_to_best``, so the earliest of equal fitness stays best.
    """
    score = evaluation.get("score") or {}
    gained = score.get("levels_gained")
    return float(evaluation["fitness"]), gained is None or gained > 0, -float(score.get("actions_to_best") or 0)

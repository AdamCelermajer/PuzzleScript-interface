from __future__ import annotations

import json
import tempfile
from pathlib import Path

from harnesses.avo.monitor_evolution import _render, evolution_snapshot


def test_evolution_snapshot_reports_live_research_and_budgets() -> None:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        research = root / "x_0001" / "research"
        research.mkdir(parents=True)
        (root / "evolution_config.json").write_text(
            json.dumps({"max_evaluations": 10, "player": {"max_environment_steps": 300}}),
            encoding="utf-8",
        )
        (root / "lineage.json").write_text(
            json.dumps({"candidates": [{"candidate_id": "x_0001"}], "evaluations": []}),
            encoding="utf-8",
        )
        events = [
            {"type": "episode_started"},
            {"type": "transition", "payload": {"after": {"progress": {"levels_completed": 2}}}},
        ]
        (research / "evidence.jsonl").write_text(
            "\n".join(json.dumps(event) for event in events) + "\n",
            encoding="utf-8",
        )

        snapshot = evolution_snapshot(root)

        assert snapshot["current"] == "x_0001"
        assert snapshot["phase"] == "research"
        assert snapshot["hypotheses_evaluated"] == 0
        assert snapshot["max_hypotheses"] == 10
        assert snapshot["research"] == {"actions": 1, "levels": 2, "events": 2, "last_event": "transition",
                                        "budget": 300}
        assert "solver" not in snapshot and "fresh_evaluation" not in snapshot
        assert "research: 1/300 actions  levels: 2" in _render(snapshot)

        (root / "x_0001" / "summary.json").write_text('{"fitness": 2}', encoding="utf-8")
        assert evolution_snapshot(root)["phase"] == "evaluated"

"""Unified run API (revamp contract §2-4), legacy normalization and ported Vite routes."""
import json
import shutil
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from workbench import agent_catalog
from workbench.catalog import snapshot
from workbench.experiment_job import batch_deadline, overdue, run_job
from workbench.experiments import create_router, write_json

LAUNCH = ["uv", "run", "python", "-m", "agents.launch"]
NO_DOCKER = ({}, None)


@pytest.fixture(autouse=True)
def no_docker_probe():
    # Liveness probes and readiness checks must not depend on the host's Docker.
    with patch("workbench.catalog.live_containers", return_value=NO_DOCKER), \
            patch("workbench.runs.live_containers", return_value=NO_DOCKER), \
            patch("workbench.agent_catalog.docker_objects",
                  return_value={"docker": True, "image": True, "agy_volume": False}):
        yield


def client(root, **kwargs):
    app = FastAPI()
    app.include_router(create_router(root, **kwargs))
    return TestClient(app)


def put(root: Path, name: str, value) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
    return path.parent


def arg(command, flag):
    return command[command.index(flag) + 1]


# ---------------------------------------------------------------- /agents

def test_agent_listing_reports_readiness_without_secret_values(tmp_path, monkeypatch):
    secret = "sk-ant-oat-never-returned-123"
    (tmp_path / ".env").write_text(f"CLAUDE_CODE_OAUTH_TOKEN={secret}\nOPENROUTER_API_KEY=\n", encoding="utf-8")
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "OPENROUTER_API_KEY", "NANOGPT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setitem(sys.modules, "agents.registry", None)  # import fails: package not ready
    with client(tmp_path) as api:
        response = api.get("/api/workbench/agents", params={"catalogs": "false"})
    assert response.status_code == 200
    assert secret not in response.text
    entries = {entry["id"]: entry for entry in response.json()["agents"]}
    assert list(entries) == ["codex", "claude-code", "opencode", "opencode-lean", "antigravity", "bare", "lean-loop"]
    for entry in entries.values():
        assert {"id", "label", "providers", "models", "efforts", "ready", "missing"} <= set(entry)
        assert entry["efforts"] == ["low", "medium", "high", "xhigh", "max"]
        assert entry["ready"] is False and "agents package" in entry["missing"]
    assert [m["id"] for m in entries["claude-code"]["models"]] == [
        "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-1"]
    assert "gemini-3.8-flash-high" in [m["id"] for m in entries["antigravity"]["models"]]
    assert not any("CLAUDE_CODE_OAUTH_TOKEN" in m for m in entries["claude-code"]["missing"])
    assert any("auth.json" in m for m in entries["codex"]["missing"])
    assert any("puzzlescript-agy-home" in m for m in entries["antigravity"]["missing"])
    assert any("OPENROUTER_API_KEY" in m for m in entries["bare"]["missing"])
    assert entries["opencode"]["ready_providers"] == ["vast"]  # the self-hosted endpoint needs no key


def test_agent_listing_is_ready_with_registry_credentials_and_docker(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n", encoding="utf-8")
    registry = types.ModuleType("agents.registry")
    registry.AGENTS = {"claude-code": {"id": "claude-code", "label": "Claude Code CLI"}}
    monkeypatch.setitem(sys.modules, "agents.registry", registry)
    with patch("workbench.agent_catalog.docker_objects", return_value={"docker": True, "image": True, "agy_volume": True}):
        entries = {e["id"]: e for e in agent_catalog.agent_listing(tmp_path, include_public_catalogs=False)}
    assert entries["claude-code"]["ready"] is True and entries["claude-code"]["label"] == "Claude Code CLI"
    assert "agents package" not in entries["antigravity"]["missing"]


def test_model_membership_follows_agent_provider():
    assert agent_catalog.model_error("codex", "gpt-5.6-sol") is None
    assert agent_catalog.model_error("claude-code", "claude-opus-5-5") is None
    assert agent_catalog.model_error("antigravity", "claude-opus-5-5-high") is None
    assert agent_catalog.model_error("opencode", "openrouter/qwen/qwen3.8-27b") is None
    assert agent_catalog.model_error("bare", "nanogpt/qwen/qwen3.8-flash") is None
    assert agent_catalog.model_error("codex", "openrouter/qwen/qwen3.8-27b")
    assert agent_catalog.model_error("claude-code", "claude-opus-5-5-high")
    assert agent_catalog.model_error("opencode", "gpt-5.6-sol")
    assert agent_catalog.model_error("opencode", "openrouter/no-vendor")
    assert agent_catalog.model_error("opencode", "vast/q3.8-27b-fp8") is None
    assert agent_catalog.model_error("bare", "vast/q3.8-27b-fp8")
    assert agent_catalog.model_error("opencode", "vast/")


# ---------------------------------------------------------------- preview / matrix

MATRIX = {"harnesses": [{"id": "agentic"}, {"id": "agentic", "options": {"driver": "agent"}},
                         {"id": "avo", "options": {"world_model_mode": "final-only"}},
                         {"id": "avo", "options": {"world_model_mode": "between-hypotheses"}}],
          "agents": ["codex", "claude-code"], "models": ["gpt-5.6-sol", "claude-sonnet-5-5"],
          "efforts": ["low", "high"], "games": ["ps_modality-v1"]}


def test_harnesses_endpoint_lists_the_registry(tmp_path):
    with client(tmp_path) as api:
        listing = {f["id"]: f for f in api.get("/api/workbench/harnesses").json()["harnesses"]}
    assert set(listing) == {"agentic", "avo", "harness2", "planner_loop", "planner_check"}
    assert {o["name"] for o in listing["agentic"]["options"]} == {"max_steps", "driver", "memento", "restore_context", "carry_moves", "turn_timeout",
                                                                   "temperature", "hide_budget", "start", "stop_after_levels", "start_level", "one_level"}
    assert listing["avo"]["optimizer"] is True and listing["agentic"]["optimizer"] is False


def test_preview_builds_matrix_with_contract_commands_and_never_starts(tmp_path, monkeypatch):
    monkeypatch.delenv("WORKBENCH_BACKEND_URL", raising=False)
    with client(tmp_path) as api, patch("workbench.experiments.subprocess.Popen") as popen:
        response = api.post("/api/workbench/runs/preview", json=MATRIX)
        popen.assert_not_called()
    assert response.status_code == 200, response.text
    data = response.json()
    # Valid pairs: codex×gpt and claude-code×claude → 2 × 2 efforts × 4 harness choices.
    assert data["count"] == len(data["runs"]) == 16
    assert any("Skipped codex × claude-sonnet-5-5" in w for w in data["warnings"])
    for run in data["runs"]:
        command = run["command"]
        assert command[:5] == LAUNCH
        assert arg(command, "--harness") == run["harness"] and arg(command, "--agent") == run["agent"]
        assert "framework" not in run
        assert arg(command, "--backend-url") == "http://host.docker.internal:8000"
        assert arg(command, "--max-wall-seconds") == "0"
        if run["harness"] == "avo":
            assert arg(command, "--optimizer-model") == run["model"]
            assert arg(command, "--world-model-mode") == run["options"]["world_model_mode"]
            assert "--max-steps" not in command and arg(command, "--max-evaluations") == "8"
        else:
            assert arg(command, "--max-steps") == "200" and arg(command, "--driver") == run["options"]["driver"]
            assert "--max-evaluations" not in command and "--world-model-mode" not in command
        assert "--provider" not in command
    # Matched rows share a match id across harnesses, so the two Baseline drivers and AVO compare in one launch.
    matched = [r for r in data["runs"] if r["agent"] == "codex" and r["effort"] == "low"]
    assert {r["variant"] for r in matched} == {"Baseline", "Baseline · agent", "AVO · research score"}
    assert len({r["match_id"] for r in matched}) == 1


def test_options_optimizer_and_provider_pin_reach_commands(tmp_path):
    body = {"harnesses": [{"id": "avo", "options": {"max_evaluations": 3, "research_moves": 50}}],
            "agents": ["opencode"], "models": ["openrouter/qwen/qwen3.8-27b"],
            "optimizer_model": "openrouter/deepseek/deepseek-v4.1-flash", "optimizer_effort": "max",
            "efforts": ["high"], "games": ["ps_modality-v1"], "provider": "chutes",
            "backend_url": "http://10.0.0.5:8000/", "max_wall_seconds": 3600}
    with client(tmp_path) as api:
        run = api.post("/api/workbench/runs/preview", json=body).json()["runs"][0]
    command = run["command"]
    assert arg(command, "--optimizer-model") == "openrouter/deepseek/deepseek-v4.1-flash"
    assert arg(command, "--optimizer-effort") == "max" and arg(command, "--effort") == "high"
    assert arg(command, "--provider") == "chutes" and arg(command, "--backend-url") == "http://10.0.0.5:8000"
    assert [arg(command, f) for f in ("--max-wall-seconds", "--max-evaluations", "--research-moves")] == \
        ["3600", "3", "50"]
    assert "--fitness" not in command and run["variant"] == "AVO · research score"


@pytest.mark.parametrize("change, status, message", [
    ({"harnesses": [{"id": "agentic", "options": {"world_model_mode": "between-hypotheses"}}]}, 400, "no option"),
    ({"optimizer_model": "gpt-5.6-sol"}, 400, "optimizer"),
    ({"harnesses": [{"id": "agentic", "options": {"max_steps": 0}}]}, 400, "--max-steps"),
    ({"harnesses": [{"id": "avo", "options": {"world_model_mode": "never"}}]}, 400, "--world-model-mode"),
    ({"provider": "chutes"}, 400, "bare and lean-loop"),
    ({"agents": ["bare"], "models": ["nanogpt/qwen/x"], "provider": "chutes"}, 400, "opencode agent only"),
    ({"agents": ["codex"], "models": ["claude-opus-5-5"]}, 400, "anthropic"),
    ({"agents": ["codex", "opencode"], "models": ["claude-opus-5-5"]}, 400, "No selected agent"),
    ({"games": [f"g{i}" for i in range(30)], "repeats": 5}, 400, "at most 120"),
    ({"harnesses": [{"id": "nope"}]}, 422, None),
    ({"kind": "avo"}, 422, None),
    ({"max_wall_seconds": -1}, 422, None),
    ({"efforts": ["minimal"]}, 422, None),
    ({"agents": ["tools"]}, 422, None),
])
def test_request_validation(tmp_path, change, status, message):
    body = {"harnesses": [{"id": "agentic"}], "agents": ["codex"], "models": ["gpt-5.6-sol"],
            "games": ["ps_modality-v1"], **change}
    with client(tmp_path) as api, patch("workbench.experiments.subprocess.Popen") as popen:
        for endpoint in ("/runs/preview", "/runs"):
            response = api.post("/api/workbench" + endpoint, json=body)
            assert response.status_code == status, response.text
            if message:
                assert message in response.json()["detail"]
        popen.assert_not_called()


def test_enqueue_is_routed_to_its_dedicated_backend_in_a_mixed_matrix(tmp_path):
    body = {"harnesses": [{"id": "agentic"}], "agents": ["codex"], "models": ["gpt-5.6-sol"],
            "games": ["ps_enqueue-v1", "ps_modality-v1"]}
    with client(tmp_path) as api:
        data = api.post("/api/workbench/runs/preview", json=body).json()
    urls = {r["game_id"]: arg(r["command"], "--backend-url") for r in data["runs"]}
    assert urls == {"ps_enqueue-v1": "http://host.docker.internal:8001", "ps_modality-v1": "http://host.docker.internal:8000"}
    assert any("start-enqueue-backend.ps1" in w for w in data["warnings"])


def test_backend_url_default_comes_from_one_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_BACKEND_URL", "http://arc.local:9000")
    body = {"harnesses": [{"id": "agentic"}], "agents": ["codex"], "models": ["gpt-5.6-sol"], "games": ["g"]}
    with client(tmp_path) as api:
        run = api.post("/api/workbench/runs/preview", json=body).json()["runs"][0]
    assert arg(run["command"], "--backend-url") == "http://arc.local:9000"


# ---------------------------------------------------------------- launch

def test_launch_writes_matrix_manifest_and_detaches_one_worker(tmp_path):
    body = {**MATRIX, "label": "Qwen modality", "parallel": 3}
    with client(tmp_path) as api, patch("workbench.experiments.subprocess.Popen") as popen:
        response = api.post("/api/workbench/runs", json=body)
    assert response.status_code == 202, response.text
    job_id = response.json()["job_id"]
    assert "qwen-modality" in job_id
    popen.assert_called_once()
    assert popen.call_args.args[0][1:] == ["-m", "workbench.experiment_job", str(tmp_path / job_id)]
    manifest = json.loads((tmp_path / job_id / "job.json").read_text())
    assert manifest["config"]["kind"] == "matrix" and manifest["config"]["parallel"] == 3
    assert len(manifest["runs"]) == 16
    campaign = next(r for r in manifest["runs"] if r["harness"] == "avo")
    assert "framework" not in campaign and campaign["agent"] in {"codex", "claude-code"}
    assert campaign["id"].endswith("/campaign") and campaign["launcher"] == "harnesses"
    # The catalog shows queued rows with normalized identity before artifacts exist.
    rows = {r["id"]: r for r in snapshot(tmp_path, {})["runs"]}
    assert rows[campaign["id"]]["harness"] == "avo" and rows[campaign["id"]]["agent"] == campaign["agent"]
    assert rows[campaign["id"]]["variant"] == "AVO · research score"


# ---------------------------------------------------------------- worker budgets

def test_unlimited_wall_harness_batch_has_no_deadline_and_completes(tmp_path):
    assert batch_deadline({"budget": {"max_wall_seconds": 0}}, 100.0) is None
    assert batch_deadline({"launcher": "harnesses", "budget": {"max_wall_seconds": 60}}, 100.0) is None
    assert batch_deadline({"max_hours": 1}, 100.0) == 100.0 + 3600 + 600
    assert batch_deadline({"max_hours": 0}, 100.0) is None
    marker = tmp_path / "finished"
    command = [sys.executable, "-c", f"import time; from pathlib import Path; time.sleep(.1); Path({str(marker)!r}).touch()"]
    write_json(tmp_path / "job.json", {"config": {"kind": "matrix", "launcher": "harnesses", "parallel": 1,
                                                  "budget": {"max_wall_seconds": 0}},
                                       "runs": [{"launcher": "harnesses", "harness": "claude-code", "kind": "codex",
                                                 "max_wall_seconds": 0, "output": str(tmp_path / "run-0001"),
                                                 "command": command, "status": "queued"}]})
    with patch("workbench.experiment_job.time.time", side_effect=range(1000, 10_000_000, 100_000)):
        run_job(tmp_path)
    assert marker.exists()
    assert json.loads((tmp_path / "job.json").read_text())["status"] == "completed"


def test_overdue_child_is_backstopped_only_with_a_finite_wall():
    row = {"launcher": "harnesses", "max_wall_seconds": 60, "started_at": 0}
    assert overdue(row, 60 + 599) is False and overdue(row, 60 + 600) is True
    assert overdue({**row, "max_wall_seconds": 0}, 10**9) is False
    assert overdue({**row, "launcher": None}, 10**9) is False


def test_worker_rejects_unknown_agent_rows(tmp_path):
    write_json(tmp_path / "job.json", {"config": {"parallel": 1, "budget": {}}, "runs": [
        {"launcher": "harnesses", "harness": "raw", "kind": "codex", "output": str(tmp_path / "r"),
         "command": ["x"], "status": "queued"}]})
    with patch("workbench.experiment_job.subprocess.Popen") as start:
        run_job(tmp_path)
        start.assert_not_called()
    assert "unknown agent" in json.loads((tmp_path / "job.json").read_text())["error"]


# ---------------------------------------------------------------- resume

def spec(**values):
    return {"schema": "run-spec-v1", "created_at": "2026-10-15T09:00:00Z", **values}


def test_resume_agentic_continues_parent_into_new_directory_once(tmp_path):
    run = "output/workbench/job-a/run-0001"
    put(tmp_path, run + "/run_spec.json", spec(mode="baseline-plus", harness="claude-code", model="claude-sonnet-5-5",
                                              effort="high", game_id="ps_modality-v1",
                                              backend_url="http://host.docker.internal:8000",
                                              budget={"max_wall_seconds": 0, "max_steps": 300}))
    put(tmp_path, run + "/result.json", {"solved": False, "reason": "step_budget_exhausted"})
    with client(tmp_path) as api, patch("workbench.experiments.subprocess.Popen") as popen:
        response = api.post("/api/workbench/runs/resume", json={"run_id": run})
        assert response.status_code == 202, response.text
        assert api.post("/api/workbench/runs/resume", json={"run_id": run}).status_code == 409
    popen.assert_called_once()
    job = json.loads((tmp_path / response.json()["job_id"] / "job.json").read_text())
    command = job["runs"][0]["command"]
    assert command[:5] == LAUNCH and arg(command, "--harness") == "agentic" and arg(command, "--agent") == "claude-code"
    assert arg(command, "--continue-from") == str(tmp_path / run)
    assert arg(command, "--output-dir") != str(tmp_path / run) and arg(command, "--max-steps") == "300"
    assert job["recovery_of"] == run


def test_resume_campaign_copies_lineage_and_passes_resume(tmp_path):
    run = "output/workbench/job-b/run-0001/campaign"
    put(tmp_path, "output/workbench/job-b/run-0001/run_spec.json", spec(
        mode="campaign", harness="opencode", model="openrouter/qwen/qwen3.8-27b",
        optimizer_model="openrouter/qwen/qwen3.8-27b", effort="high", optimizer_effort="low", game_id="ps_modality-v1",
        backend_url="http://host.docker.internal:8000", world_model_mode="between-hypotheses", provider="chutes",
        budget={"max_wall_seconds": 0, "max_evaluations": 4, "research_moves": 100, "solver_moves": 200}))
    put(tmp_path, run + "/evolution_config.json", {"max_evaluations": 4, "world_model_mode": "between-hypotheses",
                                                   "profile_settings": {"game_id": "ps_modality-v1"}})
    put(tmp_path, run + "/lineage.json", {"candidates": [{"candidate_id": "x_0001"}], "evaluations": []})
    with client(tmp_path) as api, patch("workbench.experiments.subprocess.Popen"):
        response = api.post("/api/workbench/runs/resume", json={"run_id": run})
    assert response.status_code == 202, response.text
    command = json.loads((tmp_path / response.json()["job_id"] / "job.json").read_text())["runs"][0]["command"]
    assert "--resume" in command and "--continue-from" not in command
    assert arg(command, "--world-model-mode") == "between-hypotheses" and arg(command, "--provider") == "chutes"
    assert (tmp_path / response.json()["run_id"] / "lineage.json").is_file()
    assert json.loads((tmp_path / "output/workbench/job-b/run-0001/recovery.json").read_text())["resumed_as"] == response.json()["run_id"]


def test_resume_rejects_legacy_agents_solved_and_active_runs(tmp_path):
    put(tmp_path, "output/raw/run_config.json", {"condition": "baseline", "harness": "raw", "model": "openrouter/a/b",
                                                 "game_id": "g", "reasoning_effort": "low"})
    put(tmp_path, "output/solved/run_config.json", {"condition": "baseline", "model": "gpt-5.6-sol", "game_id": "g"})
    put(tmp_path, "output/solved/result.json", {"solved": True})
    active = "output/workbench/live/run-0001"
    put(tmp_path, active + "/run_config.json", {"condition": "baseline", "model": "gpt-5.6-sol", "game_id": "g"})
    import time
    put(tmp_path, "output/workbench/live/job.json", {"heartbeat": time.time(), "status": "running",
                                                       "runs": [{"id": active, "status": "running"}]})
    with client(tmp_path) as api, patch("workbench.experiments.subprocess.Popen") as popen:
        assert api.post("/api/workbench/runs/resume", json={"run_id": "output/raw"}).status_code == 409
        assert api.post("/api/workbench/runs/resume", json={"run_id": "output/solved"}).status_code == 400
        assert api.post("/api/workbench/runs/resume", json={"run_id": active}).status_code == 409
        assert api.post("/api/workbench/runs/resume", json={"run_id": "output/../x"}).status_code == 400
        popen.assert_not_called()


# ---------------------------------------------------------------- catalog normalization

def test_catalog_normalizes_legacy_and_run_spec_runs(tmp_path):
    put(tmp_path, "output/tools/run_config.json", {"condition": "baseline-plus-plus", "harness": "tools",
                                                   "model": "openrouter/a/b", "reasoning_effort": "max", "game_id": "g",
                                                   "max_steps": 50})
    put(tmp_path, "output/raw/run_config.json", {"condition": "baseline", "harness": "raw", "model": "openrouter/a/b"})
    put(tmp_path, "output/codex/run_config.json", {"condition": "baseline", "model": "gpt-5.5"})
    put(tmp_path, "output/old/campaign/evolution_config.json", {"agent_backend": "opencode", "player": {"model": "m", "effort": "low"},
                                                                "profile_settings": {"game_id": "g"}, "max_evaluations": 3})
    put(tmp_path, "output/new/run-0001/run_spec.json", spec(mode="baseline", harness="antigravity",
                                                            model="gemini-3.8-flash-high", game_id="g2", effort="high",
                                                            budget={"max_wall_seconds": 0, "max_steps": 9}))
    put(tmp_path, "output/new/run-0002/run_spec.json", spec(mode="campaign", harness="claude-code", model="claude-opus-5-5",
                                                            game_id="g3", effort="max", world_model_mode="final-only"))
    put(tmp_path, "output/new/run-0002/campaign/evolution_config.json", {"profile_settings": {"game_id": "g3"}})
    v2 = {"schema": "run-spec-v2", "harness": "opencode", "model": "openrouter/a/b", "effort": "low", "game_id": "g4",
          "max_wall_seconds": 60}
    put(tmp_path, "output/new/run-0003/run_spec.json", {**v2, "framework": "baseline", "options": {"max_steps": 7, "notes": True}})
    put(tmp_path, "output/new/run-0004/run_spec.json", {**v2, "framework": "avo",
                                                         "options": {"world_model_mode": "between-hypotheses"}})
    put(tmp_path, "output/new/run-0004/campaign/evolution_config.json", {"profile_settings": {"game_id": "g4"}})
    rows = {r["id"]: r for r in snapshot(tmp_path, {})["runs"]}
    assert (rows["output/tools"]["variant"], rows["output/tools"]["agent"], rows["output/tools"]["effort"]) == ("Baseline", "bare", "max")
    assert rows["output/raw"]["agent"] == "bare-raw (legacy)" and rows["output/raw"]["resumable"] is False
    assert (rows["output/codex"]["harness"], rows["output/codex"]["variant"], rows["output/codex"]["agent"]) == \
        ("agentic", "Baseline · no notes (old)", "codex")
    old = rows["output/old/campaign"]
    assert (old["harness"], old["agent"], old["spec_source"]) == ("avo", "opencode (legacy)", "legacy")
    new = rows["output/new/run-0001"]  # discovered from run_spec.json alone
    assert (new["harness"], new["agent"], new["model"], new["game_id"], new["budget"]) == \
        ("agentic", "antigravity", "gemini-3.8-flash-high", "g2", 9)
    assert new["spec_source"] == "run_spec" and new["agent_backend"] == "antigravity"
    campaign = rows["output/new/run-0002/campaign"]
    assert (campaign["harness"], campaign["agent"], campaign["effort"]) == ("avo", "claude-code", "max")
    assert "output/new/run-0002" not in rows
    v2 = rows["output/new/run-0003"]  # run-spec-v2 names the harness (as "framework", id "baseline") and its options
    assert (v2["harness"], v2["agent"], v2["variant"], v2["options"], v2["max_wall_seconds"]) == \
        ("agentic", "opencode", "Baseline", {"max_steps": 7, "notes": True}, 60)
    assert (rows["output/new/run-0004/campaign"]["harness"], rows["output/new/run-0004/campaign"]["world_model_mode"]) == \
        ("avo", "between-hypotheses")
    assert "output/new/run-0004" not in rows


def test_record_exposes_agent_events_when_present_and_legacy_otherwise(tmp_path):
    put(tmp_path, "output/legacy/run_config.json", {"condition": "baseline", "model": "gpt-5.5"})
    run = put(tmp_path, "output/new/run_spec.json", spec(mode="baseline-plus", harness="codex", model="gpt-5.6-sol", game_id="g"))
    events = [{"schema": "agent-event-v1", "t": "2026-10-15T09:00:00Z", "role": "player", "turn": 1, "type": "command",
               "text": "ls", "output": "x" * 20000, "exit_code": 0, "harness": "codex", "secret_extra": "dropped"},
              {"t": "2026-10-15T09:00:01Z", "role": "player", "turn": 1, "type": "turn_end", "harness": "codex"}]
    (run / "agent_events.jsonl").write_text("\n".join(map(json.dumps, events)) + "\nnot json\n", encoding="utf-8")
    put(tmp_path, "output/new/workspace/notes/plan.md", "# plan")
    with client(tmp_path) as api:
        legacy = api.get("/api/workbench/record", params={"run": "output/legacy"}).json()
        record = api.get("/api/workbench/record", params={"run": "output/new", "events_limit": 1}).json()
        file = api.get("/api/workbench/record/file", params={"run": "output/new", "file": "agent_events.jsonl"})
        note = api.get("/api/workbench/record/file", params={"run": "output/new", "file": "workspace/notes/plan.md"})
    assert legacy["agent_events"] is None and legacy["normalized"]["harness"] == "agentic"
    assert record["run_spec"]["harness"] == "codex" and record["normalized"]["spec_source"] == "run_spec"
    assert record["agent_events"]["total"] == 2 and record["agent_events"]["invalid_lines"] == 1
    assert record["agent_events"]["truncated"] is True and record["agent_events"]["events"][0]["type"] == "turn_end"
    assert record["agent_events"]["events"][0]["schema"] == "agent-event-v1"
    assert "agent_events.jsonl" in record["files"] and "workspace/notes/plan.md" in record["files"]
    assert file.status_code == 200 and note.status_code == 200
    with client(tmp_path) as api:
        full = api.get("/api/workbench/record", params={"run": "output/new"}).json()["agent_events"]["events"][0]
    assert "secret_extra" not in full and full["output"].endswith("[truncated]") and len(full["output"]) < 16100


def test_notes_history_lists_turns_with_their_moves_and_diffs_one_turn(tmp_path):
    run = put(tmp_path, "output/new/run_spec.json", spec(mode="baseline-plus", harness="codex", model="m", game_id="g"))
    turns = [{"timestamp": "2026-11-01T10:00:00", "turn_kind": "game_action", "turn": 1},
             {"timestamp": "2026-11-01T10:01:00", "turn_kind": "game_action", "turn": 2},  # a correction: no move
             {"timestamp": "2026-11-01T10:02:00", "turn_kind": "game_action", "turn": 3},
             {"timestamp": "2026-11-01T10:03:00", "turn_kind": "final_world_model", "turn": 4}]
    (run / "turns.jsonl").write_text("\n".join(map(json.dumps, turns)) + "\n", encoding="utf-8")
    moves = [{"timestamp": "2026-11-01T10:00:00", "decision": 1, "action_index": 1},
             {"timestamp": "2026-11-01T10:02:01", "decision": 3, "action_index": 2}]
    (run / "transitions.jsonl").write_text("\n".join(map(json.dumps, moves)) + "\n", encoding="utf-8")
    for turn, text in ((1, "a\nb"), (2, "a\nb"), (3, "a\nc"), (4, "a\nc")):
        put(tmp_path, f"output/new/notes_history/turn-{turn:04d}/state.md", text)
    put(tmp_path, "output/new/notes_history/turn-0003/world_model.md", "rules")
    put(tmp_path, "output/new/notes_history/turn-0003/.hidden", "x")
    with client(tmp_path) as api:
        listing = api.get("/api/workbench/record/notes_history", params={"run": "output/new"}).json()["turns"]
        third = api.get("/api/workbench/record/notes_history/turn", params={"run": "output/new", "turn": 3}).json()
        first = api.get("/api/workbench/record/notes_history/turn", params={"run": "output/new", "turn": 1}).json()
        missing = api.get("/api/workbench/record/notes_history/turn", params={"run": "output/new", "turn": 9})
        outside = api.get("/api/workbench/record/notes_history", params={"run": "output/../.."})
    assert [(t["turn"], t["kind"], t["action_index"]) for t in listing] == [
        (1, "game_action", 1), (2, "game_action", None), (3, "game_action", 2), (4, "final_world_model", None)]
    assert listing[2]["files"] == ["state.md", "world_model.md"]
    assert third["previous"] == 2 and third["files"] == {"state.md": "a\nc", "world_model.md": "rules"}
    assert "-b" in third["diffs"]["state.md"] and "+c" in third["diffs"]["state.md"]
    assert "+rules" in third["diffs"]["world_model.md"]
    assert first["previous"] is None and first["diffs"]["state.md"].startswith("--- /dev/null")
    assert missing.status_code == 404 and outside.status_code == 400


def test_calls_list_and_one_call_say_what_the_previous_call_already_sent(tmp_path):
    put(tmp_path, "output/new/run_spec.json", spec(mode="baseline-plus", harness="opencode", model="m", game_id="g"))
    system, first = {"role": "system", "content": "S"}, {"role": "user", "content": "turn 1"}
    calls = [[system, first], [system, first, {"role": "assistant", "content": "A"}], [system, {"role": "user", "content": "summary"}]]
    for folder in ("calls", "improver/sessions/coach-1/calls"):
        for number, messages in enumerate(calls, 1):
            put(tmp_path, f"output/new/{folder}/{number:04d}.json",
                {"call": number, "turn": 1, "method": "POST", "status": 200,
                 "request": {"messages": messages, "temperature": 1}, "images": [],
                 "response": {"content": "ACTION1", "tool_calls": [{"name": "bash"}], "usage": {"prompt_tokens": 9}},
                 "response_raw": f"{number:04d}.response.txt"})
    put(tmp_path, "output/new/calls/0001.response.txt", "data: {}")
    put(tmp_path, "output/new/workspace/calls/0001.json", {})  # the agent's own files are not sessions
    with client(tmp_path) as api:
        folders = api.get("/api/workbench/record/calls/folders", params={"run": "output/new"}).json()["folders"]
        rows = api.get("/api/workbench/record/calls", params={"run": "output/new"}).json()["calls"]
        coach = api.get("/api/workbench/record/calls", params={"run": "output/new", "folder": "improver/sessions/coach-1/calls"})
        second = api.get("/api/workbench/record/calls/one", params={"run": "output/new", "call": 2}).json()
        third = api.get("/api/workbench/record/calls/one", params={"run": "output/new", "call": 3}).json()
        raw = api.get("/api/workbench/record/calls/file", params={"run": "output/new", "name": "0001.response.txt"})
        bad = api.get("/api/workbench/record/calls/file", params={"run": "output/new", "name": "../run_spec.json"})
        outside = api.get("/api/workbench/record/calls", params={"run": "output/new", "folder": "../other/calls"})
        record = api.get("/api/workbench/record", params={"run": "output/new"}).json()
    assert [f["folder"] for f in folders] == ["calls", "improver/sessions/coach-1/calls"]
    assert [(r["call"], r["messages"], r["tool_calls"]) for r in rows] == [(1, 1, ["bash"]), (2, 2, ["bash"]), (3, 1, ["bash"])]
    assert coach.status_code == 200 and len(coach.json()["calls"]) == 3
    assert second["view"]["system"] == ["S"] and (second["previous_messages"], second["unchanged_messages"]) == (1, 1)
    assert (third["previous_messages"], third["unchanged_messages"]) == (2, 0)  # the context was rewritten
    assert raw.text == "data: {}" and bad.status_code == 422 and outside.status_code == 400 and record["has_calls"] is True


def test_prompt_build_is_the_conversation_once_with_ours_split_from_the_harness(tmp_path):
    put(tmp_path, "output/new/run_spec.json", spec(mode="baseline-plus", harness="opencode", model="m", game_id="g"))
    put(tmp_path, "output/new/session.json", {"harness": "opencode", "model": "m", "role": "player"})
    put(tmp_path, "output/new/system_prompt.txt", "Play the game.\n")
    put(tmp_path, "output/new/sent.jsonl", json.dumps({"turn": 1, "instruction": "Turn 1: choose a move."}) + "\n")
    system = {"role": "system", "content": "You are opencode.\nInstructions from: SYSTEM_PROMPT.md\nPlay the game.\n"}
    first = {"role": "user", "content": [{"type": "text", "text": "Turn 1: choose a move."},
                                         {"type": "text", "text": "<system-reminder>harness note</system-reminder>"}]}
    tools = [{"type": "function", "function": {"name": "bash", "description": "Run a command.\nMore.", "parameters": {}}}]
    replies = [{"content": "", "reasoning": "look first", "tool_calls": [{"id": "c1", "name": "bash", "arguments": "{\"command\": \"ls\"}"}]},
               {"content": "ACTION1"}]
    requests = [[system, first], [system, first, {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "frame.png"}]]
    for number, (messages, reply) in enumerate(zip(requests, replies), 1):
        put(tmp_path, f"output/new/calls/{number:04d}.json", {"call": number, "turn": 1, "method": "POST", "status": 200,
            "request": {"messages": messages, "tools": tools, "temperature": 1}, "images": [], "response": reply})
    with client(tmp_path) as api:
        runs = api.get("/api/workbench/prompt-builds").json()["runs"]
        build = api.get("/api/workbench/prompt-builds/one", params={"run": "output/new"}).json()
    assert [(r["id"], [s["folder"] for s in r["sessions"]], r["sessions"][0]["role"]) for r in runs] == [
        ("output/new", ["calls"], "player")]
    assert [(p["source"], p["text"]) for p in build["system"]] == [
        ("harness", "You are opencode.\nInstructions from: SYSTEM_PROMPT.md\n"), ("ours", "Play the game.\n")]
    assert build["tools"][0]["name"] == "bash"
    first_call, second_call = build["calls"]  # one item per model call: what was new in its request, its answer
    us, harness_note = first_call["sent"]
    assert [(p["source"], p["text"]) for p in us["pieces"] + harness_note["pieces"]] == [
        ("ours", "Turn 1: choose a move."), ("harness", "<system-reminder>harness note</system-reminder>")]
    assert (first_call["answer"]["thinking"], first_call["answer"]["tool_calls"]) == ("look first", ['bash({"command": "ls"})'])
    # The model's own answer is not repeated in the next request's new part; the tool result is.
    [result] = second_call["sent"]
    assert (result["who"], result["of"], result["text"]) == ("result", 'bash({"command": "ls"})', "frame.png")
    assert second_call["answer"]["text"] == "ACTION1"

# ---------------------------------------------------------------- ported Vite routes

def campaign_fixture(root: Path) -> str:
    run = "output/avo-test/campaign"
    put(root, run + "/evolution_config.json", {"profile_settings": {"game_id": "ps_sokoban_basic-v1"},
                                               "player": {"model": "gpt-5.6-sol", "max_environment_steps": 30},
                                               "optimizer_model": "gpt-6-astra", "max_evaluations": 2,
                                               "fresh_solver_max_environment_steps": 40})
    put(root, run + "/lineage.json", {"candidates": [{"candidate_id": "x_0001"}],
                                      "evaluations": [{"candidate_id": "x_0001", "fitness": 1, "success": False,
                                                       "score": {"win_levels": 3}}]})
    evidence = [{"type": "episode_started", "sequence": 1, "recorded_at": "2026-10-15T09:00:00Z",
                 "payload": {"observation": {"status": "PLAYING", "payload": {"frame": [[[0]]]}}}},
                {"type": "transition", "sequence": 2, "recorded_at": "2026-10-15T09:00:05Z",
                 "payload": {"action": {"id": "ACTION4"}, "after": {"status": "PLAYING",
                             "progress": {"levels_completed": 1, "win_levels": 3}, "payload": {"frame": [[[1]]]}}}}]
    put(root, run + "/x_0001/research/evidence.jsonl", "\n".join(map(json.dumps, evidence)) + "\n")
    put(root, run + "/x_0001/research/analysis/conversation.jsonl", "\n".join(map(json.dumps, [
        {"type": "reasoning", "role": "assistant_reasoning", "recorded_at": "2026-10-15T09:00:03Z", "turn": 1,
         "item": {"content": "Push right"}},
        {"type": "commandExecution", "role": "tool", "recorded_at": "2026-10-15T09:00:04Z",
         "item": {"command": "python avo_tool.py act ACTION4", "aggregatedOutput": "ok", "exitCode": 0}}])) + "\n")
    put(root, run + "/x_0001/STRATEGY.md", "# strategy")
    put(root, run + "/x_0001/research/model_requests/request-1.json", {"secret": "hidden"})
    put(root, run + "/optimizer_analysis/agent_events.jsonl", json.dumps(
        {"schema": "agent-event-v1", "t": "2026-10-15T09:00:00Z", "role": "optimizer", "turn": 1, "type": "message",
         "text": "Registering x_0001", "harness": "claude-code"}) + "\n")
    return run


def test_avo_snapshot_runs_logs_and_artifacts(tmp_path):
    run = campaign_fixture(tmp_path)
    with client(tmp_path) as api:
        runs = api.get("/api/workbench/avo/runs").json()["runs"]
        snap = api.get("/api/workbench/avo/run", params={"run": run}).json()
        logs = api.get("/api/workbench/avo/logs", params={"run": run, "scope": "x_0001", "stream": "all"}).json()
        outer = api.get("/api/workbench/avo/logs", params={"run": run, "scope": "outer"}).json()
        artifacts = api.get("/api/workbench/avo/artifacts", params={"run": run}).json()["artifacts"]
        artifact = api.get("/api/workbench/avo/artifact", params={"run": run, "path": "x_0001/STRATEGY.md"}).json()
        bad = [api.get("/api/workbench/avo/artifact", params={"run": run, "path": p}).status_code
               for p in ("../../../.env", "%2e%2e/%2e%2e/x.json", "x_0001/research/model_requests/request-1.json", "x.exe")]
        invalid = api.get("/api/workbench/avo/run", params={"run": "output/../avo-test/campaign"})
        missing = api.get("/api/workbench/avo/run", params={"run": "nope"})
    assert [r["run_id"] for r in runs] == [run]
    assert snap["phase"] == "research" and snap["current"] == "x_0001" and snap["win_levels"] == 3
    assert snap["score"] == "solver"  # recorded before the fitness option
    assert snap["research"]["actions"] == 1 and snap["frame_sessions"][0]["phase"] == "research"
    assert snap["candidates"][0]["research"]["fallback_frame"] == [[[1]]]
    titles = {e["title"] for e in logs["entries"]}
    assert {"Model reasoning", "avo_tool · act", "ACTION4 → PLAYING"} <= titles
    assert outer["entries"][0]["body"] == "Registering x_0001" and outer["entries"][0]["category"] == "conversation"
    paths = {a["path"] for a in artifacts}
    assert "x_0001/STRATEGY.md" in paths and not any("model_requests" in p for p in paths)
    assert artifact == {"path": "x_0001/STRATEGY.md", "size": 10, "truncated": False, "content": "# strategy"}
    assert bad == [403, 403, 403, 403]
    assert invalid.status_code == 400 and "error" in invalid.json()
    assert missing.status_code == 400


def test_avo_snapshot_of_a_research_score_campaign_has_no_fresh_evaluation_phase(tmp_path):
    run = campaign_fixture(tmp_path)
    config = json.loads((tmp_path / run / "evolution_config.json").read_text(encoding="utf-8"))
    put(tmp_path, run + "/evolution_config.json", {**config, "fitness": "research"})
    put(tmp_path, run + "/x_0001/solver/solver.py", "print('scratch')")  # a solver campaign would start its fresh run
    with client(tmp_path) as api:
        snap = api.get("/api/workbench/avo/run", params={"run": run}).json()
    assert snap["score"] == "research" and snap["phase"] == "research"


def test_avo_frame_replays_stored_grid_and_png_without_live_game(tmp_path):
    run = campaign_fixture(tmp_path)
    with client(tmp_path) as api:
        initial = api.get("/api/workbench/avo/frame", params={"run": run, "candidate": "x_0001", "phase": "research", "step": "0"}).json()
        first = api.get("/api/workbench/avo/frame", params={"run": run, "candidate": "x_0001", "phase": "research", "step": "1"}).json()
        outside = api.get("/api/workbench/avo/frame", params={"run": run, "candidate": "x_0001", "phase": "research", "step": "2"})
        unsafe = api.get("/api/workbench/avo/frame", params={"run": run, "candidate": "../x", "phase": "research"})
    assert initial["source"] == "stored_observation_grid" and initial["fallback_frame"] == [[[0]]]
    assert initial["reasoning"] == {"status": "initial"}
    assert first["fallback_frame"] == [[[1]]] and first["reasoning"]["text"] == "Push right"
    assert outside.status_code == 400 and unsafe.status_code == 400
    png = b"\x89PNG\r\n\x1a\nimage"
    phase = tmp_path / run / "x_0001/research"
    (phase / "frames").mkdir()
    (phase / "frames/1.png").write_bytes(png)
    lines = (phase / "evidence.jsonl").read_text().splitlines()
    event = json.loads(lines[1])
    event["payload"]["after"]["metadata"] = {"rendered_frame": {"artifact_path": "frames/1.png", "width": 5, "height": 6}}
    (phase / "evidence.jsonl").write_text(lines[0] + "\n" + json.dumps(event) + "\n")
    with client(tmp_path) as api:
        stored = api.get("/api/workbench/avo/frame", params={"run": run, "candidate": "x_0001", "phase": "research"}).json()
    assert stored["source"] == "stored_observation_png" and stored["rendered_frame"]["width"] == 5
    assert stored["rendered_frame"]["data_url"].startswith("data:image/png;base64,")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for isolated replay")
def test_avo_live_frame_uses_isolated_node_replay(tmp_path):
    from workbench.avo_console import ReplayWorker
    run = campaign_fixture(tmp_path)
    phase = tmp_path / run / "x_0001/research"
    worker = ReplayWorker(Path(__file__).resolve().parents[2])
    try:
        grid = worker.replay("ps_sokoban_basic-v1", "probe", phase / "evidence.jsonl")["frame"]
    finally:
        worker.close()
    lines = [json.loads(line) for line in (phase / "evidence.jsonl").read_text().splitlines()]
    lines[1]["payload"]["after"]["payload"]["frame"] = grid
    (phase / "evidence.jsonl").write_text("\n".join(map(json.dumps, lines)) + "\n")
    with client(tmp_path) as api:
        frame = api.get("/api/workbench/avo/frame", params={"run": run, "candidate": "x_0001", "phase": "research"}).json()
    assert frame["source"] == "isolated_runtime_replay" and frame["replay_exact"] is True
    assert frame["rendered_frame"] and frame["step"] == 1


def test_notes_and_pseudocode_saves_are_allowlisted(tmp_path):
    put(tmp_path, "docs/notes/todo.md", "old")
    put(tmp_path, "docs/pseudocode/manifest.json", [{"file": "entrypoint.md"}])
    with client(tmp_path) as api:
        saved = api.post("/api/workbench/notes", json={"file": "todo.md", "markdown": "a\nb\n"})
        denied = api.post("/api/workbench/notes", json={"file": "../secret.md", "markdown": "x"})
        missing = api.post("/api/workbench/notes", json={"file": "todo.md"})
        broken = api.post("/api/workbench/notes", content=b"{not json", headers={"Content-Type": "application/json"})
        large = api.post("/api/workbench/notes", json={"file": "todo.md", "markdown": "x" * (1024 * 1024 + 1)})
        code = api.post("/api/workbench/pseudocode", json={"file": "entrypoint.md", "markdown": "# entry"})
        unlisted = api.post("/api/workbench/pseudocode", json={"file": "other.md", "markdown": "# x"})
    assert saved.status_code == 200 and saved.json() == {"saved": True}
    assert (tmp_path / "docs/notes/todo.md").read_bytes() == b"a\nb\n"  # no newline translation
    assert (denied.status_code, missing.status_code, broken.status_code, large.status_code) == (403, 400, 400, 413)
    assert denied.json()["error"].startswith("Only notebook files")
    assert code.json() == {"saved": True, "file": "entrypoint.md"}
    assert (tmp_path / "docs/pseudocode/entrypoint.md").read_text() == "# entry"
    assert unlisted.status_code == 403


def test_harness2_record_lists_rollouts_and_catalog_keeps_the_optimizer(tmp_path):
    run = "output/workbench/20261020T104612-abc/run-0001"
    put(tmp_path, f"{run}/run_spec.json", {"schema": "run-spec-v2", "framework": "harness2", "options": {"k": 1},
                                           "harness": "opencode", "model": "nanogpt/qwen/qwen3.8-flash", "effort": "medium",
                                           "optimizer_model": "openrouter/anthropic/claude-opus-4.8", "optimizer_effort": "high",
                                           "game_id": "ps_modality-v1", "max_wall_seconds": 0})
    put(tmp_path, f"{run}/rollouts/base1/run_config.json", {"model": "nanogpt/qwen/qwen3.8-flash"})
    put(tmp_path, f"{run}/rollouts/base1/result.json", {"status": "completed", "levels_completed": 1, "action_count": 40})
    with client(tmp_path) as api:
        record = api.get("/api/workbench/record", params={"run": run}).json()
        row = next(r for r in api.get("/api/workbench/catalog").json()["runs"] if r["id"] == run)
    assert [r["label"] for r in record["rollouts"]] == ["base1"]
    assert record["rollouts"][0]["result"]["levels_completed"] == 1 and record["adoption"] is None
    assert row["optimizer_model"] == "openrouter/anthropic/claude-opus-4.8"
    assert row["rollouts"] == {"done": 1, "total": 5, "current": None, "current_actions": None}


def test_archive_moves_runs_without_touching_their_files(tmp_path):
    run = "output/workbench/20261020T104612-abc/run-0001"
    put(tmp_path, f"{run}/run_spec.json", {"schema": "run-spec-v2", "framework": "baseline", "options": {"max_steps": 5},
                                           "harness": "opencode", "model": "nanogpt/qwen/qwen3.8-flash", "effort": "low",
                                           "game_id": "ps_modality-v1", "max_wall_seconds": 0})
    put(tmp_path, f"{run}/run_config.json", {"model": "nanogpt/qwen/qwen3.8-flash", "game_id": "ps_modality-v1"})
    archived = lambda api: next(r for r in api.get("/api/workbench/catalog").json()["runs"] if r["id"] == run)["archived"]
    with client(tmp_path) as api:
        assert archived(api) is False
        assert api.post("/api/workbench/runs/archive", json={"runs": [run]}).json() == {"archived": [run]}
        assert archived(api) is True and (tmp_path / run / "run_spec.json").is_file()
        assert api.post("/api/workbench/runs/archive", json={"runs": [run], "archived": False}).json() == {"archived": []}
        assert archived(api) is False
        assert api.post("/api/workbench/runs/archive", json={"runs": ["../../etc"]}).status_code == 400
        assert api.post("/api/workbench/runs/archive", json={"runs": []}).status_code == 400


def test_record_reads_a_harness2_agent_rollout(tmp_path):
    rollout = "output/workbench/20261020T142237-x/run-0001/rollouts/base1"
    put(tmp_path, f"{rollout}/run_config.json", {"player": "harness2-agent", "model": "nanogpt/qwen/qwen3.8-27b:thinking",
                                                 "game_id": "ps_modality-v1"})
    with client(tmp_path) as api:
        response = api.get("/api/workbench/record", params={"run": rollout})
    assert response.status_code == 200 and response.json()["normalized"]["model"] == "nanogpt/qwen/qwen3.8-27b:thinking"


def test_a_live_ps_agent_container_marks_a_non_avo_run_running(tmp_path):
    from workbench.catalog import snapshot
    run = "output/workbench/20261020T142237-x/run-0001"
    folder = put(tmp_path, f"{run}/run_spec.json", {"schema": "run-spec-v2", "framework": "harness2", "options": {"k": 1},
                                                    "harness": "opencode", "model": "m", "effort": "low",
                                                    "game_id": "ps_modality-v1", "max_wall_seconds": 0})
    row = next(r for r in snapshot(tmp_path, {str(folder.resolve()).casefold(): "ps-agent-abc"})["runs"] if r["id"] == run)
    assert row["status"] == "running" and row["container"] == "ps-agent-abc"


def test_harness2_record_lists_coach_sessions_and_edits(tmp_path):
    run = "output/workbench/20261020T142237-x/run-0001"
    put(tmp_path, f"{run}/run_spec.json", {"schema": "run-spec-v2", "framework": "harness2", "options": {"k": 1},
                                           "harness": "opencode", "model": "m", "effort": "low", "game_id": "g",
                                           "max_wall_seconds": 0})
    session = f"{run}/improver/sessions/harness2-prop-abc"
    put(tmp_path, f"{session}/session.json", {"model": "nanogpt/qwen/qwen3.8-flash", "started_at": "2026-10-20T14:43:33Z"})
    events = [{"type": "tool", "tool": "read", "text": '{"filePath": "/tmp/x/MISSION.md"}',
               "output": "You are the DOMAIN harness editor for one task"},
              {"type": "file_change", "text": "/tmp/x/context/harness/systemprompt.md"}, {"type": "turn_end", "text": ""}]
    put(tmp_path, f"{session}/agent_events.jsonl", "\n".join(json.dumps(e) for e in events) + "\n")
    put(tmp_path, f"{run}/harnesses/dom1/systemprompt.md", "Push the orange block onto the blue target.")
    put(tmp_path, f"{run}/harnesses/inv1/README.md", "stub")
    with client(tmp_path) as api:
        record = api.get("/api/workbench/record", params={"run": run}).json()
        timeline = api.get("/api/workbench/harness2/session", params={"run": run, "session": "harness2-prop-abc"}).json()
        missing = api.get("/api/workbench/harness2/session", params={"run": run, "session": "nope"})
    assert record["coach_sessions"][0] | {"id": "harness2-prop-abc"} == {
        "id": "harness2-prop-abc", "stage": "DOM", "model": "nanogpt/qwen/qwen3.8-flash", "started_at": "2026-10-20T14:43:33Z",
        "finished": True, "file_changes": 1, "events": 3, "length_cap": False}
    assert record["harness_edits"] == {"dom1": {"systemprompt.md": "Push the orange block onto the blue target."}, "inv1": {}}
    assert timeline["agent_events"]["total"] == 3 and missing.status_code == 404


def test_agent_files_list_every_file_with_its_versions_and_diffs(tmp_path):
    put(tmp_path, "output/new/run_spec.json", spec(mode="baseline-plus", harness="opencode", model="m", game_id="g"))
    rows = [{"at": 3, "label": "after 3 moves", "t": "x", "path": "notes.md", "status": "added", "size": 3, "file": "00003/notes.md"},
            {"at": 5, "label": "after 5 moves", "t": "y", "path": "notes.md", "status": "changed", "size": 7, "file": "00005/notes.md"}]
    put(tmp_path, "output/new/agent_files/index.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    put(tmp_path, "output/new/agent_files/00003/notes.md", "up\n")
    put(tmp_path, "output/new/agent_files/00005/notes.md", "up\ndown\n")
    with client(tmp_path) as api:
        listed = api.get("/api/workbench/record/agent_files", params={"run": "output/new"}).json()
        second = api.get("/api/workbench/record/agent_files/version", params={"run": "output/new", "file": "notes.md", "at": 5}).json()
        missing = api.get("/api/workbench/record/agent_files/version", params={"run": "output/new", "file": "notes.md", "at": 4})
    assert listed["recorded"] and [(f["path"], [v["at"] for v in f["versions"]]) for f in listed["files"]] == [("notes.md", [3, 5])]
    assert second["text"].replace("\r\n", "\n") == "up\ndown\n" and second["previous_label"] == "after 3 moves" and "+down" in second["diff"]
    assert missing.status_code == 404


def test_usage_sums_tokens_time_and_price_over_every_recorded_call(tmp_path):
    put(tmp_path, "output/new/run_spec.json", spec(mode="baseline-plus", harness="opencode", model="m", game_id="g"))
    put(tmp_path, "output/new/launcher.json", {"started_at": "2026-11-03T10:00:00Z"})
    for number, cost in ((1, 0.01), (2, 0.02)):
        put(tmp_path, f"output/new/calls/{number:04d}.json", {"call": number, "method": "POST", "seconds": 2.5, "response": {
            "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "cost": cost,
                      "completion_tokens_details": {"reasoning_tokens": 40}, "prompt_tokens_details": {"cached_tokens": 500}}}})
    with client(tmp_path) as api:
        totals = api.get("/api/workbench/record/usage", params={"run": "output/new"}).json()
    assert {k: totals[k] for k in ("calls", "input", "output", "reasoning", "cached", "model_seconds", "priced_calls")} == {
        "calls": 2, "input": 2000, "output": 100, "reasoning": 80, "cached": 1000, "model_seconds": 5.0, "priced_calls": 2}
    assert round(totals["cost_usd"], 4) == 0.03 and totals["started"] == "2026-11-03T10:00:00Z" and totals["ended"] is None

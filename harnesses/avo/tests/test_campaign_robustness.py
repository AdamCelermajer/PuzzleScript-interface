"""Campaign robustness: failures stop or are recorded, resumes keep their clock and settings, candidates stay
apart from the campaign's own files and from agent configuration."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agents.base import AgentError, TurnResult
from harnesses.avo import evolve
from harnesses.avo.core.agent_backend import AgentRunResult
from harnesses.avo.evolution.candidate import validate_candidate_id
from harnesses.avo.evolution.evaluator import CandidateEvaluator, PlayerEvaluationConfig
from harnesses.avo.evolution.gateway import EvolutionBudget, EvolutionGateway
from harnesses.avo.evolution.store import EvolutionStore
from harnesses.avo.evolution.tool_server import EvolutionFileToolServer
from harnesses.avo.harness import check_resume
from harnesses.avo.isolation import IsolationError
from harnesses.avo.run_once import PlayerRunResult, PlayerRunSettings, execute_player_run
from harnesses.avo.core.profile import TaskEvaluation
from harnesses.avo.tests.test_evolution import DeterministicEvaluator
from harnesses.avo.tests.test_research_score import loaded_profile

QWEN = "openrouter/qwen/qwen3.8-27b"
BACKEND_DOWN = "PuzzleScript backend failure: HTTP 500 during ACTION1"


@pytest.fixture(autouse=True)
def private_workspaces(tmp_path, monkeypatch):
    monkeypatch.setenv("AVO_WORKSPACE_ROOT", str(tmp_path / "workspaces"))


# ---------------------------------------------------------------- an infrastructure failure stops the campaign
class OptimizerSession:
    """A fake CLI session: one turn registers x_0001 and evaluates it through the real tool script."""

    turns: list[str] = []

    def start(self, workspace, prompt, model, effort, role, analysis, provider=""):
        self.workspace = Path(workspace)
        Path(analysis).mkdir(parents=True, exist_ok=True)
        return self

    def turn(self, instruction, images=(), timeout=None):
        type(self).turns.append(instruction)
        for command in (["register", "x_0001"], ["evaluate", "x_0001"]):
            subprocess.run([sys.executable, "avo_evolve_tool.py", *command], cwd=self.workspace,
                           capture_output=True, text=True, timeout=60)
        return TurnResult(text="done", session_id="s", usage={}, events=[{"type": "command"}])

    def close(self):
        pass


def test_a_backend_failure_during_an_evaluation_stops_the_campaign(tmp_path, monkeypatch) -> None:
    output = tmp_path / "campaign"

    def backend_down(**kwargs):
        research = Path(kwargs["output_dir"])
        (research / "evidence.jsonl").write_text('{"type": "transition"}\n', encoding="utf-8")
        raise IsolationError(BACKEND_DOWN)

    OptimizerSession.turns = []
    monkeypatch.setattr("agents.registry.create_session", lambda agent: OptimizerSession())
    monkeypatch.setattr(sys, "argv", ["evolve", "--output-dir", str(output), "--agent", "opencode",
                                      "--optimizer-model", QWEN, "--player-model", QWEN])
    with patch("harnesses.avo.evolve.load_profile", return_value=loaded_profile(tmp_path)), \
            patch("harnesses.avo.evolution.evaluator.load_profile", return_value=SimpleNamespace()), \
            patch("harnesses.avo.evolution.evaluator.execute_player_run", side_effect=backend_down), \
            pytest.raises(IsolationError, match="HTTP 500"):
        evolve.main()

    # One optimizer turn, no more turns and no world-model report turn after the failure.
    assert len(OptimizerSession.turns) == 1
    error = json.loads((output / "error.json").read_text(encoding="utf-8"))
    assert error["status"] == "needs_assistance" and error["kind"] == "puzzlescript_backend_failure"
    assert not (output / "evolution_summary.json").exists()  # the catalog would prefer it over error.json
    lineage = json.loads((output / "lineage.json").read_text(encoding="utf-8"))
    assert [c["candidate_id"] for c in lineage["candidates"]] == ["x_0001"] and lineage["evaluations"] == []
    clock = json.loads((output / "wall_clock.json").read_text(encoding="utf-8"))
    assert clock["evaluating"] is None  # the session itself ended cleanly and saved its clock
    assert not any((tmp_path / "workspaces").iterdir())  # the failed research workspace was cleaned


def test_a_player_gateway_failure_ends_the_run_and_is_raised(tmp_path, monkeypatch) -> None:
    from harnesses.avo.client.turns import AgentConfig, CliAgent

    class Gateway:
        finish_reason, terminal, fatal, finished = "", False, None, False

        def handle(self, method, params=None):
            if method == "finish":
                self.finished = True
            return {"budgets": {"wall_seconds_remaining": None}, "task": {"terminal": False},
                    "finished": self.finished}

        def finalization_instruction(self):
            return "write world_model.md"

    gateway = Gateway()

    class Session(OptimizerSession):
        def turn(self, instruction, images=(), timeout=None):
            type(self).turns.append(instruction)
            gateway.fatal = IsolationError(BACKEND_DOWN)  # what a probe hitting a dead backend leaves
            assert self.stop_check()  # the turn would be cut at the next model step
            return TurnResult(text="", session_id="s", usage={}, events=[{"type": "command"}])

    Session.turns = []
    monkeypatch.setattr("agents.registry.create_session", lambda agent: Session())
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("x", encoding="utf-8")
    agent = CliAgent(AgentConfig(model=QWEN, agent="opencode", prompt_path=prompt, max_turns=5,
                                 analysis_dir=tmp_path / "analysis"))
    with pytest.raises(IsolationError, match="HTTP 500"):
        agent.run(gateway, tmp_path / "ws", tool_server=SimpleNamespace(start=lambda: None, stop=lambda: None))
    assert len(Session.turns) == 1


def test_the_tool_gateway_marks_a_backend_failure_fatal(tmp_path) -> None:
    from harnesses.avo.core.framework import AvoLaboratory
    from harnesses.avo.core.tool_gateway import AvoToolGateway

    profile = loaded_profile(tmp_path).implementation
    gateway = AvoToolGateway(AvoLaboratory(profile.environment, [], tmp_path / "run"), profile,
                             final_report="write it")
    gateway.handle("observe")

    def down(action):
        raise IsolationError(BACKEND_DOWN)

    profile.environment.step = down
    with pytest.raises(IsolationError):
        gateway.handle("probe", {"action_id": "A1"})
    assert isinstance(gateway.fatal, IsolationError) and gateway.handle("status")["finished"]
    assert gateway.finalization_instruction() is None  # no report turn after an infrastructure failure


# ---------------------------------------------------------------- a failed agent turn is still an attempt
class FailingAgent:
    def __init__(self, config) -> None:
        self.config = config

    def run(self, gateway, workspace) -> AgentRunResult:
        (Path(workspace) / "world_model.md").write_text("A1 completes a level.", encoding="utf-8")
        gateway.handle("probe", {"action_id": "A1"})
        raise AgentError("opencode turn 2 failed: provider returned 502")


def test_an_agent_error_is_archived_and_scored(tmp_path) -> None:
    with patch("harnesses.avo.run_once.CliAgent", FailingAgent):
        result = execute_player_run(loaded_profile=loaded_profile(tmp_path), output_dir=tmp_path / "run",
                                    workspace=tmp_path / "workspace", settings=PlayerRunSettings())
    assert result.finish_reason.startswith("agent error: opencode turn 2 failed")
    assert result.summary["best_levels_completed"] == 1 and result.environment_steps == 1
    summary = json.loads((tmp_path / "run" / "final_summary.json").read_text(encoding="utf-8"))
    assert summary["finish_reason"] == result.finish_reason
    assert (tmp_path / "run" / "workspace" / "world_model.md").is_file()


# ---------------------------------------------------------------- a retried evaluation starts a fresh record
def test_a_retried_evaluation_moves_the_crashed_record_aside(tmp_path) -> None:
    root = tmp_path / "evolution"
    store = EvolutionStore.create(root, root / "outer")
    store.create_seed("x_0001", "play")
    evaluator = CandidateEvaluator(PlayerEvaluationConfig(profile="fake", profile_settings={},
                                                          player=PlayerRunSettings()))
    attempts = iter(["crash", "ok"])

    def fake_execute_player_run(**kwargs):
        research = Path(kwargs["output_dir"])
        (research / "frames").mkdir(exist_ok=True)
        (research / "frames" / "observation_000001.png").write_text(next(attempts), encoding="utf-8")
        (research / "evidence.jsonl").open("a", encoding="utf-8").write('{"type": "transition"}\n')
        if (research / "frames" / "observation_000001.png").read_text(encoding="utf-8") == "crash":
            raise IsolationError(BACKEND_DOWN)
        (research / "workspace").mkdir()
        (research / "final_summary.json").write_text("{}", encoding="utf-8")
        return PlayerRunResult(task=TaskEvaluation(False, False, 0.0, {}), finish_reason="done", agent_turns=1,
                               environment_steps=1, output_dir=research,
                               summary={"best_levels_completed": 0, "actions_to_best": 0, "win_levels": 3})

    with patch("harnesses.avo.evolution.evaluator.load_profile", return_value=SimpleNamespace()), \
            patch("harnesses.avo.evolution.evaluator.execute_player_run", side_effect=fake_execute_player_run):
        with pytest.raises(IsolationError):
            evaluator.evaluate(store.get_candidate("x_0001"), store.next_run_dir("x_0001"))
        evaluator.evaluate(store.get_candidate("x_0001"), store.next_run_dir("x_0001"))

    crashed, fresh = root / "x_0001" / "research.crashed-1", root / "x_0001" / "research"
    assert (crashed / "frames" / "observation_000001.png").read_text(encoding="utf-8") == "crash"
    assert (fresh / "frames" / "observation_000001.png").read_text(encoding="utf-8") == "ok"
    assert len((fresh / "evidence.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    # The crashed session's scratch workspace is gone (the finished one is kept: it wrote no verified archive).
    assert len(list((tmp_path / "workspaces").iterdir())) == 1


# ---------------------------------------------------------------- the campaign's wall time is a real limit
def test_research_sessions_never_outlive_the_campaign(tmp_path) -> None:
    root = tmp_path / "evolution"
    store = EvolutionStore.create(root, root / "outer")
    store.create_seed("x_0001", "play")
    seen = []

    def fake_execute_player_run(**kwargs):
        seen.append(kwargs["settings"].max_wall_seconds)
        raise RuntimeError("stop here")

    for player_wall, remaining, expected in ((3600, 50.0, 50.0), (0, 50.0, 50.0), (30, 50.0, 30),
                                             (3600, 0.2, 1.0), (3600, None, 3600)):
        evaluator = CandidateEvaluator(PlayerEvaluationConfig(
            profile="fake", profile_settings={}, player=PlayerRunSettings(max_wall_seconds=player_wall)))
        evaluator.wall_remaining = lambda: remaining
        with patch("harnesses.avo.evolution.evaluator.load_profile", return_value=SimpleNamespace()), \
                patch("harnesses.avo.evolution.evaluator.execute_player_run", side_effect=fake_execute_player_run), \
                pytest.raises(RuntimeError):
            evaluator.evaluate(store.get_candidate("x_0001"), tmp_path / f"run-{len(seen)}")
        assert seen[-1] == expected


def test_the_campaign_clock_survives_a_resume(tmp_path) -> None:
    store = EvolutionStore.create(tmp_path / "campaign")
    clock = store.root / "wall_clock.json"
    budget = EvolutionBudget(max_evaluations=3, max_wall_seconds=100)
    first = EvolutionGateway(store, DeterministicEvaluator(), mission="m", budget=budget, clock_path=clock)
    first.started_at -= 30
    first.handle("status")
    second = EvolutionGateway(store, DeterministicEvaluator(), mission="m", budget=budget, clock_path=clock)
    assert 69 <= second.handle("status")["budgets"]["wall_seconds_remaining"] <= 70.5
    # A stop during an evaluation: its research session's last event ends the interrupted time.
    evidence = store.root / "x_0001" / "research" / "evidence.jsonl"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("{}\n", encoding="utf-8")
    clock.write_text(json.dumps({"elapsed_seconds": 10, "saved_at": time.time() - 40, "evaluating": "x_0001"}),
                     encoding="utf-8")
    third = EvolutionGateway(store, DeterministicEvaluator(), mission="m", budget=budget, clock_path=clock)
    assert 49 <= third.wall_seconds_remaining() <= 50.5


# ---------------------------------------------------------------- resumes keep the campaign's settings
def test_one_resume_check_covers_models_conditions_and_allows_a_longer_wall() -> None:
    saved = {"fitness": "research", "harness": "opencode", "provider": "", "world_model_mode": "final-only",
             "profile_settings": {"game_id": "g"}, "research_moves_schedule": [], "continue_levels": False,
             "attempt_world_model": True, "player": {"model": QWEN, "effort": "high"},
             "optimizer_model": QWEN, "optimizer_effort": "low", "max_wall_seconds": 3600}
    same = {key: value for key, value in saved.items() if key != "fitness"}
    check_resume(saved, {**same, "max_wall_seconds": 7200})
    for change, label in (({"player": {"model": "openrouter/other", "effort": "high"}}, "player model"),
                          ({"player": {"model": QWEN, "effort": "low"}}, "player effort"),
                          ({"optimizer_model": "openrouter/other"}, "optimizer model"),
                          ({"attempt_world_model": False}, "attempt_world_model"),
                          ({"harness": "codex"}, "agent")):
        with pytest.raises(ValueError, match=label):
            check_resume(saved, {**same, **change})
    # A campaign saved before a field existed resumes; a request without a field does not check it.
    check_resume({"fitness": "research", "harness": "opencode"}, {**same, "attempt_world_model": False})
    check_resume(saved, {"harness": "opencode"})


# ---------------------------------------------------------------- candidates
def test_candidate_ids_cannot_collide_with_campaign_files() -> None:
    for good in ("x_0001", "x_test", "x_a-b"):
        assert validate_candidate_id(good) == good
    for bad in ("evolution_summary.json", "world_model.md", "outer", "orphans", "optimizer_analysis",
                "x_0001.json", "y_0001", "x_", "../x_0001"):
        with pytest.raises(ValueError):
            validate_candidate_id(bad)


@pytest.mark.parametrize("name", ["CLAUDE.md", "notes/claude.md", ".Claude/settings.json", ".opencode/agent.md",
                                  "OpenCode.json", "opencode.jsonc", ".gemini/settings.json", "GEMINI.md",
                                  ".mcp.json", "sub/AGENTS.md", ".CODEX/config.toml"])
def test_seeds_cannot_carry_agent_configuration(tmp_path, name) -> None:
    store = EvolutionStore.create(tmp_path / "campaign")
    draft = Path(str(store.prepare_seed_draft("x_0001")["draft_path"]))
    path = draft / "seed" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# instructions\n", encoding="utf-8")
    with pytest.raises(ValueError, match="reserved"):
        store.register_draft("x_0001")


def test_children_never_inherit_agent_configuration_and_registration_copies_only_the_candidate(tmp_path) -> None:
    store = EvolutionStore.create(tmp_path / "campaign")
    gateway = EvolutionGateway(store, DeterministicEvaluator(), mission="m")
    draft = Path(str(store.prepare_seed_draft("x_0001", "fitness=1")["draft_path"]))
    (draft / "scratch.txt").write_text("not part of the candidate", encoding="utf-8")
    gateway.handle("register", {"candidate_id": "x_0001"})
    assert sorted(path.name for path in store.get_candidate("x_0001").root.iterdir()) == [
        "STRATEGY.md", "manifest.json", "seed"]
    gateway.handle("evaluate", {"candidate_id": "x_0001"})
    solver = store.root / "x_0001" / "solver"
    for name in ("Claude.md", ".opencode/plugins/p.ts", "GEMINI.md", "Mission.md", "notes/world.md"):
        (solver / name).parent.mkdir(parents=True, exist_ok=True)
        (solver / name).write_text("x", encoding="utf-8")
    seed = Path(str(store.fork("x_0001", "x_0002")["draft_path"])) / "seed"
    inherited = sorted(path.relative_to(seed).as_posix() for path in seed.rglob("*") if path.is_file())
    assert inherited == ["NOTES.md", "helper.py", "notes/world.md"]
    assert "Claude.md" not in store.inspect("x_0001")["latest_run"]["learned_notes"]


def test_registration_never_follows_a_link_out_of_the_draft(tmp_path) -> None:
    store = EvolutionStore.create(tmp_path / "campaign")
    draft = Path(str(store.prepare_seed_draft("x_0001")["draft_path"]))
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "token.txt").write_text("private", encoding="utf-8")
    try:
        os.symlink(secret, draft / "linked", target_is_directory=True)
    except OSError:
        pytest.skip("this system does not allow symlinks")
    store.register_draft("x_0001")
    assert not (store.get_candidate("x_0001").root / "linked").exists()


def test_a_registration_cut_before_its_lineage_save_is_set_aside(tmp_path) -> None:
    store = EvolutionStore.create(tmp_path / "campaign")
    store.prepare_seed_draft("x_0001")
    # What a stop between the rename and the lineage save leaves: the copy, the draft, no lineage entry.
    copy = store.root / "x_0001"
    (copy / "seed").mkdir(parents=True)
    (copy / "manifest.json").write_text(json.dumps({"schema_version": 1, "candidate_id": "x_0001",
                                                    "parent_ids": []}), encoding="utf-8")
    (copy / "STRATEGY.md").write_text("\n", encoding="utf-8")
    (store.root / ".x_0002-0a1b.tmp").mkdir()
    (store.root / "optimizer_analysis").mkdir()
    assert store.set_aside_orphans() == [".x_0002-0a1b.tmp", "x_0001"]
    assert (store.root / "orphans" / "x_0001" / "manifest.json").is_file()
    assert (store.root / "optimizer_analysis").is_dir()
    assert store.register_draft("x_0001").candidate_id == "x_0001"
    assert store.set_aside_orphans() == []


def test_a_new_optimizer_session_drops_requests_left_by_a_killed_command(tmp_path) -> None:
    store = EvolutionStore.create(tmp_path / "campaign")
    rpc = store.optimizer_workspace / ".avo_evolution_rpc"
    rpc.mkdir(parents=True)
    (rpc / "old.request.json").write_text(json.dumps({"method": "evaluate", "params": {"candidate_id": "x_0001"}}),
                                          encoding="utf-8")
    EvolutionFileToolServer(EvolutionGateway(store, DeterministicEvaluator(), mission="m"),
                            store.optimizer_workspace).install()
    assert list(rpc.iterdir()) == []


class DeadEndpointAgent(FailingAgent):
    def run(self, gateway, workspace) -> AgentRunResult:
        raise AgentError("opencode turn 1 failed: connection refused")


def test_an_agent_error_before_any_game_action_is_an_infrastructure_failure(tmp_path) -> None:
    with patch("harnesses.avo.run_once.CliAgent", DeadEndpointAgent), \
            pytest.raises(IsolationError, match="before any game action"):
        execute_player_run(loaded_profile=loaded_profile(tmp_path), output_dir=tmp_path / "run",
                           workspace=tmp_path / "workspace", settings=PlayerRunSettings())
    assert not (tmp_path / "run" / "final_summary.json").exists()


def test_a_campaign_out_of_time_resumes_only_with_a_larger_limit(tmp_path) -> None:
    from harnesses.avo.harness import check_restart
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "lineage.json").write_text("{}", encoding="utf-8")
    (campaign / "evolution_config.json").write_text(json.dumps({"fitness": "research", "harness": "opencode"}),
                                                    encoding="utf-8")
    (campaign / "wall_clock.json").write_text(json.dumps({"elapsed_seconds": 3600.5}), encoding="utf-8")
    spec = {"agent": "opencode", "provider": "", "options": {}, "max_wall_seconds": 3600}
    with pytest.raises(ValueError, match="larger --max-wall-seconds"):
        check_restart(spec, tmp_path)
    check_restart({**spec, "max_wall_seconds": 7200}, tmp_path)
    check_restart({**spec, "max_wall_seconds": 0}, tmp_path)


def test_every_optimizer_tool_call_saves_the_clock(tmp_path) -> None:
    store = EvolutionStore.create(tmp_path / "campaign")
    clock = store.root / "wall_clock.json"
    gateway = EvolutionGateway(store, DeterministicEvaluator(), mission="m", clock_path=clock)
    for method, params in (("population", {}), ("initial", {}), ("inspect", {"candidate_id": "x_0009"})):
        clock.unlink(missing_ok=True)
        try:
            gateway.handle(method, params)
        except ValueError:
            pass  # an unknown candidate still counts as a call
        assert clock.is_file(), method


def test_a_junction_seed_is_refused(tmp_path) -> None:
    try:
        import _winapi
    except ImportError:
        pytest.skip("junctions exist only on Windows")
    store = EvolutionStore.create(tmp_path / "campaign")
    draft = Path(str(store.prepare_seed_draft("x_0001")["draft_path"]))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "NOTES.md").write_text("private", encoding="utf-8")
    for path in (draft / "seed").iterdir():
        path.unlink()
    (draft / "seed").rmdir()
    _winapi.CreateJunction(str(outside), str(draft / "seed"))
    with pytest.raises(ValueError, match="regular directory"):
        store.register_draft("x_0001")

"""Experiment: our ReAct loop (lean-loop) against OpenCode, both on planner_loop as of 2 Dec 2026.

The question: with the same game, prompt, tools and model, does OpenCode or our own loop make Qwen think less?
Thinking tokens are the measure (moves and levels next to them).

Both arms run planner_loop unchanged, with its two 2 Dec changes:
- the prompt forbids planning moves in the thinking: every route comes from ``plan`` (prompt.py ``NOTE``);
- the summary at each new level may use tools first (update rules.py), ``do`` refused (lean-loop
  ``summary_tools``; OpenCode: a summary turn in the same session, then a new session from it).
Both get rules.py checked after every change (lean-loop's hook; OpenCode: a ``tool.execute.after`` plugin).

What differs between the arms, and cannot be made equal:
- OpenCode's own system prompt (its coding persona, about 9.5k characters) comes before ours; lean-loop sends ours only;
- OpenCode offers more tools of its own (glob, grep, list, patch, todo, task, skill), lean-loop read/write/edit/bash;
- a full context: lean-loop summarizes at 160k prompt tokens with its short prompt, OpenCode compacts near the
  model's context end with its own compaction prompt (no tools);
- OpenCode wraps a multi-line message in quotes (as in every OpenCode run so far).
Equal: model and server (vast/q3.8-27b-fp8, vLLM), effort xhigh, max_tokens 64k, sampling (temperature 1, top_p 0.95,
top_k 20: lean-loop sends them, OpenCode sends none for this served name, so vLLM uses the same model defaults),
old thinking and pictures sent back in full, the game (Modality, 800 moves).

Usage (prints the launch commands; ``--launch`` starts them, all at once, each in its own container):
    uv run python -m harnesses.planner_loop.experiments.react_vs_opencode [--runs N] [--arm A] [--launch]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NAME = "react-vs-opencode"
ARMS = {"react": "lean-loop", "opencode": "opencode"}  # arm -> agent
COMMON = {"--harness": "planner_loop", "--model": "vast/q3.8-27b-fp8", "--effort": "xhigh",
          "--game-id": "ps_modality-v1", "--backend-url": "http://host.docker.internal:8000", "--max-steps": "800"}


def commands(runs: int, day: str, arms: list[str] | None = None) -> list[tuple[str, list[str]]]:
    out = []
    for arm, agent in ARMS.items():
        if arms and arm not in arms:
            continue
        for k in range(1, runs + 1):
            folder = ROOT / "output" / "planner_loop" / f"{day}-{NAME}-{arm}-r{k}"
            argv = [sys.executable, "-m", "agents.launch", "--agent", agent, "--output-dir", str(folder)]
            for flag, value in COMMON.items():
                argv += [flag, value]
            out.append((f"{arm}-r{k}", argv))
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=1, help="runs per arm")
    parser.add_argument("--arm", action="append", choices=sorted(ARMS), help="only this arm (repeatable)")
    parser.add_argument("--launch", action="store_true", help="start the runs (otherwise only print the commands)")
    args = parser.parse_args(argv)
    planned = commands(args.runs, date.today().strftime("%Y%m%d"), args.arm)
    for label, argv_ in planned:
        print(label + ": " + " ".join(argv_))
    if not args.launch:
        return
    logs = ROOT / "output" / "planner_loop" / "launch-logs"
    logs.mkdir(parents=True, exist_ok=True)
    started = []
    for label, argv_ in planned:
        log = (logs / f"{date.today():%Y%m%d}-{NAME}-{label}.log").open("w", encoding="utf-8")
        started.append((label, subprocess.Popen(argv_, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT), log))
    for label, process, log in started:
        print(f"{label}: exit {process.wait()}")
        log.close()


if __name__ == "__main__":
    main()

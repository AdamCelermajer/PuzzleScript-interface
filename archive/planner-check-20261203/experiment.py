"""Experiments on OpenCode: rules.py checked automatically after every change (post hook) against a check tool;
and the 26 Nov setup with a summary at each new level.

The question: does the automatic check change how much Qwen thinks, and how it uses rules.py and planner_tool?
Thinking tokens are the measure (moves, levels, check and planner_tool calls next to them).

Both arms: harness planner_check (prompt.py: the 26 Nov planner prompt, tools renamed do_tool / planner_tool, the
stricter last paragraph), OpenCode, Qwen 3.8-27B FP8 on our vLLM (Modal H100), effort xhigh, Modality, 800 moves,
picture at scale 28, no summary at a new level (a full context is OpenCode's own compaction).
The one difference:
- hook: no check tool; after every tool call that changed rules.py the check runs and its result is added under
  that call (an OpenCode plugin, tool.execute.after);
- tool: check_tool, called by Qwen when it wants; no automatic check.
The two system prompts differ only in the tools line and the check line (prompt.py ``TOOLS_LINE``, ``CHECK_LINE``).

Third arm, nov26-summary: the 26 Nov prompt and tools word for word (do, plan, check), plus the summary at each new
level of 2 Dec (planner_loop ``LEVEL_SUMMARY``: Qwen updates its files with do refused, writes facts and guesses,
and a new OpenCode session starts from the summary). Compare with the 26 Nov run (OpenCode compaction only).

Usage (prints the launch commands; ``--launch`` starts them, all at once, each in its own container):
    uv run python -m harnesses.planner_check.experiment [--runs N] [--arm hook|tool|nov26-summary] [--launch]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "planner-check"
ARMS = ("hook", "tool", "nov26-summary")
COMMON = {"--harness": "planner_check", "--agent": "opencode", "--model": "vast/q3.8-27b-fp8", "--effort": "xhigh",
          "--game-id": "ps_modality-v1", "--backend-url": "http://host.docker.internal:8000", "--max-steps": "800"}


def commands(runs: int, day: str, arms: list[str] | None = None) -> list[tuple[str, list[str]]]:
    out = []
    for arm in ARMS:
        if arms and arm not in arms:
            continue
        for k in range(1, runs + 1):
            folder = ROOT / "output" / "planner_check" / f"{day}-{NAME}-{arm}-r{k}"
            argv = [sys.executable, "-m", "agents.launch", "--output-dir", str(folder), "--setup", arm]
            for flag, value in COMMON.items():
                argv += [flag, value]
            out.append((f"{arm}-r{k}", argv))
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=2, help="runs per arm")
    parser.add_argument("--arm", action="append", choices=ARMS, help="only this arm (repeatable)")
    parser.add_argument("--launch", action="store_true", help="start the runs (otherwise only print the commands)")
    args = parser.parse_args(argv)
    planned = commands(args.runs, date.today().strftime("%Y%m%d"), args.arm)
    for label, argv_ in planned:
        print(label + ": " + " ".join(argv_))
    if not args.launch:
        return
    logs = ROOT / "output" / "planner_check" / "launch-logs"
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

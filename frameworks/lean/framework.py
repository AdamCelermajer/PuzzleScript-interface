"""Lean: Qwen plays with a compact state in every prompt, tools the harness runs itself, and a thinking cap.

Every call is rebuilt from the run's state: the model's rule file (``step``/``won`` in Python) and
notes, the board, a change report, the rule check over every recorded move, the planner's result
with the model's rules, untried actions and the previous reply without its thinking. A reply
can play many moves (or the planner's plan) in one call; a sequence stops at the first move the
rules predicted wrong. The thinking cap (unlimited / 4k / 1k / off) is enforced by the model server
or by budget forcing (harnesses/lean.py). Each tool can be switched off on its own. Runs only with the
``lean`` harness. Details: docs/board/2026-11-24-lean-harness.md.
"""
from __future__ import annotations

from pathlib import Path

from frameworks.base import Framework, Option
from frameworks.baseline.framework import level_argv

SWITCHES = ("changes", "checker", "planner", "player", "untried", "movelog")


def entry(spec: dict, resume: bool, results: Path, parent: Path) -> list[str]:
    if spec["harness"] != "lean":
        raise ValueError("The lean framework runs only with --harness lean")
    options = spec["options"]
    argv = ["frameworks.lean.run", "--harness", spec["harness"], "--model", spec["model"], "--effort", spec["effort"],
            "--game-id", spec["game_id"], "--backend-url", spec["backend_url"], "--provider", spec["provider"],
            "--max-steps", str(options["max_steps"]), "--max-wall-seconds", str(spec["max_wall_seconds"]),
            "--thinking-cap", options["thinking_cap"], "--cap-method", options["cap_method"],
            "--plan-states", str(options["plan_states"]), "--plan-seconds", str(options["plan_seconds"]),
            "--recent", str(options["recent"]), "--keep-thinking", str(options["keep_thinking"]),
            "--thinking-fail-limit", str(options["thinking_fail_limit"]), "--rules", options["rules"],
            "--output-dir", str(results)]
    if options["max_replies"]:
        argv += ["--max-replies", str(options["max_replies"])]
    if options["temperature"]:
        argv += ["--temperature", options["temperature"]]
    argv += [f"--no-{name}" for name in SWITCHES if options[f"no_{name}"]]
    if options["autoplay"]:
        argv.append("--autoplay")
    if options["no_picture"]:
        argv.append("--no-picture")
    return argv + level_argv(options)


def check(options: dict) -> None:
    if options["temperature"]:
        try:
            float(options["temperature"])
        except ValueError:
            raise ValueError(f"--temperature must be a number, not {options['temperature']!r}") from None
    if options["one_level"] and options["stop_after_levels"]:
        raise ValueError("--one-level already ends the game after one level; leave --stop-after-levels at 0")
    if options["autoplay"] and options["no_planner"]:
        raise ValueError("--autoplay plays the planner's plan; it needs the planner")


def check_restart(spec: dict, parent: Path) -> None:
    raise ValueError("Lean runs cannot be continued; start a new run")


def variant(options: dict) -> str:
    label = f"Lean · cap {options.get('thinking_cap', 'unlimited')}"
    off = [name for name in SWITCHES if options.get(f"no_{name}")]
    if off:
        label += " · without " + ", ".join(off)
    if options.get("no_picture"):
        label += " · no picture"
    if options.get("rules") == "required":
        label += " · rules required"
    if options.get("autoplay"):
        label += " · autoplay"
    if options.get("keep_thinking"):
        label += f" · keeps thinking of {options['keep_thinking']}"
    start = options.get("start_level", 1)
    if options.get("one_level"):
        label += f" · level {start}"
    elif options.get("stop_after_levels"):
        label += f" · first {options['stop_after_levels']} levels" + (f" from {start}" if start > 1 else "")
    elif start > 1:
        label += f" · from level {start}"
    return label


LEAN = Framework(
    id="lean",
    label="Lean",
    description="Qwen with a compact state in every prompt (rule file, notes, board, reports), tools the harness "
                "runs itself (change report, rule checker, planner, untried actions, move-log query), multi-move "
                "plans, and a thinking cap enforced by the server or by budget forcing. Harness: lean.",
    options=(
        Option("max_steps", "int", 200, "game actions", minimum=1, maximum=10_000),
        Option("max_replies", "int", 0, "model replies at most (0 = as many as max_steps)", minimum=0, maximum=10_000),
        Option("thinking_cap", "str", "unlimited", "thinking tokens per reply: unlimited (no cap), 4k, 1k, or off "
               "(thinking disabled)", choices=("unlimited", "4k", "1k", "off")),
        Option("cap_method", "str", "auto", "how a 4k/1k cap is enforced: server (vLLM thinking_token_budget, "
               "OpenRouter reasoning.max_tokens), forcing (budget forcing), auto (server on vLLM, forcing on "
               "OpenRouter)", choices=("auto", "server", "forcing")),
        Option("thinking_fail_limit", "int", 15_000, "a reply that thinks more than this many tokens ends the run "
               "as a FAIL (thinking_over_15k); 0 = off", minimum=0, maximum=200_000),
        Option("no_picture", "bool", False, "do not send the board picture (frame.png) with each call"),
        Option("rules", "str", "optional", "optional: the model keeps prose notes and may write rules.py, and the "
               "checker and planner work once it has one with won(); required: the prompt asks for a rule file "
               "(Stage 1, 24 Nov)", choices=("optional", "required")),
        Option("no_changes", "bool", False, "switch off the change report (only the actions are listed)"),
        Option("no_checker", "bool", False, "switch off the rule checker"),
        Option("no_planner", "bool", False, "switch off the planner"),
        Option("no_player", "bool", False, "move sequences do not stop at the first move the rules predicted wrong"),
        Option("no_untried", "bool", False, "switch off the untried-action report"),
        Option("no_movelog", "bool", False, "switch off <query> (the move-log query)"),
        Option("autoplay", "bool", False, "play a plan the planner found without asking the model first"),
        Option("plan_states", "int", 100_000, "planner: boards searched at most", minimum=100, maximum=5_000_000),
        Option("plan_seconds", "int", 10, "planner: seconds at most per search", minimum=1, maximum=600),
        Option("recent", "int", 1, "earlier replies shown again in the prompt (text only, no thinking)",
               minimum=0, maximum=10),
        Option("keep_thinking", "int", 0, "earlier replies whose thinking is shown again (0 = old thinking is "
               "dropped, the default)", minimum=0, maximum=5),
        Option("temperature", "str", "", "sampling temperature (empty: Qwen's recommended 1.0 with thinking)"),
        Option("stop_after_levels", "int", 0, "end the game once this many levels are completed, counted from the "
               "start level, without showing the next one (0 = play on)", minimum=0, maximum=100),
        Option("start_level", "int", 1, "open the game at this level (1-based)", minimum=1, maximum=100),
        Option("one_level", "bool", False, "play only the start level"),
    ),
    entry=entry,
    restart="continue",
    check_restart=check_restart,
    variant=variant,
    check=check,
)

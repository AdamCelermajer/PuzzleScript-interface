"""Every harness the launcher, container entry and workbench know about."""
from __future__ import annotations

from harnesses.avo.harness import AVO
from harnesses.base import Harness
from harnesses.agentic.harness import AGENTIC
from harnesses.harness2.harness import HARNESS2
from harnesses.planner.harness import PLANNER

HARNESSES: dict[str, Harness] = {harness.id: harness for harness in (AGENTIC, AVO, HARNESS2, PLANNER)}
HARNESS_IDS = tuple(HARNESSES)
SPEC_SCHEMA = "run-spec-v3"
# Harness ids before run-spec-v3.
OLD_HARNESS_IDS = {"baseline": "agentic", "oc_planner": "planner"}


def get_harness(harness_id: str) -> Harness:
    try:
        return HARNESSES[harness_id]
    except KeyError:
        raise ValueError(f"Unknown harness {harness_id!r}; choose one of {', '.join(HARNESS_IDS)}") from None


def list_harnesses() -> list[dict]:
    return [harness.describe() for harness in HARNESSES.values()]


def current_names(record: dict) -> dict:
    """A run spec or batch row with today's names: ``harness`` = harness id, ``agent`` = agent id.

    run-spec-v3 and newer batch rows already say so. Older ones (run-spec-v1/v2, rows without an
    ``agent`` key) called the harness ``framework`` and the agent ``harness``, and used the harness
    ids ``baseline`` and ``oc_planner``.
    """
    if record.get("schema") == SPEC_SCHEMA or "agent" in record:
        harness, agent = record.get("harness"), record.get("agent")
    else:
        harness, agent = record.get("framework"), record.get("harness")
    renamed = {key: value for key, value in record.items() if key != "framework"}
    renamed.update(harness=OLD_HARNESS_IDS.get(harness, harness), agent=agent)
    return renamed


def current_command(argv: list[str]) -> list[str]:
    """A launch command saved before the rename, rewritten with today's flags; newer ones unchanged.

    Old: ``-m harnesses.launch --framework <harness id> --harness <agent id>``.
    New: ``-m agents.launch --harness <harness id> --agent <agent id>``. Older direct commands
    (``-m frameworks.baseline.run``) get today's module path.
    """
    if "--framework" not in argv and not any(str(word).startswith("frameworks.") for word in argv):
        return list(argv)
    out, i = [], 0
    while i < len(argv):
        word = argv[i]
        if word == "harnesses.launch":
            out.append("agents.launch")
        elif str(word).startswith("frameworks."):
            module = "harnesses." + word[len("frameworks."):]
            out.append(module.replace("harnesses.baseline.", "harnesses.agentic.").replace("harnesses.oc_planner.", "harnesses.planner."))
        elif word == "--framework" and i + 1 < len(argv):
            out += ["--harness", OLD_HARNESS_IDS.get(argv[i + 1], argv[i + 1])]
            i += 1
        elif word == "--harness":
            out.append("--agent")
        else:
            out.append(word)
        i += 1
    return out

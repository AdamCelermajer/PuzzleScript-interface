"""Skills: named instruction texts. Only their index goes in the prompt; ``load_skill`` returns one in full.

A skill file is ``<folder>/<name>/SKILL.md`` or ``<folder>/<name>.md``, optionally starting with
    ---
    name: ...
    description: ...
    ---
"""
from dataclasses import dataclass
from pathlib import Path

from my_agent.tools.base import Tool, schema


@dataclass
class Skill:
    name: str
    description: str
    text: str


def parse_skill(raw: str, default_name: str) -> Skill:
    meta, text = {}, raw
    if raw.startswith("---"):
        head, _, text = raw[3:].partition("\n---")
        for line in head.splitlines():
            key, _, value = line.partition(":")
            if value:
                meta[key.strip()] = value.strip()
        text = text.lstrip("-\n")
    return Skill(meta.get("name", default_name), meta.get("description", ""), text.strip())


def load_skills(folder: str | Path) -> list[Skill]:
    folder = Path(folder)
    files = sorted(folder.glob("*/SKILL.md")) + sorted(folder.glob("*.md"))
    return [parse_skill(path.read_text(encoding="utf-8"), path.parent.name if path.name == "SKILL.md" else path.stem)
            for path in files]


def skills_index(skills: list[Skill]) -> str:
    if not skills:
        return ""
    lines = [f"- {skill.name}: {skill.description}" for skill in skills]
    return "# Skills\nLoad one with the load_skill tool when it would help:\n" + "\n".join(lines)


def load_skill_tool(skills: list[Skill]) -> Tool:
    by_name = {skill.name: skill for skill in skills}

    def run(arguments: dict) -> str:
        skill = by_name.get(str(arguments["name"]))
        return skill.text if skill else f"Error: no skill named {arguments['name']!r}"

    return Tool("load_skill", "Return the full text of one skill from the skills list.",
                schema({"name": {"type": "string", "enum": sorted(by_name)}}, ["name"]), run)

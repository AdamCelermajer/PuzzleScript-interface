"""Render the OpenCode c1..c8 surface into a baseline workspace seed.

The coach writes these files and the player runs them: ``scripts/*.py`` can be run by the player,
and ``plugin/*.ts`` is loaded by the player's OpenCode as a plugin, inside its process and with its
rights, without the player choosing to run it. Either can therefore reach whatever the player's
container reaches, the game backend URL included, not only through the ``do`` tool. Removing the
plugin surface is a research decision that has not been taken; until then this risk is accepted.
Links are never followed: a symlink in the staged tree is skipped.
"""
from pathlib import Path
import shutil

from harness2.substrate.opencode import OPENCODE_SURFACE


def _links(directory: str, names: list[str]) -> list[str]:
    return [name for name in names if (Path(directory) / name).is_symlink()]


def _regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def render_workspace(staged: Path, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    body = "\n\n".join((staged / name).read_text(encoding="utf-8").strip()
                         for name in OPENCODE_SURFACE.always_on if _regular(staged / name)).strip()
    if body:
        (destination / "AGENTS.md").write_text(body + "\n", encoding="utf-8")
    for source in sorted((staged / "skills").glob("*/SKILL.md")):
        if _regular(source) and not source.parent.is_symlink():
            shutil.copytree(source.parent, destination / ".opencode/skills" / source.parent.name, ignore=_links)
    for source in sorted((staged / "sub_agents").glob("*/AGENT.md")):
        if not _regular(source) or source.parent.is_symlink():
            continue
        target = destination / ".opencode/agents" / f"{source.parent.name}.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for pattern, folder in (("scripts/*.py", "scripts"), ("plugin/*.ts", ".opencode/plugins")):
        for source in sorted(staged.glob(pattern)):
            if not _regular(source) or source.parent.is_symlink():
                continue
            target = destination / folder / source.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    return destination

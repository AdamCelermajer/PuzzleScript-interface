"""In-container dispatcher: ``python -m agents.entry --spec /results/run_spec.json [--resume]``.

Prepares the agent credentials staged by ``agents.launch``, then runs the
harness named in the run spec (``harnesses/<id>/harness.py`` builds its command).
"""
from __future__ import annotations

import argparse
import json
import os
import runpy
import shutil
import sys
from pathlib import Path

from harnesses.registry import current_names, get_harness

RESULTS = Path("/results")
PARENT = Path("/parent")


def prepare_credentials(agent: str, credentials: Path = Path("/credentials"), home: Path | None = None) -> None:
    home = home or Path(os.environ.get("HOME", str(Path.home())))
    os.environ.setdefault("HARNESS_PRIVATE_ROOT", str(home / ".harness"))
    if agent == "codex":
        codex_home = home / ".codex"
        codex_home.mkdir(parents=True, exist_ok=True)
        source = credentials / "auth.json"
        if not source.is_file():
            raise SystemExit("codex agent: /credentials/auth.json was not staged")
        # Codex refreshes tokens in place, so it needs a writable copy.
        shutil.copyfile(source, codex_home / "auth.json")
        (codex_home / "auth.json").chmod(0o600)
        os.environ["CODEX_HOME"] = str(codex_home)
    if agent == "antigravity":
        from agents.antigravity import install_web_deny_hook
        install_web_deny_hook(home / ".gemini")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--spec", default=str(RESULTS / "run_spec.json"))
    parser.add_argument("--resume", action="store_true")
    options = parser.parse_args(argv)
    spec = json.loads(Path(options.spec).read_text(encoding="utf-8"))
    names = current_names(spec)  # run specs before v3 named the harness "framework" and the agent "harness"
    prepare_credentials(names["agent"])
    harness = get_harness(names["harness"])
    module_argv = harness.entry(names, options.resume, RESULTS, PARENT)
    if harness.artifact:
        # The catalog reads DIR/<artifact>; it gets the spec too.
        artifact = RESULTS / harness.artifact
        artifact.mkdir(parents=True, exist_ok=True)
        (artifact / "run_spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    sys.argv = [module_argv[0], *module_argv[1:]]
    runpy.run_module(module_argv[0], run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()

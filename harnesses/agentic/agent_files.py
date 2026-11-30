"""Every file in the player's folder, version by version, whoever wrote it (a write tool, an edit, a
shell command): after every move the folder is compared with the last look, and each added, changed
or deleted file is recorded in the run folder's ``agent_files/``.

``agent_files/index.jsonl`` holds one line per change: ``{at, label, t, path, status, size, file}``,
where ``at`` orders the looks (moves for the agentic driver, turns for the turn-based one), ``status``
is ``added``, ``changed`` or ``deleted``, and ``file`` is the saved copy (``<at>/<path>``, or ``<at>-<n>/<path>``
when the same ``at`` is looked at again; none for a deletion, or for a file over 2 MB, marked ``"too_large": true``).
The run page's Agent files tab reads it (workbench/record_routes.py). Environments and caches (``.venv``,
``node_modules``, ``site-packages``, ``__pycache__``, ``.git``) are not looked at; a file that cannot be read or
copied is skipped and looked at again next time.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

FOLDER = "agent_files"
# Written by the controller, not the player: the current picture.
OURS = {"frame.png"}
SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".venv", "venv", "site-packages"}
MAX_BYTES = 2_000_000  # a larger file is listed with its size but not copied (and compared by size and time)


class FileHistory:
    def __init__(self, folder: Path, output: Path):
        self.folder, self.root = Path(folder), Path(output) / FOLDER
        self.seen: dict[str, str] = {}  # path -> content hash at the last look

    def _files(self) -> dict[str, Path]:
        found = {}
        for directory, folders, names in os.walk(self.folder):  # skipped folders are never entered
            folders[:] = sorted(name for name in folders if name not in SKIP_DIRS)
            for name in sorted(names):
                path = Path(directory) / name
                relative = path.relative_to(self.folder).as_posix()
                if relative not in OURS and not path.is_symlink() and path.is_file():
                    found[relative] = path
        return found

    def _copy_path(self, at: int, name: str) -> str:
        """``<at>/<name>``, or ``<at>-<n>/<name>`` if an earlier look at the same ``at`` already saved it."""
        copy, n = f"{at:05d}/{name}", 1
        while (self.root / copy).exists():
            copy, n = f"{at:05d}-{n}/{name}", n + 1
        return copy

    def capture(self, at: int, label: str) -> None:
        """Record what changed in the folder since the last look; ``label`` says when (e.g. "after 12 moves")."""
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        lines = []
        files = self._files()
        for name, path in files.items():
            try:
                info = path.stat()
                if info.st_size > MAX_BYTES:
                    data, digest = None, f"size={info.st_size} mtime={info.st_mtime_ns}"
                else:
                    data = path.read_bytes()
                    digest = hashlib.sha256(data).hexdigest()
            except OSError:
                continue
            if self.seen.get(name) == digest:
                continue
            copy = None
            if data is not None:
                copy = self._copy_path(at, name)
                target = self.root / copy
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                except OSError:
                    continue  # not recorded: looked at again next time
            status = "changed" if name in self.seen else "added"
            self.seen[name] = digest
            line = {"at": at, "label": label, "t": stamp, "path": name, "status": status,
                    "size": info.st_size if data is None else len(data), "file": copy}
            if data is None:
                line["too_large"] = True
            lines.append(line)
        for name in sorted(set(self.seen) - set(files)):
            del self.seen[name]
            lines.append({"at": at, "label": label, "t": stamp, "path": name, "status": "deleted", "size": 0,
                          "file": None})
        if lines:
            self.root.mkdir(parents=True, exist_ok=True)
            with (self.root / "index.jsonl").open("a", encoding="utf-8") as stream:
                stream.writelines(json.dumps(line) + "\n" for line in lines)

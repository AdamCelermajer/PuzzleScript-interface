"""The bank: every API key and OAuth login the agent uses, in one file in the repo (git-ignored).

  {"openrouter": {"type": "api", "key": "sk-..."},
   "codex": {"type": "oauth", "access": "...", "refresh": "...", "id_token": "...",
             "account_id": "...", "expires": 1793000000}}

Fill it with ``python -m my_agent.auth.connect``. Inside a run's container the launcher stages only
the entries the run needs, at ``/credentials/bank.json``.
"""
import json
import os
from pathlib import Path

BANK = Path(__file__).resolve().parent / "bank.json"
CONTAINER_BANK = Path("/credentials/bank.json")


class NotConnected(KeyError):
    pass


class Bank:
    def __init__(self, path: str | Path = BANK) -> None:
        self.path = Path(path)

    def all(self) -> dict:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def get(self, name: str) -> dict:
        entries = self.all()
        if name not in entries:
            raise NotConnected(f"{name} is not connected: run `python -m my_agent.auth.connect {name}`")
        return entries[name]

    def set(self, name: str, entry: dict) -> None:
        entries = self.all()
        entries[name] = entry
        self._write(entries)

    def remove(self, name: str) -> bool:
        entries = self.all()
        found = entries.pop(name, None) is not None
        if found:
            self._write(entries)
        return found

    def _write(self, entries: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(entries, indent=2), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(self.path)


def default_bank() -> Bank:
    """The staged bank inside a run's container, the repo's bank everywhere else."""
    return Bank(CONTAINER_BANK if CONTAINER_BANK.is_file() else BANK)

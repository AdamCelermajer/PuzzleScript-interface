"""Connect the agent to a provider; everything is saved in the bank (my_agent/auth/bank.json).

  python -m my_agent.auth.connect openrouter        ask for an API key (hidden) and save it
  python -m my_agent.auth.connect nanogpt
  python -m my_agent.auth.connect codex             ChatGPT login in the browser
  python -m my_agent.auth.connect codex --import    copy the existing Codex CLI login once
  python -m my_agent.auth.connect list              what is connected (names only)
  python -m my_agent.auth.connect remove NAME
"""
import argparse
import getpass
import sys
import time

from my_agent.auth import codex_login
from my_agent.auth.bank import Bank


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m my_agent.auth.connect", description=__doc__.split("\n\n")[0])
    parser.add_argument("name", help="openrouter, nanogpt, codex, ... or list / remove")
    parser.add_argument("target", nargs="?", help="for remove: the name to remove")
    parser.add_argument("--import", dest="import_cli", action="store_true",
                        help="codex: copy the login from ~/.codex/auth.json instead of a browser login")
    options = parser.parse_args(argv)
    bank = Bank()
    if options.name == "list":
        for name, entry in sorted(bank.all().items()):
            note = ""
            if entry.get("type") == "oauth":
                hours = (entry.get("expires", 0) - time.time()) / 3600
                note = f" (access token {'expired' if hours <= 0 else f'valid {hours:.0f} h more'}, refreshed automatically)"
            print(f"{name}: {entry.get('type')}{note}")
        return 0
    if options.name == "remove":
        if not options.target:
            parser.error("remove needs a name")
        print("removed" if bank.remove(options.target) else f"{options.target} was not connected")
        return 0
    if options.name == "codex":
        entry = codex_login.import_codex_cli() if options.import_cli else codex_login.browser_login()
        bank.set("codex", entry)
        print(f"codex connected ({'imported from the Codex CLI' if options.import_cli else 'browser login'}).")
        return 0
    key = getpass.getpass(f"{options.name} API key (hidden): ").strip()
    if not key:
        print("no key given, nothing saved", file=sys.stderr)
        return 1
    bank.set(options.name, {"type": "api", "key": key})
    print(f"{options.name} connected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Qwen3.8 27B FP8 on one Nebius GPU VM, served as by Modal on 3 Dec (serve.sh, in the vllm/vllm-openai:v0.31.0
image) and reached from this PC at localhost:18100 (common.py). The machine's record is output/qwen_server/nebius.json.

The Nebius CLI has no Windows build, so it runs in Docker (nebius-cli.Dockerfile, built on first use) with the repo's
_local/nebius folder (gitignored) as its config folder: profile, service-account key, VM SSH key, project id.

    uv run python scripts/qwen_server/nebius_server.py login --project-id P --service-account-id S --public-key-id K --private-key FILE
    uv run python scripts/qwen_server/nebius_server.py prices                                      # spot prices now
    uv run python scripts/qwen_server/nebius_server.py up [--preemptible --max-price 1.20] --yes   # billing starts (--dry-run: print only)
    uv run python scripts/qwen_server/nebius_server.py status
    uv run python scripts/qwen_server/nebius_server.py stop --yes | start --yes                    # stopped: only the disk bills
    uv run python scripts/qwen_server/nebius_server.py down --yes                                  # deletes the VM and its disk
    uv run python scripts/qwen_server/nebius_server.py cli <nebius arguments>                      # the CLI itself

--preemptible: a spot VM, capped by a pricing policy at --max-price per GPU hour. Nebius stops it when it needs the GPU
or the spot price passes the cap (60 s notice; the disk is kept, the public IP changes); the keeper starts it again
every 5 minutes until it runs, and the server comes back by itself (Docker restart policy).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

PROVIDER = "nebius"
CONFIG = common.ROOT / "_local" / "nebius"  # mounted as /root/.nebius
SETTINGS = CONFIG / "settings.json"
VM_KEY = CONFIG / "vm_ed25519"
IMAGE = "puzzlescript-nebius-cli:local"
DOCKERFILE = Path(__file__).with_name("nebius-cli.Dockerfile")
PROFILE = "qwen"
USER = "qwen"
SERVE_PATH = "/home/qwen/serve.sh"
BOOT_IMAGE = "ubuntu24.04-cuda13.0"  # NVIDIA driver, CUDA and the container toolkit; serve.sh adds Docker
DISK_GB = 150
# On-demand $ per GPU hour, nebius.com/prices on 7 Dec 2026 (preemptible: from $0.79, the spot price moves).
ON_DEMAND = {"gpu-h100-sxm": 4.50, "gpu-h200-sxm": 5.40, "gpu-rtx6000": 1.80, "gpu-rtx6000-a": 1.80}
RESTART_EVERY_MINUTES = 5


class NebiusError(SystemExit):
    pass


def ensure_image() -> None:
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode != 0:
        print("building the Nebius CLI image...", flush=True)
        subprocess.run(["docker", "build", "-q", "-t", IMAGE, "-f", str(DOCKERFILE), str(DOCKERFILE.parent)], check=True)


def cli_command(*args: str, interactive: bool = False) -> list[str]:
    return ["docker", "run", "--rm", *(["-it"] if interactive else []),
            "--mount", f"type=bind,src={CONFIG},dst=/root/.nebius", IMAGE, *args, "--no-browser", "--no-check-update"]


def cli(*args: str, timeout: float = 900) -> dict | list | str:
    """One CLI call; its JSON output parsed when there is any. NebiusError (a SystemExit) on failure."""
    ensure_image()
    CONFIG.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(cli_command(*args), capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise NebiusError(f"nebius {' '.join(args[:3])}: {(done.stderr or done.stdout).strip()[:600]}")
    out = done.stdout.strip()
    try:
        return json.loads(out) if out else ""
    except ValueError:
        return out


def project_id() -> str:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))["project_id"]
    except (OSError, ValueError, KeyError):
        raise SystemExit(f"No Nebius project recorded ({SETTINGS}): run login first") from None


def resource_id(made) -> str:
    """The id in a create command's JSON output (the resource, or the operation that made it)."""
    if isinstance(made, dict):
        found = (made.get("metadata") or {}).get("id") or made.get("resource_id")
        if found:
            return str(found)
    raise NebiusError(f"no id in the CLI's answer: {str(made)[:300]}")


def vm_state(info: dict) -> str:
    return str((info.get("status") or {}).get("state") or "").upper()


def public_ip(info: dict) -> str | None:
    for interface in (info.get("status") or {}).get("network_interfaces") or []:
        address = (interface.get("public_ip_address") or {}).get("address")
        if address:
            return str(address).split("/")[0]
    return None


def address_of(instance: str) -> tuple[str, int] | None:
    info = cli("compute", "instance", "get", "--id", instance, "--format", "json")
    ip = public_ip(info) if isinstance(info, dict) and vm_state(info).endswith("RUNNING") else None
    return (ip, 22) if ip else None


def user_data() -> str:
    pub = VM_KEY.with_name(VM_KEY.name + ".pub")
    public = pub.read_text(encoding="utf-8").strip() if pub.is_file() else "<this PC's VM key: _local/nebius/vm_ed25519.pub>"
    return ("#cloud-config\nusers:\n"
            f"  - name: {USER}\n    sudo: ALL=(ALL) NOPASSWD:ALL\n    shell: /bin/bash\n"
            f"    ssh_authorized_keys:\n      - {public}\n")


def create_args(name: str, platform: str, preset: str, subnet: str, policy: str | None, project: str) -> list[str]:
    interfaces = json.dumps([{"name": "eth0", "ip_address": {}, "public_ip_address": {}, "subnet_id": subnet}])
    args = ["compute", "instance", "create", "--name", name, "--parent-id", project,
            "--resources-platform", platform, "--resources-preset", preset,
            "--boot-disk-managed-disk-name", f"{name}-boot", "--boot-disk-managed-disk-type", "network_ssd",
            "--boot-disk-managed-disk-size-gibibytes", str(DISK_GB),
            "--boot-disk-managed-disk-source-image-family-image-family", BOOT_IMAGE,
            "--boot-disk-attach-mode", "read_write", "--network-interfaces", interfaces,
            "--cloud-init-user-data", user_data(), "--format", "json"]
    if policy:  # preemptible: stopped (not deleted) when preempted, at most the policy's price
        args += ["--preemptible-on-preemption", "stop", "--recovery-policy", "fail", "--spot-pricing-policy-id", policy]
    return args


def instance_id() -> str:
    state = common.load(PROVIDER)
    if not state.get("id"):
        raise SystemExit(f"No VM recorded in {common.record_path(PROVIDER)}"
                         + (" (creation got no clear answer: check the Nebius console)" if state else ""))
    return state["id"]


def stop_after_failure(why: str) -> None:
    print(f"{why}. Stopping the VM so its GPU does not keep billing...", flush=True)
    try:
        cli("compute", "instance", "stop", "--id", instance_id())
        common.save(PROVIDER, stopped=True, stopped_at=common.utc_now())
    except (OSError, subprocess.SubprocessError, SystemExit) as exc:
        raise SystemExit(f"{why}. STOPPING FAILED ({exc}): THE VM MAY STILL BE BILLING. Run stop --yes or down --yes, "
                         "or check the Nebius console") from None
    raise SystemExit(f"{why}. The VM is stopped (only its disk bills). Fix the cause and run start --yes, or down --yes")


# -- commands -------------------------------------------------------------------------------------------------------
def login(args: argparse.Namespace) -> None:
    """Once: a CLI profile for a service account (Nebius console: Administration > Service accounts > Authorized keys)."""
    CONFIG.mkdir(parents=True, exist_ok=True)
    source = Path(args.private_key).resolve()
    key = CONFIG / "service_account.pem"
    if source != key.resolve():
        key.write_bytes(source.read_bytes())
    cli("profile", "create", "--profile", PROFILE, "--endpoint", "api.nebius.cloud", "--parent-id", args.project_id,
        "--service-account-id", args.service_account_id, "--public-key-id", args.public_key_id,
        "--private-key-file-path", "/root/.nebius/service_account.pem")
    SETTINGS.write_text(json.dumps({"project_id": args.project_id}, indent=2), encoding="utf-8")
    platforms = cli("compute", "platform", "list", "--parent-id", args.project_id, "--format", "json")
    names = [str((p.get("metadata") or {}).get("name")) for p in (platforms.get("items") or [])] if isinstance(platforms, dict) else []
    print("profile ready; GPU platforms in this project:", ", ".join(n for n in names if n.startswith("gpu")) or "none listed")


def prices(_: argparse.Namespace) -> None:
    found = cli("billing", "v1alpha1", "spot-price", "list", "--format", "json")
    print(json.dumps(found, indent=1)[:4000])
    print("on-demand per GPU hour (7 Dec):", ", ".join(f"{k} ${v:.2f}" for k, v in ON_DEMAND.items()))


def up(args: argparse.Namespace) -> None:
    if args.preemptible and args.max_price is None:
        raise SystemExit("--preemptible needs --max-price: the most you pay per GPU hour (see prices)")
    if not args.dry_run:
        common.require_yes(args.yes, f"This creates a {args.platform} VM and billing starts.")
        if common.load(PROVIDER) and not common.load(PROVIDER).get("destroyed"):
            common.new_record(PROVIDER)  # refuses with the reason
    name = f"qwen-server-{time.strftime('%Y%m%d%H%M%S')}"
    if args.dry_run:
        project = project_id() if SETTINGS.is_file() else "<project id>"
        policy = "<pricing policy id>" if args.preemptible else None
        if args.preemptible:
            print("nebius billing pricing-policy create --parent-id", project, "--name", name.replace("-", ""),
                  "--compute-instance-spec-v1-platform", args.platform, "--pricing-max-price-v1-max-price", str(args.max_price))
        print("nebius", " ".join(json.dumps(a) if any(c in a for c in ' "\n{') else a
                                 for a in create_args(name, args.platform, args.preset, "<subnet id>", policy, project)))
        return
    if not VM_KEY.is_file():
        CONFIG.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "qwen-server", "-f", str(VM_KEY)], check=True)
    subnets = cli("vpc", "subnet", "list", "--parent-id", project_id(), "--format", "json")
    items = subnets.get("items") if isinstance(subnets, dict) else None
    if not items:
        raise SystemExit("The project has no subnet: create the default network in the Nebius console first")
    subnet = resource_id(items[0])
    policy = None
    if args.preemptible:
        policy = resource_id(cli("billing", "pricing-policy", "create", "--parent-id", project_id(),
                                 "--name", name.replace("-", ""), "--compute-instance-spec-v1-platform", args.platform,
                                 "--pricing-max-price-v1-max-price", str(args.max_price), "--format", "json"))
    gpus = int(re.match(r"(\d+)gpu", args.preset).group(1)) if re.match(r"(\d+)gpu", args.preset) else 1
    created = {"provider": PROVIDER, "name": name, "platform": args.platform, "preset": args.preset, "gpus": gpus,
               "preemptible": args.preemptible, "max_price": args.max_price, "policy": policy,
               "rented_at": common.utc_now(), "user": USER, "key": str(VM_KEY), "serve_path": SERVE_PATH, "stopped": False}
    common.new_record(PROVIDER, id=None, **created)  # before the call: an unclear answer may still have made a VM
    try:
        made = cli(*create_args(name, args.platform, args.preset, subnet, policy, project_id()))
        number = resource_id(made)
    except (OSError, subprocess.SubprocessError, SystemExit) as exc:
        listed = cli("compute", "instance", "list", "--parent-id", project_id(), "--format", "json")
        found = [i for i in (listed.get("items") or [] if isinstance(listed, dict) else [])
                 if (i.get("metadata") or {}).get("name") == name]
        if not found:
            common.record_path(PROVIDER).unlink(missing_ok=True)  # nothing was made
            raise SystemExit(f"The VM was not created: {exc}") from None
        number = resource_id(found[0])
    state = common.save(PROVIDER, id=number)
    print(f"Created VM {state['id']} ({args.platform}, {args.preset}); billing has started.", flush=True)
    try:
        host, port = common.wait_for_ssh(lambda: address_of(state["id"]), state, minutes=30)
    except SystemExit as exc:
        stop_after_failure(str(exc))
    state = common.save(PROVIDER, host=host, port=port)
    failed = common.install_and_serve(state, {"QWEN_ROOT": "/srv/qwen", "VLLM": "docker"})
    if failed:
        stop_after_failure(f"Setup failed: {failed}")
    finish()


def finish() -> None:
    if common.start_keeper(PROVIDER, Path(__file__).resolve()):
        print(f"The server answers at localhost:{common.LOCAL_PORT}; runs reach it at {common.TUNNEL_URL}.")
    else:
        print(f"The server is up but localhost:{common.LOCAL_PORT} does not answer yet: see status and "
              f"{common.LOGS / (PROVIDER + '-keeper.log')}")
    warning = common.endpoint_warning()
    if warning:
        print("WARNING:", warning)


def status(_: argparse.Namespace) -> None:
    state = common.load(PROVIDER)
    if not state:
        print("No VM recorded.")
        return
    info = {}
    if state.get("id") and not state.get("destroyed"):
        try:
            info = cli("compute", "instance", "get", "--id", state["id"], "--format", "json")
        except (OSError, subprocess.SubprocessError, SystemExit) as exc:
            info = {"status": {"state": f"unknown ({exc})"}}
    hours = common.hours_since(state.get("rented_at"))
    rate = ON_DEMAND.get(state.get("platform"), 0) * (state.get("gpus") or 1)
    cost = (f"spot, at most ${state.get('max_price')}/GPU h" if state.get("preemptible")
            else f"${rate:.2f}/h, at most about ${rate * hours:.2f} so far")
    print(f"Nebius VM {state.get('id')}: {'deleted' if state.get('destroyed') else vm_state(info) or 'gone'}, "
          f"{state.get('platform')} {state.get('preset')}, {cost}, created {hours:.1f} h ago"
          + (", stopped by hand" if state.get("stopped") else ""))
    if state.get("destroyed"):
        return
    print(f"server at localhost:{common.LOCAL_PORT}: {'answers' if common.server_answers() else 'does not answer'}; "
          f"keeper {'running' if common.pid_alive(state.get('keeper')) else 'not running'}: {common.keeper_tail(PROVIDER)}")
    if state.get("host") and vm_state(info).endswith("RUNNING"):
        print("gpu:", common.remote(state, "nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader"))
    warning = common.endpoint_warning()
    if warning:
        print("WARNING:", warning)


def stop(args: argparse.Namespace) -> None:
    common.require_yes(args.yes, "This stops the VM (only its disk bills); runs using it wait, then give up.")
    common.save(PROVIDER, stopped=True, stopped_at=common.utc_now())  # first, so the keeper does not start it again
    try:
        cli("compute", "instance", "stop", "--id", instance_id())
    except SystemExit as exc:
        common.save(PROVIDER, stopped=False)
        raise SystemExit(f"Stopping failed, THE VM MAY STILL BE BILLING: {exc}") from None
    print("the VM is stopped")


def start(args: argparse.Namespace) -> None:
    common.require_yes(args.yes, "This starts the VM again and billing resumes.")
    cli("compute", "instance", "start", "--id", instance_id())
    state = common.save(PROVIDER, stopped=False)
    host, port = common.wait_for_ssh(lambda: address_of(state["id"]), state, minutes=30)
    common.save(PROVIDER, host=host, port=port)
    print("The VM runs; its server starts by itself, which takes a few minutes.")
    finish()


def down(args: argparse.Namespace) -> None:
    common.require_yes(args.yes, "This deletes the VM and its disk for good; runs using it wait, then give up.")
    state = common.load(PROVIDER)
    number = instance_id()
    if state.get("destroyed"):
        raise SystemExit(f"VM {number} is already deleted")
    if state.get("host"):
        common.LOGS.mkdir(parents=True, exist_ok=True)
        try:
            done = common.ssh(state, "sudo docker logs qwen-vllm 2>&1 | tail -n 20000", timeout=300)
            (common.LOGS / f"nebius-{number}-vllm.log").write_bytes(done.stdout)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"The server log was not copied: {exc}")
    cli("compute", "instance", "delete", "--id", number)  # also deletes its managed boot disk
    listed = cli("compute", "instance", "list", "--parent-id", project_id(), "--format", "json")
    if any(resource_id(item) == number for item in (listed.get("items") or [] if isinstance(listed, dict) else [])):
        raise SystemExit(f"VM {number} is STILL LISTED: it may be billing. Check the Nebius console")
    common.save(PROVIDER, destroyed=True, destroyed_at=common.utc_now())
    common.stop_keeper(PROVIDER)
    if state.get("policy"):
        try:
            cli("billing", "pricing-policy", "delete", "--id", state["policy"])
        except SystemExit as exc:
            print(f"The pricing policy {state['policy']} was not deleted (it costs nothing): {exc}")
    print("VM and disk deleted: billing ended")


def revive(state: dict) -> tuple[str, int] | None:
    """For the keeper: the address of a running VM; a VM stopped by Nebius (preempted) is started again, at most every
    RESTART_EVERY_MINUTES (it fails while there is no capacity or the spot price is above the cap)."""
    info = cli("compute", "instance", "get", "--id", state["id"], "--format", "json")
    now = vm_state(info) if isinstance(info, dict) else ""
    if now.endswith("RUNNING"):
        ip = public_ip(info)
        return (ip, 22) if ip else None
    if now.endswith("STOPPED") and not state.get("stopped"):
        if common.hours_since(state.get("start_tried_at")) * 60 >= RESTART_EVERY_MINUTES or not state.get("start_tried_at"):
            common.save(PROVIDER, start_tried_at=common.utc_now())
            common.log_line(PROVIDER, "the VM was stopped by Nebius (preempted): starting it again")
            try:
                cli("compute", "instance", "start", "--id", state["id"])
                common.log_line(PROVIDER, "started")
            except SystemExit as exc:
                common.log_line(PROVIDER, f"not started yet: {exc}")
    return None


def reconnect(_: argparse.Namespace) -> None:
    """The keeper again (after this PC restarted or slept), without touching the VM."""
    instance_id()
    finish()


def keep(_: argparse.Namespace) -> None:
    common.keeper_loop(PROVIDER, revive)


def run_cli(args: argparse.Namespace) -> None:
    ensure_image()
    CONFIG.mkdir(parents=True, exist_ok=True)
    sys.exit(subprocess.run(cli_command(*args.rest, interactive=sys.stdin.isatty())).returncode)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("login")
    for flag in ("--project-id", "--service-account-id", "--public-key-id", "--private-key"):
        command.add_argument(flag, required=True)
    command.set_defaults(func=login)
    commands.add_parser("prices").set_defaults(func=prices)
    command = commands.add_parser("up")
    command.add_argument("--platform", default="gpu-h100-sxm", help="see: cli compute platform list")
    command.add_argument("--preset", default="1gpu-16vcpu-200gb")
    command.add_argument("--preemptible", action="store_true", help="a spot VM, capped at --max-price per GPU hour")
    command.add_argument("--max-price", type=float)
    command.add_argument("--dry-run", action="store_true", help="print the CLI commands, create nothing")
    command.add_argument("--yes", action="store_true")
    command.set_defaults(func=up)
    commands.add_parser("status").set_defaults(func=status)
    commands.add_parser("reconnect", help="start the keeper again (after this PC restarted)").set_defaults(func=reconnect)
    for name, func in (("stop", stop), ("start", start), ("down", down)):
        command = commands.add_parser(name)
        command.add_argument("--yes", action="store_true")
        command.set_defaults(func=func)
    commands.add_parser("keep").set_defaults(func=keep)
    command = commands.add_parser("cli")
    command.add_argument("rest", nargs=argparse.REMAINDER)
    command.set_defaults(func=run_cli)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()

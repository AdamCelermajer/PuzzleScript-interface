"""Qwen3.8 27B FP8 on one rented vast.ai machine, served as by Modal on 3 Dec (serve.sh) and reached from this PC at
localhost:18100 (common.py). The machine's record is output/qwen_server/vast.json; one machine at a time.

    uv run python scripts/qwen_server/vast_server.py offers [--spot] [--gpu "H100 SXM"]    # read-only
    uv run python scripts/qwen_server/vast_server.py up OFFER [--spot --bid 0.70] --yes    # billing starts
    uv run python scripts/qwen_server/vast_server.py status                               # machine, cost, server
    uv run python scripts/qwen_server/vast_server.py stop --yes | start --yes             # stopped: only the disk bills
    uv run python scripts/qwen_server/vast_server.py down --yes                           # ends the rental and all billing

--spot rents interruptible at your bid: vast.ai pauses the machine when outbid (its disk is kept) and resumes it when
the bid wins again; the server restarts by itself (onstart) and the keeper reconnects the tunnel.
VAST_API_KEY stays in .env and is never printed.
"""
from __future__ import annotations

import argparse
import http.client
import json
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vast"))
import campaign as vast  # noqa: E402 - the campaign's tested API, SSH-address and account helpers
import common  # noqa: E402

PROVIDER = "vast"
IMAGE = "vastai/vllm:v0.31.0-cuda-13.0"
DISK_GB = 120
MIN_RELIABILITY = 0.97
MIN_DOWN_MBPS = 500  # the 29 GB download: about 8 min at 500 Mbps, billed
MIN_TOTAL_GPU_MB = 79_000  # the weights and a long context on the machine's GPUs together
MAX_DOLLARS_PER_HOUR = 2.5  # up refuses a dearer price (--max-dph overrides)
SERVE_PATH = "/workspace/serve.sh"
# vast.ai runs this at each container start: after a pause or a stop, the server starts again by itself.
ONSTART = (f"mkdir -p /workspace/logs; [ -f {SERVE_PATH} ] && "
           f"(nohup bash {SERVE_PATH} > /workspace/logs/serve.log 2>&1 &)")


def matching_offers(spot: bool, gpu: str | None = None, gpus: int = 1, limit: int = 500) -> list[dict]:
    """The offers that pass the filters, cheapest first (for spot: by the lowest bid)."""
    query = {"verified": {"eq": True}, "rentable": {"eq": True}, "rented": {"eq": False}, "num_gpus": {"eq": gpus},
             "cpu_arch": {"eq": "amd64"},  # the vLLM image is x86 (GB10/GB200 hosts are ARM)
             "disk_space": {"gte": DISK_GB}, "reliability2": {"gte": MIN_RELIABILITY}, "cuda_max_good": {"gte": 13.0},
             "inet_down": {"gte": MIN_DOWN_MBPS}, "order": [["dph_total", "asc"]], "limit": limit,
             "type": "bid" if spot else "on-demand"}
    if gpu:
        query["gpu_name"] = {"eq": gpu}
    else:
        query["gpu_ram"] = {"gte": MIN_TOTAL_GPU_MB // gpus}
    found = vast.request("GET", "bundles/?" + urllib.parse.urlencode({"q": json.dumps(query)})).get("offers", [])
    # Mainland China: Hugging Face is often unreachable, and the tunnel has to hold for days.
    found = [o for o in found if not str(o.get("geolocation") or "").endswith("CN")]
    return sorted(found, key=lambda o: price_of(o, spot))


def price_of(offer: dict, spot: bool) -> float:
    return float((offer.get("min_bid") if spot else None) or offer.get("dph_total") or 0)


def rent_body(spot: bool, bid: float | None) -> dict:
    body = {"client_id": "me", "image": IMAGE, "disk": DISK_GB, "runtype": "ssh_direc ssh_proxy",
            "label": "qwen-server", "onstart": ONSTART}
    if spot:
        body["price"] = bid  # interruptible: the bid in $/h
    return body


def address_of(instance_id: int) -> tuple[str, int] | None:
    info = vast.instance(instance_id)
    return vast.ssh_address(info) if info.get("actual_status") == "running" else None


def instance_id() -> int:
    state = common.load(PROVIDER)
    if not state.get("id"):
        raise SystemExit(f"No machine recorded in {common.record_path(PROVIDER)}"
                         + (" (the rent got no clear answer: check https://cloud.vast.ai/instances/)" if state else ""))
    return state["id"]


def set_state(wanted: str) -> str:
    """Asks vast.ai to stop or start the machine; returns the status it reached within 2 min."""
    number = instance_id()
    vast.request("PUT", f"instances/{number}/", {"state": wanted})
    actual = None
    for _ in range(12):
        time.sleep(10)
        actual = vast.instance(number).get("actual_status")
        if (wanted == "stopped") == (actual in vast.STOPPED):
            break
    return str(actual)


def stop_after_failure(why: str) -> None:
    """A failed step must not leave the machine billing unattended: stop it (not destroy), then exit."""
    print(f"{why}. Stopping the machine so it does not keep billing...", flush=True)
    try:
        now = set_state("stopped")
    except (OSError, SystemExit) as exc:
        now = f"unknown ({exc})"
    common.save(PROVIDER, stopped=now in vast.STOPPED)
    if now not in vast.STOPPED:
        raise SystemExit(f"{why}. STOPPING NOT CONFIRMED (the machine is {now}): IT MAY STILL BE BILLING. Run "
                         "stop --yes or down --yes, or check https://cloud.vast.ai/instances/")
    raise SystemExit(f"{why}. The machine is now {now} (only its disk bills). Fix the cause and run start --yes, "
                     "or down --yes")


# -- commands -------------------------------------------------------------------------------------------------------
def offers(args: argparse.Namespace) -> None:
    found = matching_offers(args.spot, args.gpu, args.gpus)
    if not found:
        raise SystemExit("No offer passes the filters right now")
    for o in found[:args.limit]:
        price = f"bid from ${o.get('min_bid') or 0:.2f}/h" if args.spot else f"${o.get('dph_total') or 0:.2f}/h"
        print(f"#{o['id']}  {price}  {o.get('num_gpus')}x{o.get('gpu_name')} {(o.get('gpu_ram') or 0) / 1024:.0f} GB  "
              f"{o.get('geolocation')}  down {o.get('inet_down') or 0:.0f} Mbps  reliability {o.get('reliability2') or 0:.3f}"
              f"  max {(o.get('duration') or 0) / 86400:.0f} days")


def up(args: argparse.Namespace) -> None:
    common.require_yes(args.yes, f"This rents offer {args.offer} and billing starts.")
    if args.spot and args.bid is None:
        raise SystemExit("--spot needs --bid: your price in $/h, at least the offer's lowest bid (see offers --spot)")
    if common.load(PROVIDER) and not common.load(PROVIDER).get("destroyed"):
        common.new_record(PROVIDER)  # refuses with the reason
    key = vast.ssh_key()
    if not key.is_file():
        raise SystemExit(f"Missing SSH key {vast.SSH_KEY_IN_REPO}")
    offer = next((o for o in matching_offers(args.spot, args.gpu, args.gpus, limit=1000) if o.get("id") == args.offer), None)
    if offer is None:
        raise SystemExit(f"Offer {args.offer} is not among the offers that pass the filters now (see: offers"
                         + (" --spot" if args.spot else "") + ")")
    price = args.bid if args.spot else float(offer.get("dph_total") or 0)
    problems = []
    if args.spot and args.bid < float(offer.get("min_bid") or 0):
        problems.append(f"the bid ${args.bid:.2f}/h is below the lowest bid ${offer['min_bid']:.2f}/h")
    if not price or price > args.max_dph:
        problems.append(f"${price:.2f}/h is not within the ${args.max_dph:.2f}/h limit (--max-dph)")
    if problems:
        raise SystemExit(f"Not renting offer {args.offer}: " + "; ".join(problems))
    print(f"Offer {args.offer}: {offer['num_gpus']}x{offer['gpu_name']}, ${price:.2f}/h"
          f"{' (interruptible bid)' if args.spot else ''}, {offer.get('geolocation')}", flush=True)
    rented = {"provider": PROVIDER, "offer": args.offer, "dph": price, "spot": args.spot, "gpu": offer["gpu_name"],
              "gpus": offer["num_gpus"], "rented_at": common.utc_now(), "user": "root", "key": str(key),
              "serve_path": SERVE_PATH, "stopped": False}
    unknown = (f"A machine may be BILLING: check https://cloud.vast.ai/instances/ now. {common.record_path(PROVIDER)} "
               "records this and blocks another rent until you delete it.")
    try:
        made = vast.request("PUT", f"asks/{args.offer}/", rent_body(args.spot, args.bid))
    except (OSError, ValueError, http.client.HTTPException, vast.VastError) as exc:
        # No clear answer (timeout, cut-off reply, a server error): the rent may have gone through.
        if isinstance(exc, vast.VastError) and exc.status < 500:
            raise  # a clear refusal: nothing was rented
        common.new_record(PROVIDER, id=None, rent_error=f"{type(exc).__name__}: {exc}", **rented)
        raise SystemExit(f"The rent request got no clear answer ({type(exc).__name__}: {exc}).\n{unknown}") from None
    number = made.get("new_contract")
    state = common.new_record(PROVIDER, id=number, **rented)
    if not number:
        common.save(PROVIDER, rent_response=made)
        raise SystemExit(f"vast.ai accepted the rent but returned no instance id: {made}\n{unknown}")
    print(f"Rented instance {number}; billing has started.", flush=True)
    try:
        host, port = common.wait_for_ssh(lambda: address_of(number), state, minutes=60)
    except SystemExit as exc:
        stop_after_failure(str(exc))
    state = common.save(PROVIDER, host=host, port=port)
    failed = common.install_and_serve(state, {"QWEN_ROOT": "/workspace"})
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
        print("No machine recorded.")
        return
    try:
        info = vast.instance(state["id"]) if state.get("id") and not state.get("destroyed") else {}
    except (OSError, SystemExit) as exc:  # VastError is a SystemExit
        info = {"actual_status": f"unknown ({exc})"}
    hours = common.hours_since(state.get("rented_at"))
    print(f"vast.ai instance {state.get('id')}: {'destroyed' if state.get('destroyed') else info.get('actual_status') or 'gone'}"
          f", {state.get('gpus')}x{state.get('gpu')}, ${state.get('dph') or 0:.2f}/h{' (interruptible bid)' if state.get('spot') else ''}"
          f", rented {hours:.1f} h ago, at most about ${(state.get('dph') or 0) * hours:.2f} so far"
          + (", stopped by hand" if state.get("stopped") else ""))
    if state.get("destroyed"):
        return
    print(f"server at localhost:{common.LOCAL_PORT}: {'answers' if common.server_answers() else 'does not answer'}; "
          f"keeper {'running' if common.pid_alive(state.get('keeper')) else 'not running'}: {common.keeper_tail(PROVIDER)}")
    if state.get("host") and info.get("actual_status") == "running":
        print("gpu:", common.remote(state, "nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader"))
        print("server log:", common.remote(state, "grep throughput /workspace/logs/vllm.log | tail -n 1 | cut -c1-200"))
    warning = common.endpoint_warning()
    if warning:
        print("WARNING:", warning)


def stop(args: argparse.Namespace) -> None:
    common.require_yes(args.yes, "This stops the machine (only its disk bills); runs using it wait, then give up.")
    now = set_state("stopped")
    common.save(PROVIDER, stopped=now in vast.STOPPED, stopped_at=common.utc_now())
    print("the machine is now:", now)


def start(args: argparse.Namespace) -> None:
    common.require_yes(args.yes, "This starts the machine again and billing resumes.")
    number = instance_id()
    vast.request("PUT", f"instances/{number}/", {"state": "running"})
    state = common.save(PROVIDER, stopped=False)
    host, port = common.wait_for_ssh(lambda: address_of(number), state, minutes=60)
    common.save(PROVIDER, host=host, port=port)
    print("The machine runs; its server starts by itself (onstart), which takes a few minutes.")
    finish()


def down(args: argparse.Namespace) -> None:
    common.require_yes(args.yes, "This ends the rental for good; runs using it wait, then give up.")
    state = common.load(PROVIDER)
    number = instance_id()
    if state.get("destroyed"):
        raise SystemExit(f"Instance {number} is already destroyed")
    if state.get("host"):
        common.LOGS.mkdir(parents=True, exist_ok=True)
        try:
            done = common.ssh(state, "cat /workspace/logs/vllm.log", timeout=300)
            (common.LOGS / f"vast-{number}-vllm.log").write_bytes(done.stdout)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"The server log was not copied: {exc}")
    vast.request("DELETE", f"instances/{number}/")
    for _ in range(18):
        time.sleep(10)
        if not vast.on_account(number):
            common.save(PROVIDER, destroyed=True, destroyed_at=common.utc_now())
            common.stop_keeper(PROVIDER)
            print("gone from the account: billing ended")
            return
    print("STILL ON THE ACCOUNT: it may be billing. Check https://cloud.vast.ai/instances/")


def reconnect(_: argparse.Namespace) -> None:
    """The keeper again (after this PC restarted or slept), without touching the machine."""
    instance_id()
    finish()


def keep(_: argparse.Namespace) -> None:
    """The keeper (started by up and start): vast.ai resumes a paused machine itself, so it only follows its address."""
    common.keeper_loop(PROVIDER, lambda state: address_of(state["id"]))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("offers")
    command.add_argument("--spot", action="store_true", help="interruptible offers, by their lowest bid")
    command.add_argument("--gpu", help='a GPU name as vast.ai writes it, e.g. "H100 SXM" or "RTX PRO 6000 S"')
    command.add_argument("--gpus", type=int, default=1)
    command.add_argument("--limit", type=int, default=15)
    command.set_defaults(func=offers)
    command = commands.add_parser("up")
    command.add_argument("offer", type=int)
    command.add_argument("--spot", action="store_true", help="interruptible, at --bid")
    command.add_argument("--bid", type=float, help="$/h for --spot")
    command.add_argument("--gpu")
    command.add_argument("--gpus", type=int, default=1)
    command.add_argument("--max-dph", type=float, default=MAX_DOLLARS_PER_HOUR)
    command.add_argument("--yes", action="store_true")
    command.set_defaults(func=up)
    commands.add_parser("status").set_defaults(func=status)
    commands.add_parser("reconnect", help="start the keeper again (after this PC restarted)").set_defaults(func=reconnect)
    for name, func in (("stop", stop), ("start", start), ("down", down)):
        command = commands.add_parser(name)
        command.add_argument("--yes", action="store_true")
        command.set_defaults(func=func)
    commands.add_parser("keep").set_defaults(func=keep)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()

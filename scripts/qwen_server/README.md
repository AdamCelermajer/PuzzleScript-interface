# Qwen server on a rented GPU (vast.ai or Nebius)

Replaces the Modal server (`scripts/modal/vllm_qwen.py`, stopped on 7 Dec 2026: too expensive). One machine serves
Qwen3.8 27B FP8 with vLLM v0.31.0 and the flags of the 3 Dec Modal server, word for word (`serve.sh`; a test checks
it), except the runs served at once, which follow the GPU memory: 6 on 80 GB as on Modal, 8 on 94 GB (H100 NVL), 12 on
135 GB or more (H200, B200). This PC reaches it through an SSH tunnel at `localhost:18100`, where runs look for `vast/`
models:

- model `vast/q3.8-27b-fp8`, as before;
- `VAST_LLM_BASE_URL` in `.env` unset, or `http://host.docker.internal:18100/v1` (the tools warn otherwise).

| Tool | Commands |
|---|---|
| `vast_server.py` | `offers [--spot] [--gpu NAME]` (read-only), `up OFFER [--spot --bid $/h] --yes`, `status`, `stop --yes`, `start --yes`, `down --yes` |
| `nebius_server.py` | `login ...` (once), `prices`, `up [--platform] [--preset] [--preemptible --max-price $/GPU h] [--dry-run] --yes`, `status`, `stop --yes`, `start --yes`, `down --yes`, `cli ...` |

Run them from the repository root with `uv run python scripts/qwen_server/<tool> ...`. Billing starts with `up` and
ends with `down`; `stop` leaves only the disk billing. One machine per provider is recorded in
`output/qwen_server/<provider>.json`, and `up` refuses while one is recorded and not destroyed. A machine left
idle keeps billing: nothing stops it by itself.

## Spot machines and runs

`--spot` (vast.ai: interruptible, at your bid) and `--preemptible` (Nebius: spot, capped by a pricing policy at
`--max-price`) are cheaper and can be taken away at any time. When that happens:

1. Each run's model call waits for the server (`agents/control.py`, `max_outage_minutes`, default 60; change it per
   run with `uv run python -m agents.control max-outage MINUTES RUN`).
2. The keeper, a detached process on this PC started by `up`, brings the machine back:
   - vast.ai resumes a paused machine by itself when the bid wins again; its `onstart` reruns `serve.sh`.
   - On Nebius, the keeper starts the stopped VM every 5 minutes until it runs. The server comes back by itself
     (Docker restart policy) and the new public IP is picked up.
3. The keeper reconnects the tunnel, and the waiting calls go on: same conversation, nothing lost.
4. A run whose wait ran out has stopped. `uv run python -m agents.control resume RUN` continues it on whatever
   machine serves next.

A machine stopped by hand (`stop --yes`) is left stopped. Its log is `output/qwen_server/logs/<provider>-keeper.log`.

## Prices seen on 7 Dec 2026

| | On-demand | Spot |
|---|---|---|
| vast.ai, 1 GPU, x86, ≥500 Mbps, reliability ≥0.97, not CN (`offers`) | A100 80 GB from $0.94/h, RTX PRO 6000 96 GB from $1.14/h, H100 from $2.31/h (NVL; SXM $4.61) | A100 / RTX PRO 6000 from $0.40/h, H100 from $0.55/h (lowest bids) |
| Nebius ([price page](https://docs.nebius.com/compute/resources/pricing)) | H100 $4.50, H200 $5.40, RTX PRO 6000 $1.80 per GPU hour | from $0.79 per GPU hour; the price moves, capped by `--max-price` |

The 3 Dec runs used an H100 (Modal). An RTX PRO 6000 is the same architecture as the RTX 5090s of the Oct-Nov vast.ai
campaign, which ran these flags. An A100 has no FP8 hardware, and these flags have not been tried on one.

## Nebius: once, before the first `up`

1. Account with billing, and a project in a region with the GPU. Default quota: H100 only in `eu-north1`; H200 in
   `eu-north1`, `eu-west1`, `us-central1`; RTX PRO 6000 in `us-central1`, `uk-south2`, `eu-south1`.
2. A service account that can create VMs and pricing policies (`editor` on the project), and an authorized key for it
   (console: Administration > Service accounts > Authorized keys). Download the private key.
3. `uv run python scripts/qwen_server/nebius_server.py login --project-id ... --service-account-id ... --public-key-id ... --private-key <file>`

The Nebius CLI has no Windows build, so it runs in Docker (`nebius-cli.Dockerfile`, built on first use). Its profile
and keys live in `_local/nebius/` (gitignored), with the VM's SSH key.

## What has been tested (7 Dec 2026)

- `serve.sh` has the Modal flags (test), and its bash syntax is valid. It has not run on a real GPU yet.
- `vast_server.py offers` against the live API. `up` was tested with the API faked: the refusals (no `--yes`, a bid
  below the lowest, a price over `--max-dph`), the rent request, and the record.
- The Nebius commands passed the real CLI's flag and value checks with no credentials, so nothing was created. They
  have not run against an account.
- SSH, installing the server, the keeper, the tunnel, and reconnecting after the machine went away and came back: on a
  local container standing in for the machine (44 s to answer again).
- Not tested: a real rental on either provider.

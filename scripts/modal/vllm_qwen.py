"""Qwen 3.8 27B FP8 on vLLM on one Modal H100, for lean-loop as model ``vast/q3.8-27b-fp8``.

The vLLM flags are those of the 21 Oct vast.ai server (docs/research/vast-setup-20261021.md), MTP 2 included,
on one GPU and 6 requests at a time. The credentials and the URL's label come from the repo's .env
(MODAL_TOKEN_ID, MODAL_TOKEN_SECRET, MODAL_VLLM_LABEL); the label is random, so the URL cannot be guessed.

    uvx --from modal python scripts/modal/vllm_qwen.py deploy [NAME]   # deploy; prints the URL; the GPU starts on the first request
    uvx --from modal python scripts/modal/vllm_qwen.py stop [NAME]     # stop the app: no container, no billing

NAME (optional, e.g. 2) deploys a second, separate server on its own GPU: app and URL label get "-NAME".

The GPU is billed only while a container runs: it starts on a request and stops after SCALEDOWN of no requests.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import modal

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2] if len(HERE.parents) > 2 else HERE.parent  # inside the container the file sits in /root
INSTANCE = os.environ.get("MODAL_VLLM_INSTANCE", "")  # set by main() from NAME
APP_NAME = "puzzlescript-qwen-vllm" + (f"-{INSTANCE}" if INSTANCE else "")
MODEL = "Qwen/Qwen3.8-27B-FP8"
SERVED = "q3.8-27b-fp8"
GPU = "H100"
SCALEDOWN = 10 * 60  # seconds without a request before the container (and its billing) stops


def env_file() -> dict[str, str]:
    values = {}
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


LABEL = os.environ.get("MODAL_VLLM_LABEL") or env_file().get("MODAL_VLLM_LABEL", "")
LABEL = LABEL + (f"-{INSTANCE}" if LABEL and INSTANCE else "")

# Modal looks for `python`; the vLLM image only names it python3.
image = (modal.Image.from_registry("vllm/vllm-openai:v0.31.0", setup_dockerfile_commands=[
             "RUN ln -sf \"$(command -v python3)\" /usr/local/bin/python && python --version"])
         .entrypoint([]))
hf_cache = modal.Volume.from_name("puzzlescript-hf-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("puzzlescript-vllm-cache", create_if_missing=True)
app = modal.App(APP_NAME)

COMMAND = [
    "vllm", "serve", MODEL, "--served-model-name", SERVED, "--host", "0.0.0.0", "--port", "8000",
    "--api-key", "unused",  # what lean-loop sends
    "--max-model-len", "262144", "--max-num-seqs", "6", "--gpu-memory-utilization", "0.95", "--kv-cache-dtype", "fp8",
    "--enable-chunked-prefill", "--max-num-batched-tokens", "8192",
    "--enable-prefix-caching", "--mamba-cache-mode", "align", "--enable-prompt-tokens-details",
    "--enable-auto-tool-choice", "--tool-call-parser", "qwen3_coder", "--reasoning-parser", "qwen3",
    "--default-chat-template-kwargs", '{"enable_thinking": true, "reasoning_effort": "xhigh"}',
    "--speculative-config", '{"method":"mtp","num_speculative_tokens":2}',
]


@app.function(image=image, gpu=GPU, volumes={"/root/.cache/huggingface": hf_cache, "/root/.cache/vllm": vllm_cache},
              timeout=24 * 3600, scaledown_window=SCALEDOWN, min_containers=0, max_containers=1)
@modal.concurrent(max_inputs=32)
@modal.web_server(port=8000, startup_timeout=40 * 60, label=LABEL or None)
def serve() -> None:
    subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
    subprocess.Popen(COMMAND)


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    instance = sys.argv[2] if len(sys.argv) > 2 else ""
    if command not in ("deploy", "stop"):
        print(__doc__)
        return 2
    if not LABEL:
        print("MODAL_VLLM_LABEL is missing from .env")
        return 1
    env = {**os.environ, **{k: v for k, v in env_file().items() if k.startswith("MODAL_")}, "MODAL_VLLM_INSTANCE": instance}
    app_name = "puzzlescript-qwen-vllm" + (f"-{instance}" if instance else "")
    if command == "deploy":
        return subprocess.run([sys.executable, "-m", "modal", "deploy", str(HERE)], env=env).returncode
    return subprocess.run([sys.executable, "-m", "modal", "app", "stop", app_name, "--yes"], env=env).returncode


if __name__ == "__main__":
    sys.exit(main())

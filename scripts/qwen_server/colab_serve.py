"""Qwen3.8 27B FP8 on vLLM 0.31.0 on one Colab GPU, with the flags of the 3 Dec Modal server (scripts/modal/vllm_qwen.py):
same FP8 weights, MTP 2, FP8 KV cache, 262,144 context, xhigh thinking, model name q3.8-27b-fp8, key "unused".
Only change: 3 runs at a time. Paste into one Colab cell and run it; run it again to restart the server.
The server listens on 0.0.0.0:8000; its log is /content/vllm.log.
"""
import json
import os
import re
import subprocess
import time
import urllib.request

MAX_NUM_SEQS = 3        # runs served at once
MAX_MODEL_LEN = "auto"  # 262144 as on Modal when it fits in this GPU, else the longest that fits
PORT = 8000
MODEL = "Qwen/Qwen3.8-27B-FP8"
WEIGHTS = "/content/models/Qwen3.8-27B-FP8"
VENV = "/content/vllm-env"
LOG = "/content/vllm.log"
ENV = {**os.environ, "PATH": f"{VENV}/bin:/usr/local/cuda/bin:{os.environ['PATH']}"}  # ninja and nvcc for FlashInfer


def run(command):
    print("$", command, flush=True)
    done = subprocess.run(command, shell=True, capture_output=True, text=True, env=ENV)
    if done.returncode:
        print(done.stdout[-3000:], done.stderr[-3000:], sep="\n")
        raise SystemExit(f"FAILED: {command}")


def read(command):
    return subprocess.run(command, shell=True, capture_output=True, text=True, env=ENV).stdout.strip()


def tail(lines):
    with open(LOG, encoding="utf-8", errors="replace") as log:
        return "".join(log.readlines()[-lines:])


# 1. The GPU. vLLM's default build is CUDA 13.0 (driver 580 or newer); otherwise its CUDA 12.9 build.
gpu = read("nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader")
print(gpu)
driver = int(gpu.splitlines()[0].split(",")[-1].split(".")[0])
nvcc = re.search(r"release (\d+)", read("nvcc --version"))
cuda = "cu130" if driver >= 580 and (not nvcc or nvcc.group(1) == "13") else "cu129"

# 2. vLLM 0.31.0 in its own environment (Colab's own packages stay as they are).
if not os.path.exists(f"{VENV}/.installed"):
    run("pip install -q -U uv")
    run(f"uv venv -q --python 3.12 {VENV}")
    wheel = ("vllm==0.31.0" if cuda == "cu130" else "https://github.com/vllm-project/vllm/releases/download/v0.31.0/"
             "vllm-0.31.0+cu129-cp38-abi3-manylinux_2_28_x86_64.whl")
    run(f"uv pip install -q --python {VENV}/bin/python '{wheel}' --torch-backend={cuda}")
    open(f"{VENV}/.installed", "w").close()

# 3. The weights (31 GB, a few minutes; a second run only checks them).
run(f"HF_XET_HIGH_PERFORMANCE=1 {VENV}/bin/hf download {MODEL} --local-dir {WEIGHTS} --quiet")


# 4. The server, with the Modal flags.
def start(kv_cache):
    subprocess.run("pkill -f '[v]llm serve'; pkill -f '[V]LLM::'", shell=True)
    for _ in range(60):  # until an earlier server has freed the GPU
        if int(read("nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits").split()[0]) < 2000:
            break
        time.sleep(2)
    command = [f"{VENV}/bin/vllm", "serve", WEIGHTS, "--served-model-name", "q3.8-27b-fp8",
               "--host", "0.0.0.0", "--port", str(PORT), "--api-key", "unused",
               "--max-model-len", MAX_MODEL_LEN, "--max-num-seqs", str(MAX_NUM_SEQS),
               "--gpu-memory-utilization", "0.95", "--kv-cache-dtype", kv_cache,
               "--enable-chunked-prefill", "--max-num-batched-tokens", "8192",
               "--enable-prefix-caching", "--mamba-cache-mode", "align", "--enable-prompt-tokens-details",
               "--enable-auto-tool-choice", "--tool-call-parser", "qwen3_coder", "--reasoning-parser", "qwen3",
               "--default-chat-template-kwargs", '{"enable_thinking": true, "reasoning_effort": "xhigh"}',
               "--speculative-config", '{"method":"mtp","num_speculative_tokens":2}']
    print(f"starting the server ({kv_cache} KV cache), about 10 minutes", flush=True)
    return subprocess.Popen(command, stdout=open(LOG, "w"), stderr=subprocess.STDOUT, env=ENV, start_new_session=True)


def ready(server):
    call = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/models", headers={"Authorization": "Bearer unused"})
    for second in range(0, 40 * 60, 10):
        if server.poll() is not None:
            return None
        try:
            with urllib.request.urlopen(call, timeout=5) as response:
                return json.load(response)["data"][0]
        except OSError:
            if second % 60 == 0:
                print(f"{second // 60} min:", tail(1).strip()[:160], flush=True)
            time.sleep(10)
    return None


kv_cache = "fp8"
model = ready(start(kv_cache))
if not model:  # A100s have no FP8 hardware: if the FP8 cache fails there, the default one holds half as many tokens
    print(tail(40), "\nThe server did not start with the FP8 KV cache: trying the default (bf16) cache.", flush=True)
    kv_cache = "auto"
    model = ready(start(kv_cache))
if not model:
    print(tail(60))
    raise SystemExit(f"The server did not start; the full log is {LOG}")
print("".join(line for line in open(LOG, encoding="utf-8", errors="replace")
              if "Maximum concurrency" in line or "Auto-fit max_model_len" in line))
print(f"READY: q3.8-27b-fp8 on port {PORT}, context {model['max_model_len']} tokens (Modal: 262144), "
      f"{kv_cache} KV cache, {MAX_NUM_SEQS} runs at a time")

#!/bin/bash
# On a rented GPU machine (vast.ai or Nebius): download Qwen3.8 27B FP8 and serve it with vLLM v0.31.0 on
# 127.0.0.1:18000 with the flags of the 3 Dec Modal server (scripts/modal/vllm_qwen.py): 262,144 context, FP8 KV
# cache, MTP 2, xhigh thinking; tensor parallel over all GPUs when there are several. Only the runs served at once
# depend on the GPU memory: 6 on 80 GB as on Modal, 8 on 94 GB, 12 on 135 GB or more.
# This PC reaches it through an SSH tunnel (localhost:18100). Safe to run again: the download resumes and a running
# server is replaced. Run as root.
#   QWEN_ROOT  folder for the weights and logs (default /workspace)
#   VLLM       "docker" runs the vllm/vllm-openai:v0.31.0 image (Nebius); otherwise the vast.ai image's own vLLM
set -euo pipefail

MODEL=Qwen/Qwen3.8-27B-FP8
ROOT=${QWEN_ROOT:-/workspace}
WEIGHTS=$ROOT/models/Qwen3.8-27B-FP8
LOGS=$ROOT/logs
PORT=18000
IMAGE=vllm/vllm-openai:v0.31.0
mkdir -p "$WEIGHTS" "$LOGS"
exec 9>"$ROOT/serve.lock"
flock 9  # one copy at a time (vast.ai also runs this at each container start)

gpus=$(nvidia-smi -L | wc -l)
[ "$gpus" -ge 1 ] || { echo "no GPU found" >&2; exit 1; }
nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv,noheader

# Runs served at once, by the GPUs' memory together (MiB): what their contexts need together in the KV cache. On 3 Dec
# 6 runs on one 80 GB H100 (room for about 1.3M tokens) held at most 1.1M tokens together; 94 GB has room for about
# 1.7M tokens, 141 GB for about 3M.
runs_at_once() {
    if [ "$1" -ge 135000 ]; then echo 12  # H200 141 GB, B200 180 GB
    elif [ "$1" -ge 90000 ]; then echo 8  # H100 NVL 94 GB, RTX PRO 6000 96 GB
    else echo 6; fi                       # H100 and A100 80 GB, as on Modal
}
memory=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | awk '{total += $1} END {print total}')
seqs=$(runs_at_once "$memory")
echo "serving $seqs runs at a time ($memory MiB of GPU memory)"

if [ "${VLLM:-}" = docker ]; then
    if ! command -v docker >/dev/null; then  # Nebius GPU images have the NVIDIA container toolkit, not Docker
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io
        nvidia-ctk runtime configure --runtime=docker
        systemctl restart docker
    fi
    docker rm -f qwen-vllm >/dev/null 2>&1 || true
    docker pull -q "$IMAGE"
else
    # The vast.ai template's own server, or ours from an earlier start, would hold the GPUs.
    supervisorctl stop vllm ray >/dev/null 2>&1 || true
    for pid in $(ps -eo pid,args | grep -E '[V]LLM|[r]ay::|[v]llm serve' | awk '{print $1}'); do
        kill -9 "$pid" 2>/dev/null || true
    done
fi
sleep 3

# Some hosts cap each connection (about 250 KB/s on a vast.ai host on 4 Nov), so the download opens many.
# Every weight file is checked against the SHA-256 that Hugging Face lists, so a mirror cannot change a byte.
PY=/venv/main/bin/python
[ -x "$PY" ] || PY=python3
command -v aria2c >/dev/null || { apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq aria2; }
start=$(date +%s)
"$PY" - "$MODEL" > "$WEIGHTS.list" <<'LIST'
import json, sys, urllib.request
model = sys.argv[1]
with urllib.request.urlopen(f"https://huggingface.co/api/models/{model}/tree/main?recursive=true", timeout=60) as response:
    files = [item for item in json.load(response) if item["type"] == "file"]
for item in files:
    name = item["path"]
    sources = [f"https://huggingface.co/{model}/resolve/main/{name}"]
    if item.get("lfs"):
        sources += [f"https://hf-mirror.com/{model}/resolve/main/{name}", f"https://www.modelscope.ai/models/{model}/resolve/master/{name}"]
    print("\t".join(sources))
    print(f"  out={name}")
    if item.get("lfs"):
        print(f"  checksum=sha-256={item['lfs']['oid']}")
LIST
aria2c --input-file="$WEIGHTS.list" --dir="$WEIGHTS" --continue=true --auto-file-renaming=false --allow-overwrite=true \
    --max-concurrent-downloads=8 --max-connection-per-server=16 --split=32 --min-split-size=20M --max-tries=0 --retry-wait=5 \
    --timeout=60 --connect-timeout=30 --uri-selector=adaptive --summary-interval=120 --console-log-level=warn --file-allocation=none
echo "download took $(($(date +%s) - start)) s: $(du -sh "$WEIGHTS" | cut -f1)"

# The Modal server's flags, word for word (scripts/modal/vllm_qwen.py COMMAND), with this machine's address and runs
# at once.
ARGS=(--served-model-name q3.8-27b-fp8 --host 127.0.0.1 --port "$PORT"
      --api-key unused
      --max-model-len 262144 --max-num-seqs "$seqs" --gpu-memory-utilization 0.95 --kv-cache-dtype fp8
      --enable-chunked-prefill --max-num-batched-tokens 8192
      --enable-prefix-caching --mamba-cache-mode align --enable-prompt-tokens-details
      --enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser qwen3
      --default-chat-template-kwargs '{"enable_thinking": true, "reasoning_effort": "xhigh"}'
      --speculative-config '{"method":"mtp","num_speculative_tokens":2}')
if [ "$gpus" -gt 1 ]; then
    ARGS+=(--tensor-parallel-size "$gpus")
fi

if [ "${VLLM:-}" = docker ]; then
    # --restart: after a reboot (a Nebius preemptible VM started again) the server comes back by itself.
    docker run -d --name qwen-vllm --restart unless-stopped --gpus all --ipc=host --network host \
        -v "$ROOT/models:$ROOT/models:ro" --entrypoint vllm "$IMAGE" serve "$WEIGHTS" "${ARGS[@]}" >/dev/null
    echo "started the server container on port $PORT"
else
    # 9>&-: the server must not hold this script's lock, or a second run would wait for it forever
    nohup /venv/main/bin/vllm serve "$WEIGHTS" "${ARGS[@]}" >"$LOGS/vllm.log" 2>&1 9>&- &
    server=$!
    echo "started the server on port $PORT, pid $server"
fi

for _ in $(seq 1 480); do
    if curl -fs -H "Authorization: Bearer unused" "127.0.0.1:$PORT/v1/models" | grep -q q3.8-27b-fp8; then
        # A container can lose NVML while the running server keeps its GPUs: report it, do not fail for it.
        nvidia-smi --query-gpu=index,memory.used,memory.total --format=csv,noheader || true
        echo SERVER_READY
        exit 0
    fi
    if [ "${VLLM:-}" = docker ]; then
        if [ "$(docker inspect -f '{{.RestartCount}}' qwen-vllm 2>/dev/null || echo 9)" -gt 0 ]; then
            echo "the server container stopped; log tail:" >&2
            docker logs --tail 40 qwen-vllm >&2 || true
            exit 1
        fi
    elif ! kill -0 "$server" 2>/dev/null; then
        echo "the server stopped; log tail:" >&2
        tail -n 40 "$LOGS/vllm.log" >&2
        exit 1
    fi
    sleep 5
done
echo "the server did not come up in 40 minutes; log tail:" >&2
if [ "${VLLM:-}" = docker ]; then docker logs --tail 40 qwen-vllm >&2 || true; else tail -n 40 "$LOGS/vllm.log" >&2; fi
exit 1

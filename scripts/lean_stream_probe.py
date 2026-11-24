"""Step 0 of the lean pilot: two streamed calls, to settle how the 15k limit counts and what a cut costs.

    uv run python scripts/lean_stream_probe.py --picture path/to/frame.png --env-file .env

Both calls go through the harness's own client (harnesses/lean.py ``ChatClient``) and recorder, pinned
to one OpenRouter upstream (default Chutes) with no fallbacks:

1. **cut**: long thinking asked for, ``max_tokens`` 3,000, and the client cuts the stream after
   ``--limit`` thinking chunks, as the 15k limit does. OpenRouter's generation record
   (``GET /api/v1/generation?id=...``, no model call) then says what was billed for the cut call.
2. **picture**: the same question with the board picture attached, ``max_tokens`` = ``--limit``, so
   the server itself ends the reply and reports ``reasoning_tokens``: compared with the thinking chunks
   and characters received. Its prompt tokens, against call 1's, show the picture was taken.

The summary is printed and saved as ``probe.json`` in ``--output-dir`` (calls in ``calls/``).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harnesses.lean import ChatClient, data_url, server_thinking  # noqa: E402
from harnesses.model_provider import api_key  # noqa: E402
from harnesses.recorder import CallRecorder  # noqa: E402

QUESTION = ("Describe what you see in the attached picture, if there is one. Then list every prime number between "
            "1 and 500 and say how many there are. Check each candidate carefully in your head before answering.")


def generation(key: str, generation_id: str, attempts: int = 8) -> dict:
    """OpenRouter's record of one generation (tokens and cost billed); waits until it is available."""
    request = urllib.request.Request(f"https://openrouter.ai/api/v1/generation?id={generation_id}",
                                     headers={"Authorization": f"Bearer {key}"})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8")).get("data") or {}
        except Exception as exc:  # not ready yet (404) or a hiccup
            last = f"{type(exc).__name__}: {exc}"
            time.sleep(3 + 2 * attempt)
    return {"error": last}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default="qwen/qwen3.8-27b")
    parser.add_argument("--provider", default="chutes")
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--picture", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=300)
    parser.add_argument("--output-dir", type=Path, default=Path("output/lean-probe/stream"))
    args = parser.parse_args()
    key = api_key("openrouter", env_file=args.env_file)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    recorder = CallRecorder(args.output_dir / "calls", turn=lambda: 0, session=lambda: "lean-stream-probe")
    base = recorder.start()
    recorder.upstream = "https://openrouter.ai"
    client = ChatClient(base + "/api/v1/chat/completions", key, args.model, provider="openrouter", pin=args.provider)
    rows = []
    try:
        # 1. cut by the client after --limit thinking chunks
        body = client.body([{"role": "user", "content": QUESTION}], thinking=True, budget=None, max_tokens=3000,
                           effort="xhigh", temperature=None)
        started = time.monotonic()
        cut = client.call(body, cut_chunks=args.limit)
        seconds = round(time.monotonic() - started, 2)
        billed = generation(key, cut["id"]) if cut["id"] else {"error": "no generation id in the stream"}
        rows.append({"call": "cut", "max_tokens": 3000, "cut": cut["cut"], "thinking_chunks": cut["chunks"],
                     "thinking_chars": cut["chars"], "provider": cut["provider"], "id": cut["id"], "seconds": seconds,
                     "usage_in_stream": cut["usage"], "billed": {k: billed.get(k) for k in (
                         "provider_name", "tokens_prompt", "tokens_completion", "native_tokens_prompt",
                         "native_tokens_completion", "native_tokens_reasoning", "total_cost", "finish_reason",
                         "native_finish_reason", "cancelled", "generation_time", "error") if k in billed}})
        print(json.dumps(rows[-1]), flush=True)
        # 2. picture attached; the server ends the reply at --limit tokens and counts them
        content = [{"type": "text", "text": QUESTION}, {"type": "image_url", "image_url": {"url": data_url(args.picture)}}]
        body = client.body([{"role": "user", "content": content}], thinking=True, budget=None, max_tokens=args.limit,
                           effort="xhigh", temperature=None)
        full = client.call(body)
        counted = server_thinking(full)
        billed = generation(key, full["id"]) if full["id"] else {}
        rows.append({"call": "picture", "max_tokens": args.limit, "finish": full["finish"], "cut": full["cut"],
                     "thinking_chunks": full["chunks"], "thinking_chars": full["chars"],
                     "server_reasoning_tokens": counted,
                     "chunks_vs_tokens": round(full["chunks"] / counted, 4) if counted else None,
                     "chars_per_token": round(full["chars"] / counted, 3) if counted else None,
                     "prompt_tokens": (full["usage"] or {}).get("prompt_tokens"),
                     "completion_tokens": (full["usage"] or {}).get("completion_tokens"),
                     "cost": (full["usage"] or {}).get("cost"), "provider": full["provider"],
                     "thinking_start": full["thinking"][:600],
                     "billed_total_cost": billed.get("total_cost")})
        print(json.dumps(rows[-1]), flush=True)
    finally:
        recorder.stop()
        (args.output_dir / "probe.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

"""Does a model server honour a per-request thinking cap? A few small calls, each recorded.

    uv run python scripts/lean_cap_probe.py --model openrouter/qwen/qwen3.8-27b --provider chutes --env-file .env
    uv run python scripts/lean_cap_probe.py --model vast/<served-name>     # VAST_LLM_BASE_URL

Probes (``--probes`` picks some): ``reasoning_max_tokens`` (OpenRouter ``reasoning.max_tokens``),
``thinking_token_budget`` (the vLLM field, top level of the body), ``thinking_off`` (thinking
disabled), ``forcing`` (output limit = the cap, then a thinking-off answer: budget forcing). Each call
asks for long thinking with a small cap (``--cap``) and a bounded output limit, so an ignored cap
costs little. Calls go through the harness recorder into ``--output-dir/calls``; the summary (thinking
tokens, finish reason, upstream, usage, cost per call) is printed and saved as ``probe.json``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harnesses.lean import FORCED_NOTE, ChatClient, thinking_tokens  # noqa: E402
from harnesses.model_provider import API_PROVIDERS, VAST_BASE_URL, api_key, resolve_model  # noqa: E402
from harnesses.recorder import CallRecorder  # noqa: E402

QUESTION = ("List every prime number between 1 and 500, then say how many there are. Check each candidate "
            "carefully in your head before answering. Answer with the count on the last line.")
PROBES = ("reasoning_max_tokens", "thinking_token_budget", "thinking_off", "forcing")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True)
    parser.add_argument("--provider", default="", help="OpenRouter upstream to pin (no fallbacks)")
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--cap", type=int, default=300)
    parser.add_argument("--max-tokens", type=int, default=3000, help="output limit of the capped calls")
    parser.add_argument("--probes", default=",".join(PROBES))
    parser.add_argument("--output-dir", type=Path, default=Path("output/lean-probe"))
    args = parser.parse_args()
    provider, native = resolve_model(args.model)
    if provider == "vast":
        endpoint, key = (os.environ.get("VAST_LLM_BASE_URL") or VAST_BASE_URL).rstrip("/"), os.environ.get("VAST_LLM_API_KEY", "")
    else:
        endpoint, key = API_PROVIDERS[provider]["origin"] + "/api/v1", api_key(provider, env_file=args.env_file)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    recorder = CallRecorder(args.output_dir / "calls", turn=lambda: 0, session=lambda: "lean-cap-probe")
    base = recorder.start()
    recorder.upstream = endpoint.rsplit("/api/v1", 1)[0] if provider != "vast" else endpoint.split("/v1")[0]
    path = "/api/v1/chat/completions" if provider != "vast" else "/v1/chat/completions"
    client = ChatClient(base + path, key, native, provider=provider, pin=args.provider)
    messages = [{"role": "user", "content": QUESTION}]
    results = []

    def call(name: str, body: dict) -> dict:
        reply = client.call(body)
        tokens, estimated = thinking_tokens(reply)
        usage = reply["usage"]
        row = {"probe": name, "max_tokens": body.get("max_tokens"), "reasoning": body.get("reasoning"),
               "thinking_token_budget": body.get("thinking_token_budget"),
               "chat_template_kwargs": body.get("chat_template_kwargs"), "finish": reply["finish"],
               "thinking_tokens": tokens, "estimated": estimated, "thinking_chars": len(reply["thinking"]),
               "answer_chars": len(reply["text"]), "answer_tail": reply["text"][-120:], "provider": reply["provider"],
               "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
               "cost_usd": usage.get("cost")}
        results.append(row)
        print(json.dumps(row), flush=True)
        return reply

    try:
        for name in args.probes.split(","):
            if name == "reasoning_max_tokens":
                call(name, client.body(messages, thinking=True, budget=args.cap, max_tokens=args.max_tokens,
                                       effort="", temperature=None))
            elif name == "thinking_token_budget":
                body = client.body(messages, thinking=True, budget=None, max_tokens=args.max_tokens, effort="",
                                   temperature=None)
                body["thinking_token_budget"] = args.cap
                call(name, body)
            elif name == "thinking_off":
                call(name, client.body(messages, thinking=False, budget=None, max_tokens=args.max_tokens, effort="",
                                       temperature=None))
            elif name == "forcing":
                first = call(name + ":cut", client.body(messages, thinking=True, budget=None, max_tokens=args.cap,
                                                        effort="", temperature=None))
                if first["finish"] == "length":
                    note = FORCED_NOTE.format(cap=args.cap, thinking=first["thinking"])
                    call(name + ":answer", client.body([{"role": "user", "content": QUESTION + note}], thinking=False,
                                                       budget=None, max_tokens=args.max_tokens, effort="",
                                                       temperature=None))
    finally:
        recorder.stop()
        (args.output_dir / "probe.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    cost = sum(float(row["cost_usd"] or 0) for row in results)
    print(f"calls={len(results)} cost_usd={cost:.6f} "
          f"completion_tokens={sum(int(row['completion_tokens'] or 0) for row in results)}")


if __name__ == "__main__":
    main()

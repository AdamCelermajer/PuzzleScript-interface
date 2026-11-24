"""A fake OpenAI-compatible model server that answers with scripted replies (no model, no cost).

    python -m frameworks.lean.tests.fake_model --port 18900 --script replies.json

Each scripted reply is {"thinking": str, "text": str, "finish": "stop"|"length", "reasoning_tokens": int,
"provider": str}; they are served in order (the last one repeats). Every request body is kept in
``requests`` (and appended to --log), so a test can check what the harness sent. Point the lean
harness at it with ``VAST_LLM_BASE_URL=http://127.0.0.1:<port>/v1`` and model ``vast/fake``.
"""
from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class FakeModel:
    def __init__(self, replies: list[dict], port: int = 0, log: Path | None = None) -> None:
        self.replies, self.requests, self.log = list(replies), [], log
        self.served = 0
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                answer = json.dumps(model.answer(body)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"

    def answer(self, body: dict) -> dict:
        self.requests.append(body)
        if self.log is not None:
            with self.log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(body) + "\n")
        reply = self.replies[min(self.served, len(self.replies) - 1)]
        self.served += 1
        thinking = reply.get("thinking", "")
        text = reply.get("text", "")
        reasoning = int(reply.get("reasoning_tokens", len(thinking) // 3))
        data = {"id": f"fake-{self.served}", "object": "chat.completion", "model": body.get("model"),
                "choices": [{"index": 0, "finish_reason": reply.get("finish", "stop"),
                             "message": {"role": "assistant", "content": text, "reasoning": thinking}}],
                "usage": {"prompt_tokens": sum(len(str(m.get("content", ""))) for m in body.get("messages", [])) // 4,
                          "completion_tokens": reasoning + len(text) // 4,
                          "completion_tokens_details": {"reasoning_tokens": reasoning}}}
        if reply.get("provider"):
            data["provider"] = reply["provider"]
        return data

    def start(self) -> "FakeModel":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=18900)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--log", type=Path, default=None)
    args = parser.parse_args()
    model = FakeModel(json.loads(args.script.read_text(encoding="utf-8")), args.port, args.log)
    if args.host != "127.0.0.1":
        model.server.server_close()
        model.server = ThreadingHTTPServer((args.host, args.port), model.server.RequestHandlerClass)
    print(f"fake model on {args.host}:{args.port}", flush=True)
    model.server.serve_forever()


if __name__ == "__main__":
    main()

"""A fake OpenAI-compatible model server that answers with scripted replies (no model, no cost).

    python -m frameworks.lean.tests.fake_model --port 18900 --script replies.json

Each scripted reply is {"thinking": str, "text": str, "finish": "stop"|"length", "reasoning_tokens": int,
"provider": str, "chunks": int, "pause": float}; they are served in order (the last one repeats). A
request with ``"stream": true`` gets server-sent events, as OpenRouter and vLLM send them: the thinking
in ``chunks`` pieces (default: one per reasoning token), then the answer, the finish reason and a last
chunk with the usage. ``pause`` sleeps that long after every 20 chunks, so a client that hangs up can be
caught. Every request body is kept in ``requests`` (and appended to --log), and every streamed reply in
``streams``: chunks planned, chunks sent, and the time the client hung up (None if it never did). Point
the lean harness at it with ``VAST_LLM_BASE_URL=http://127.0.0.1:<port>/v1`` and model ``vast/fake``.
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def pieces(text: str, count: int) -> list[str]:
    """``text`` split into ``count`` pieces of about the same length (filler when the text is short)."""
    if count <= 0:
        return [text] if text else []
    if len(text) < count:
        return list(text) + ["t "] * (count - len(text))
    size, extra = divmod(len(text), count)
    out, start = [], 0
    for index in range(count):
        end = start + size + (1 if index < extra else 0)
        out.append(text[start:end])
        start = end
    return out


class FakeModel:
    def __init__(self, replies: list[dict], port: int = 0, log: Path | None = None) -> None:
        self.replies, self.requests, self.log = list(replies), [], log
        self.streams: list[dict] = []
        self.generation: dict = {}  # served on GET (the generation record)
        self.served = 0
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:  # /models (vLLM's model list), or OpenRouter's generation record
                if self.path.rstrip("/").endswith("/models"):
                    data = [{"id": "fake", "object": "model", "root": "fake", "max_model_len": 262_144}]
                else:
                    data = model.generation
                answer = json.dumps({"data": data}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                reply = model.next(body)
                if body.get("stream"):
                    model.stream(self, body, reply)
                    return
                answer = json.dumps(model.answer(body, reply)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"

    def next(self, body: dict) -> dict:
        self.requests.append(body)
        if self.log is not None:
            with self.log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(body) + "\n")
        reply = self.replies[min(self.served, len(self.replies) - 1)]
        self.served += 1
        return reply

    @staticmethod
    def usage(body: dict, reply: dict) -> dict:
        thinking, text = reply.get("thinking", ""), reply.get("text", "")
        reasoning = int(reply.get("reasoning_tokens", len(thinking) // 3))
        prompt = 0
        for message in body.get("messages", []):
            content = message.get("content", "")
            prompt += len(json.dumps(content)) // 4 if isinstance(content, list) else len(str(content)) // 4
        return {"prompt_tokens": prompt, "completion_tokens": reasoning + len(text) // 4,
                "completion_tokens_details": {"reasoning_tokens": reasoning}}

    def answer(self, body: dict, reply: dict) -> dict:
        data = {"id": f"fake-{self.served}", "object": "chat.completion", "model": body.get("model"),
                "choices": [{"index": 0, "finish_reason": reply.get("finish", "stop"),
                             "message": {"role": "assistant", "content": reply.get("text", ""),
                                         "reasoning": reply.get("thinking", "")}}],
                "usage": self.usage(body, reply)}
        if reply.get("provider"):
            data["provider"] = reply["provider"]
        return data

    def stream(self, handler: BaseHTTPRequestHandler, body: dict, reply: dict) -> None:
        thinking, text = reply.get("thinking", ""), reply.get("text", "")
        count = int(reply.get("chunks", reply.get("reasoning_tokens", len(thinking.split())) or 0))
        parts = pieces(thinking, count) if (thinking or count) else []
        record = {"planned": len(parts), "sent": 0, "hung_up": None, "started": time.monotonic()}
        self.streams.append(record)
        base = {"id": f"gen-fake-{self.served}", "object": "chat.completion.chunk", "model": body.get("model")}
        if reply.get("provider"):
            base["provider"] = reply["provider"]

        def send(payload: dict | str) -> bool:
            line = "data: " + (payload if isinstance(payload, str) else json.dumps({**base, **payload})) + "\n\n"
            try:
                handler.wfile.write(line.encode("utf-8"))
                handler.wfile.flush()
                return True
            except OSError:
                record["hung_up"] = time.monotonic()
                return False

        try:
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
        except OSError:
            return
        pause = float(reply.get("pause", 0.001))
        for index, part in enumerate(parts):
            if not send({"choices": [{"index": 0, "delta": {"role": "assistant", "content": "", "reasoning": part}}]}):
                return
            record["sent"] += 1
            if pause and index % 20 == 19:
                time.sleep(pause)
        for start in range(0, len(text), 40):
            if not send({"choices": [{"index": 0, "delta": {"content": text[start:start + 40]}}]}):
                return
        if not send({"choices": [{"index": 0, "delta": {}, "finish_reason": reply.get("finish", "stop")}]}):
            return
        if not send({"choices": [], "usage": self.usage(body, reply)}):
            return
        send("[DONE]")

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

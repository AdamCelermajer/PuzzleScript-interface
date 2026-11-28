"""A small MCP client over stdio: start a server program, then talk JSON-RPC to it line by line."""
import json
import queue
import subprocess
import threading

PROTOCOL = "2025-06-18"


class McpError(RuntimeError):
    pass


class McpClient:
    def __init__(self, command: list[str], *, env: dict | None = None, cwd: str | None = None,
                 timeout: float = 60) -> None:
        self.timeout = timeout
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env=env, cwd=cwd)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.next_id = 0
        info = self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                           "clientInfo": {"name": "my_agent", "version": "0.1"}})
        self.capabilities = info.get("capabilities") or {}
        self.instructions = info.get("instructions") or ""
        self.server = info.get("serverInfo") or {}
        self.notify("notifications/initialized")

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in iter(self.process.stdout.readline, b""):
            self.lines.put(line)
        self.lines.put(None)

    def _send(self, message: dict) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        self.process.stdin.flush()

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        wanted = self.next_id
        self._send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": params or {}})
        while True:
            try:
                line = self.lines.get(timeout=self.timeout)
            except queue.Empty:
                raise McpError(f"{method}: no answer in {self.timeout} s") from None
            if line is None:
                raise McpError(f"{method}: server exited")
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("id") == wanted and "method" not in message:
                if "error" in message:
                    raise McpError(f"{method}: {message['error']}")
                return message.get("result") or {}
            if "method" in message and "id" in message:  # a request from the server: we support none
                self._send({"jsonrpc": "2.0", "id": message["id"],
                            "error": {"code": -32601, "message": "method not supported"}})

    def _list(self, method: str, key: str, capability: str) -> list[dict]:
        if capability not in self.capabilities:
            return []
        found, cursor = [], None
        while True:
            result = self.request(method, {"cursor": cursor} if cursor else {})
            found += result.get(key) or []
            cursor = result.get("nextCursor")
            if not cursor:
                return found

    def tools(self) -> list[dict]:
        return self._list("tools/list", "tools", "tools")

    def prompts(self) -> list[dict]:
        return self._list("prompts/list", "prompts", "prompts")

    def resources(self) -> list[dict]:
        return self._list("resources/list", "resources", "resources")

    def call_tool(self, name: str, arguments: dict) -> dict:
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def get_prompt(self, name: str, arguments: dict | None = None) -> dict:
        return self.request("prompts/get", {"name": name, "arguments": arguments or {}})

    def read_resource(self, uri: str) -> dict:
        return self.request("resources/read", {"uri": uri})

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()

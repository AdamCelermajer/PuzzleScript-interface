"""Cheap protections that keep the browser flow (no login).

Every request names a trusted `Host`: localhost/127.0.0.1/::1, this machine's name, a Tailscale
address (100.64.0.0/10, fd7a:115c:a1e0::/48), or a host in WORKBENCH_ALLOWED_HOSTS (comma-separated;
the first label of a listed name, its MagicDNS short name, counts too; without it the name
`tailscale status` reports for this machine is asked, again a minute later if Tailscale was down).
The API listens on 127.0.0.1 and the Vite proxy (changeOrigin) always sends `Host: 127.0.0.1:<port>`,
so this refuses browser pages that reach the API port through DNS rebinding. It does not contain an
agent container: one can reach host.docker.internal:8010 and send any Host and no Origin, so its
requests pass unless WORKBENCH_TOKEN is set (and then only its reads).

Every POST/PUT/PATCH/DELETE passes three more checks (GET, HEAD and OPTIONS pass):

- `Sec-Fetch-Site: cross-site` is refused: a page on another site is posting.
- An `Origin` header must name a trusted host (the same list). The port is ignored: Tailscale serve
  and the Vite proxy put the SPA on other ports than the API. Origin, not Host, is what tells the
  browser page apart behind the proxy. Requests without Origin (curl, scripts) pass.
- A request with a body must be `application/json`; the paper upload takes `application/pdf` or
  `application/octet-stream`. A cross-site page cannot send JSON without a CORS preflight, which
  this API never answers.

If WORKBENCH_TOKEN is set, every state-changing request must also carry it in `X-Workbench-Token`
(off by default: the SPA does not send it yet).
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import socket
import subprocess
import threading
import time
from functools import lru_cache
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
TAILSCALE_NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
UPLOAD_PATH = "/api/workbench/paper-investigation/papers/upload"
UPLOAD_TYPES = {"application/pdf", "application/octet-stream"}
TAILSCALE_RETRY_SECONDS = 60


def _host_name(value: str) -> str:
    """`https://name:5173`, `name:5173` or `name` -> `name` (lower case, no brackets); '' for a value
    holding several names (`127.0.0.1:8010, evil.example`) or whitespace."""
    value = value.strip()
    if not value or "," in value or any(c.isspace() for c in value):
        return ""
    try:
        return (urlsplit(value if "//" in value else "//" + value).hostname or "").lower().rstrip(".")
    except ValueError:  # e.g. an unbalanced IPv6 bracket
        return ""


@lru_cache(maxsize=8)
def _configured(names: str) -> frozenset[str]:
    hosts = set(LOCAL_HOSTS)
    machine = socket.gethostname().lower()
    hosts |= {machine, machine.split(".")[0]}
    for item in names.split(","):
        name = _host_name(item)
        if name:
            hosts |= {name, name.split(".")[0]}
    hosts.discard("")
    return frozenset(hosts)


_tailscale: dict = {}  # {"names": frozenset, "at": monotonic time of the last attempt}
_tailscale_lock = threading.Lock()


def _ask_tailscale() -> frozenset[str]:
    try:
        listing = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name = str((json.loads(listing.stdout).get("Self") or {}).get("DNSName") or "").lower().rstrip(".")
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        return frozenset()
    return frozenset({name, name.split(".")[0]} - {""})


def _tailscale_names() -> frozenset[str]:
    """This machine's Tailscale DNS name and its short name, for an API started without
    WORKBENCH_ALLOWED_HOSTS (start-workbench.ps1 normally passes it). A found name is kept; a failed
    lookup (Tailscale down) is retried after TAILSCALE_RETRY_SECONDS."""
    with _tailscale_lock:
        names, at = _tailscale.get("names"), _tailscale.get("at", 0.0)
        if names or (names is not None and time.monotonic() - at < TAILSCALE_RETRY_SECONDS):
            return names
        names = _ask_tailscale()
        _tailscale.update(names=names, at=time.monotonic())
        return names


def trusted_host(name: str) -> bool:
    if not name:
        return False
    if name in _configured(os.environ.get("WORKBENCH_ALLOWED_HOSTS", "")):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return name in _tailscale_names()
    return address.is_loopback or any(address in network for network in TAILSCALE_NETWORKS)


def refusal(method: str, path: str, headers: dict[str, str]) -> tuple[int, str] | None:
    """(status, reason) when a request must be refused, else None."""
    host = headers.get("host")
    if host is not None and not trusted_host(_host_name(host)):
        return 403, (f"The workbench API does not answer requests for {host}; "
                     "add the host name to WORKBENCH_ALLOWED_HOSTS")
    if method.upper() in SAFE_METHODS:
        return None
    token = os.environ.get("WORKBENCH_TOKEN", "")
    if token and not hmac.compare_digest(headers.get("x-workbench-token", "").encode(), token.encode()):
        return 401, "This workbench needs its X-Workbench-Token header for changes"
    if headers.get("sec-fetch-site", "").lower() == "cross-site":
        return 403, "Cross-site requests cannot change the workbench"
    origin = headers.get("origin")
    if origin is not None and not trusted_host(_host_name(origin) if origin != "null" else ""):
        return 403, (f"Requests from {origin} cannot change the workbench; "
                     "add its host name to WORKBENCH_ALLOWED_HOSTS")
    has_body = headers.get("content-length", "0").strip() not in {"", "0"} or "transfer-encoding" in headers
    if has_body and method.upper() in {"POST", "PUT", "PATCH"}:
        kind = headers.get("content-type", "").split(";")[0].strip().lower()
        allowed = UPLOAD_TYPES if path == UPLOAD_PATH else {"application/json"}
        if kind not in allowed:
            return 415, f"Send the body as {' or '.join(sorted(allowed))}"
    return None


class OriginGuard:
    """ASGI middleware applying `refusal` to every HTTP request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope["headers"]}
            # In a worker thread: an unknown name may ask `tailscale status` (up to 5 s).
            refused = await run_in_threadpool(refusal, scope["method"], scope["path"], headers)
            if refused:
                await JSONResponse({"detail": refused[1]}, status_code=refused[0])(scope, receive, send)
                return
        await self.app(scope, receive, send)

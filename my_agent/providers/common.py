"""What every provider shares: one POST with retries, errors, images as data URLs."""
import base64
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

TRANSIENT = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}


class ProviderError(RuntimeError):
    """A failure that retrying will not fix (bad key, bad request, out of credits)."""


class AuthExpired(ProviderError):
    """HTTP 401: the token is no longer valid."""


def post(url: str, body: dict, headers: dict, *, timeout: float = 600, attempts: int = 6) -> bytes:
    """POST ``body`` as JSON and return the reply bytes; retry temporary failures."""
    payload = json.dumps(body).encode("utf-8")
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(url, data=payload, method="POST",
                                         headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            if exc.code == 401:
                raise AuthExpired(f"HTTP 401: {detail}") from None
            if exc.code not in TRANSIENT or attempt == attempts:
                raise ProviderError(f"HTTP {exc.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            if attempt == attempts:
                raise ProviderError(f"{type(exc).__name__}: {exc}") from None
        time.sleep(min(60, 2 ** attempt))
    raise ProviderError("no attempts made")


def data_url(path: str | Path) -> str:
    return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode("ascii")

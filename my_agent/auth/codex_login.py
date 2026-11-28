"""Codex OAuth: browser login (PKCE, local callback on port 1455, as the Codex CLI does), token
refresh, and a one-time import of an existing Codex CLI login."""
import base64
import hashlib
import http.server
import json
import secrets
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

ISSUER = "https://auth.openai.com"
TOKEN_URL = ISSUER + "/oauth/token"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"  # the Codex CLI's public OAuth client id
PORT = 1455
REDIRECT = f"http://localhost:{PORT}/auth/callback"


def claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def entry_from(tokens: dict) -> dict:
    """A bank entry from the token endpoint's answer (or a Codex auth.json "tokens" object)."""
    access, id_token = tokens["access_token"], tokens.get("id_token", "")
    account = tokens.get("account_id", "")
    if not account and id_token:
        account = (claims(id_token).get("https://api.openai.com/auth") or {}).get("chatgpt_account_id", "")
    return {"type": "oauth", "access": access, "refresh": tokens["refresh_token"], "id_token": id_token,
            "account_id": account, "expires": int(claims(access).get("exp", 0))}


def expires_soon(entry: dict, seconds: float = 300) -> bool:
    return entry.get("expires", 0) - time.time() < seconds


def refresh(entry: dict) -> dict:
    body = json.dumps({"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": entry["refresh"],
                       "scope": "openid profile email"}).encode("utf-8")
    request = urllib.request.Request(TOKEN_URL, data=body, method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        tokens = json.loads(response.read())
    tokens.setdefault("refresh_token", entry["refresh"])
    tokens.setdefault("id_token", entry.get("id_token", ""))
    tokens.setdefault("account_id", entry.get("account_id", ""))
    return entry_from(tokens)


def import_codex_cli(path: Path | None = None) -> dict:
    path = path or Path.home() / ".codex" / "auth.json"
    tokens = json.loads(path.read_text(encoding="utf-8")).get("tokens") or {}
    if not tokens.get("refresh_token"):
        raise ValueError(f"{path} holds no ChatGPT login (run `codex login` first)")
    return entry_from(tokens)


def browser_login(timeout: float = 300) -> dict:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    url = ISSUER + "/oauth/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT,
        "scope": "openid profile email offline_access", "code_challenge": challenge,
        "code_challenge_method": "S256", "id_token_add_organizations": "true",
        "codex_cli_simplified_flow": "true", "state": state})
    received: dict = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if urllib.parse.urlsplit(self.path).path == "/auth/callback":
                received.update({key: values[0] for key, values in query.items()})
            ok = received.get("state") == state and "code" in received
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Login done, you can close this tab." if ok else b"Login failed.")

        def log_message(self, *args) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", PORT), Callback)
    server.timeout = 5
    print(f"Opening the ChatGPT login in your browser. If it does not open, visit:\n{url}\n", flush=True)
    webbrowser.open(url)
    deadline = time.monotonic() + timeout
    try:
        while "code" not in received and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if received.get("state") != state or "code" not in received:
        raise RuntimeError(f"login did not complete: {received.get('error_description') or received.get('error') or 'timed out'}")
    form = urllib.parse.urlencode({"grant_type": "authorization_code", "code": received["code"],
                                   "redirect_uri": REDIRECT, "client_id": CLIENT_ID,
                                   "code_verifier": verifier}).encode("utf-8")
    request = urllib.request.Request(TOKEN_URL, data=form, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return entry_from(json.loads(response.read()))

"""Single-user ChatGPT plan authorization for the local CLI (macOS/Linux)."""

import base64
import fcntl
import hashlib
import json
import os
import secrets
import tempfile
import time
import uuid
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx2 as httpx
import jwt

from clanker_on_call.config import get_setting

ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"
DIRECT = "chatgpt.tokens.use.direct"
USAGE = "Using ChatGPT plan · https://chatgpt.com/settings/usage"


class AuthError(Exception):
    """Only static, safe messages may reach the terminal."""


def path():
    return Path(get_setting("CLANKER_AUTH_DIR", "~/.clanker-on-call")).expanduser() / "session.json"


def read():
    file = path()
    if not file.exists():
        return {}
    if file.stat().st_mode & 0o077:
        raise AuthError("Session file must be private (chmod 600).")
    return json.loads(file.read_text())


def save(record):
    file = path()
    with tempfile.NamedTemporaryFile(dir=file.parent, delete=False, mode="w") as tmp:
        json.dump(record, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, file)


@contextmanager
def session():
    directory = path().parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_mode & 0o077:
        raise AuthError("Use a dedicated private CLANKER_AUTH_DIR (mode 700).")
    with (directory / "lock").open("a") as lock, httpx.Client(timeout=15) as client:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield read(), client


def callback(target, state):
    url = urlsplit(target)
    pairs = parse_qsl(url.query, keep_blank_values=True, max_num_fields=20)
    args = dict(pairs)
    if (url.path != "/auth/callback" or url.netloc or len(args) != len(pairs)
            or not secrets.compare_digest(args.get("state", "").encode(), state.encode())):
        return None
    return args


def authorize(record, verifier, nonce):
    state = secrets.token_urlsafe()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = None

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *args):
            pass  # Request targets contain authorization codes.

        def do_GET(self):
            nonlocal result
            if self.headers.get("Host") == host:
                try:
                    result = callback(self.path, state)
                except ValueError:
                    pass
            self.send_response(200 if result else 400)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b"Return to Clanker on Call." if result else b"Invalid callback")

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        redirect = f"http://{host}/auth/callback"
        params = dict(client_id=record.get("client_id", "dynamic_agent_client"),
                      ext_agent_host_id=record["host"], redirect_uri=redirect,
                      response_type="code", state=state, nonce=nonce, resource=API,
                      scope=f"openid profile email offline_access resource.invoke {DIRECT}",
                      code_challenge=challenge, code_challenge_method="S256")
        if "client_id" not in record:
            params["agent_name_hint"] = "Clanker on Call"
        print("Sign in with ChatGPT in your local browser to allow Clanker to use your plan.")
        if not webbrowser.open(ISSUER + "/api/accounts/authorize?" + urlencode(params)):
            raise AuthError("Could not open a local browser.")
        server.timeout = 1
        end = time.monotonic() + 600
        while result is None and time.monotonic() < end:
            server.handle_request()
    if not result or result.get("error") or not result.get("code"):
        raise AuthError("Sign-in cancelled, denied or timed out.")
    issued = result.get("client_id", record.get("client_id"))
    if not issued or issued == "dynamic_agent_client" or issued != record.get("client_id", issued):
        raise AuthError("Invalid client registration.")
    return issued, result["code"], redirect


def exchange(client, record, **grant):
    response = client.post(ISSUER + "/api/accounts/oauth/token",
                           data=dict(client_id=record["client_id"], resource=API, **grant))
    if response.status_code != 200:
        raise AuthError(f"Token exchange failed (HTTP {response.status_code}). Run auth login.")
    tokens = response.json()
    scope = tokens.get("scope", record.get("scope", "") if "refresh_token" in grant else "")
    if DIRECT not in scope.split() or not tokens["refresh_token"] or not tokens["access_token"]:
        raise AuthError("ChatGPT plan access was not granted.")
    record.update(access=tokens["access_token"], refresh=tokens["refresh_token"],
                  expires=time.time() + int(tokens["expires_in"]), scope=scope)
    return tokens.get("id_token")


def sign_in(record: dict, client: httpx.Client) -> None:
    """Authenticate in memory. The caller controls where to persist the session."""
    verifier, nonce = secrets.token_urlsafe(48), secrets.token_urlsafe()
    issued, code, redirect = authorize(record, verifier, nonce)
    record["client_id"] = issued
    token = exchange(client, record, grant_type="authorization_code", code=code,
                     code_verifier=verifier, redirect_uri=redirect)
    keys = client.get(ISSUER + "/.well-known/jwks.json").raise_for_status().json()
    kid = jwt.get_unverified_header(token)["kid"]
    key = jwt.PyJWKSet.from_dict(keys)[kid].key
    claims = jwt.decode(token, key, algorithms=["RS256"], issuer=ISSUER, audience=issued,
                        options={"require": ["exp", "sub", "nonce", "iat"]})
    if (claims["nonce"] != nonce or claims.get("azp", issued) != issued
            or claims["sub"] != record.get("sub", claims["sub"])):
        raise AuthError("Identity mismatch. Sign out before changing accounts.")
    record["sub"] = claims["sub"]


def login():
    with session() as (record, client):
        if not record:
            record["host"] = "urn:uuid:" + str(uuid.uuid4())
            save(record)
        sign_in(record, client)
        save(record)
    print("Signed in.", USAGE)


def access_token():
    with session() as (record, client):
        if not record.get("refresh") or DIRECT not in record.get("scope", "").split():
            raise AuthError("Run auth login first.")
        if record["expires"] <= time.time() + 60:
            exchange(client, record, grant_type="refresh_token", refresh_token=record["refresh"])
            save(record)
        return record["access"]


def logout():
    with session() as (record, client):
        if not record.get("refresh"):
            return
        try:
            metadata = client.get(ISSUER + "/.well-known/openid-configuration").raise_for_status().json()
            endpoint = metadata["revocation_endpoint"]
            if not endpoint.startswith(ISSUER + "/"):
                raise ValueError
            for attempt in range(2):
                try:
                    response = client.post(endpoint, data=dict(token=record["refresh"],
                        token_type_hint="refresh_token", client_id=record["client_id"]))
                    if response.status_code == 200:
                        print("Signed out.")
                        return
                    if response.status_code < 500:
                        break
                except httpx.HTTPError:
                    pass
                if not attempt:
                    time.sleep(1)
        except (httpx.HTTPError, KeyError, ValueError):
            pass
        finally:
            save({key: record[key] for key in ("host", "client_id")})
        raise AuthError("Signed out locally. Remote revocation unconfirmed. Disconnect in ChatGPT Settings.")


def status():
    record = read()
    if not record.get("refresh") or DIRECT not in record.get("scope", "").split():
        return False, "Run auth login"
    state = "Refresh pending" if record["expires"] <= time.time() + 60 else "Session saved"
    return True, f"{state} (local check only). {USAGE}"


def command(action):
    if action == "login":
        login()
    elif action == "logout":
        logout()
    elif action == "status":
        ok, message = status()
        print(message)
        return int(not ok)
    elif action == "list":
        token = access_token()
        print(USAGE)
        response = httpx.get(API + "/models", headers={"Authorization": "Bearer " + token}, timeout=15)
        for model in response.raise_for_status().json()["models"]:
            if model.get("visibility") == "list":
                print(model["slug"], model["display_name"])
    return 0

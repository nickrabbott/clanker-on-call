"""npm_get against a local HTTP server that answers like Nginx Proxy Manager."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services import npm_reads
from clanker_on_call.services.nginx import NPM_READS, NpmReader
from clanker_on_call.tools.nginx import NpmGetArguments, NpmGetTool

PASSWORD = "npm-password-123"


class Npm(BaseHTTPRequestHandler):
    requests: list = []
    tokens = iter(())

    def log_message(self, format, *args):
        """Keep test output quiet."""

    def reply(self, body, code=200, kind="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        Npm.requests.append(("POST", self.path, body, None))
        if self.path == "/api/tokens" and body == {"identity": "agent@example.invalid", "secret": PASSWORD}:
            return self.reply({"token": next(Npm.tokens), "expires": "2027-01-03T00:00:00Z"})
        self.reply({"error": {"message": "Invalid email or password"}}, 400)

    def do_GET(self):
        url = urlparse(self.path)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        auth = self.headers.get("Authorization")
        Npm.requests.append(("GET", url.path, params, auth))
        if auth == "Bearer expired":
            return self.reply({"error": {"message": "Token has expired"}}, 401)
        if url.path == "/api/nginx/certificates":
            return self.reply([{"id": 1, "nice_name": "example.invalid", "expires_on": "2027-03-01",
                                "meta": {"dns_challenge": True, "dns_provider": "cloudflare",
                                         "dns_provider_credentials": "dns_cloudflare_api_token = abc123"}}])
        if url.path == "/api/nginx/access-lists":
            return self.reply([{"id": 1, "name": "lan", "items": [{"username": "nick", "password": "hunter2"}]}])
        if url.path == "/api/logs/tail":
            return self.reply({"lines": ["2027/01/01 [error] upstream timed out", "2027/01/01 [error] again"]})
        self.reply({"error": {"message": "Not Found"}}, 404)


@pytest.fixture
def npm():
    Npm.requests, Npm.tokens = [], iter(["expired", "fresh"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), Npm)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield NpmReader("127.0.0.1", server.server_port, "agent@example.invalid", PASSWORD)
    server.shutdown()


def get(reader, **arguments):
    return asyncio.run(NpmGetTool(reader, 30000).execute(NpmGetArguments(**arguments)))


def test_logs_in_once_and_again_when_the_token_expires(npm):
    result = get(npm, path="/logs/tail", params={"type": "proxy", "host_id": 3, "lines": 50, "level": "error"})
    assert result["lines"][0].endswith("upstream timed out")
    methods = [(method, path) for method, path, _, _ in Npm.requests]
    assert methods == [("POST", "/api/tokens"), ("GET", "/api/logs/tail"), ("POST", "/api/tokens"),
                       ("GET", "/api/logs/tail")]
    assert Npm.requests[-1][2] == {"type": "proxy", "host_id": "3", "lines": "50", "level": "error"}
    get(npm, path="/nginx/certificates")
    assert [m for m, *_ in Npm.requests].count("POST") == 2  # the fresh token is reused


def test_dns_credentials_and_access_list_passwords_are_hidden(npm):
    certificate = get(npm, path="/nginx/certificates")["items"][0]
    assert certificate["meta"]["dns_provider_credentials"] == "[redacted]"
    assert certificate["expires_on"] == "2027-03-01"
    access = get(npm, path="/nginx/access-lists")["items"][0]
    assert access["items"][0] == {"username": "nick", "password": "[redacted]"}


def test_bad_logins_name_npms_reason_without_the_password(npm):
    npm.password = "wrong"
    result = get(npm, path="/nginx/proxy-hosts")
    assert "400" in result["error"] and result["reason"] == "Invalid email or password"
    assert PASSWORD not in json.dumps(result)


@pytest.mark.parametrize("path, params, reason", [
    ("/nginx/certificates/1/download", {}, "private keys"),
    ("/tokens", {}, "login token"),
    ("/version/check", {}, "GitHub"),
    ("/nginx/proxy-hosts", {"owner": 1}, "does not take owner"),
    ("/nginx/proxy-hosts/1/enable", {}, "Reads under /nginx"),
])
def test_refused_reads_never_reach_npm(npm, path, params, reason):
    assert reason in (NPM_READS.refusal(path, params) or "")
    assert "error" in npm.read(path, params)
    assert Npm.requests == []


def test_lists_are_disjoint_and_permitted():
    assert not set(npm_reads.ALLOWED) & (set(npm_reads.ACTIONS) | set(npm_reads.CREDENTIALS) | npm_reads.MEDIA)
    assert len(npm_reads.ALLOWED) == 24 and "npm_get" in GuideReads.names

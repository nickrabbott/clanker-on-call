import asyncio
import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from clanker_on_call import config, diagnostics
from clanker_on_call.monitoring.checks.runner import Status, run_check


ACCOUNT = "0123456789abcdef0123456789abcdef"
TUNNEL = "12345678-90ab-cdef-1234-567890abcdef"
TUNNEL_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/cfd_tunnel/{TUNNEL}"


@pytest.fixture
def homelab(monkeypatch):
    for name, value in {
        "CLOUDFLARE_ACCOUNT_ID": ACCOUNT, "CLOUDFLARE_TUNNEL_ID": TUNNEL, "CLOUDFLARE_API_TOKEN": "secret-token",
        "CALIBRE_WEB_URL": "http://192.0.2.9:8083/",
        "CLANKER_INCLUDE_XMLTV": "false", "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "test",
        "JELLYFIN_EXTERNAL_URL": "https://proxy.invalid",
        "VM_MCP_URL": "http://unused", "VM_MCP_TOKEN": "test", "GUIDE_CHANNELS": "24.1",
    }.items():
        monkeypatch.delenv(name + "_FILE", raising=False)
        monkeypatch.setenv(name, value)


def respond_with(url, body, timeout_seconds=5, token=None):
    def respond(request, timeout):
        assert request.full_url == url
        assert request.get_method() == "GET" and timeout == timeout_seconds
        assert request.get_header("Authorization") == (f"Bearer {token}" if token else None)
        assert "Cookie" not in request.headers
        if isinstance(body, tuple):
            code, payload = body
            raise HTTPError("private", code, "private", {}, BytesIO(payload))
        if isinstance(body, Exception):
            raise body
        response = BytesIO(body)
        response.status = 200
        return response
    return respond


def probe(check_name, tool_name, respond):
    check = next(c for c in config.load_checks() if c.name == check_name)
    factory = next(f for spec, f in config.tool_factories().items() if spec.name == tool_name)
    with patch("urllib.request.urlopen", side_effect=respond):
        result = run_check(check)
        observation = asyncio.run(diagnostics._probe(tool_name, factory, {}, config.Limits()))
    return result, observation, diagnostics._summary(tool_name, observation, 24)


def test_optional(homelab, monkeypatch):
    assert {"cloudflared", "calibre-web"} <= {check.name for check in config.load_checks()}
    tools = config.investigation_tools()
    assert {"get_cloudflared_health", "get_calibre_web_health"} <= set(tools)
    assert tools["get_jellyfin_external_health"].client.origin == "https://proxy.invalid"
    monkeypatch.delenv("CLOUDFLARE_TUNNEL_ID")
    monkeypatch.delenv("CALIBRE_WEB_URL")
    assert not {"cloudflared", "calibre-web"} & {check.name for check in config.load_checks()}
    monkeypatch.setenv("CALIBRE_WEB_URL", "http://192.0.2.9:8083/login")
    with pytest.raises(config.SettingError):
        config.load_checks()


def tunnel(status, connections, success=True):
    rows = [{"id": "private", "colo_name": "private", "origin_ip": "203.0.113.9", "client_id": "private",
             "is_pending_reconnect": pending} for pending in connections]
    return json.dumps({"success": success, "errors": [], "messages": [], "result": {
        "id": TUNNEL, "name": "private", "status": status, "connections": rows,
        "remote_config": True}}).encode()


@pytest.mark.parametrize("body, expected, condition, summary, connections", [
    (tunnel("healthy", [False] * 4), Status.OK, "Healthy", "Tunnel healthy, 4 edge connections", 4),
    (tunnel("degraded", [False, True]), Status.FAILING, "Degraded", "Tunnel degraded, 1 edge connection", 1),
    (tunnel("down", []), Status.FAILING, "Unhealthy", "Tunnel down, 0 edge connections", 0),
    (tunnel("inactive", []), Status.FAILING, "Unhealthy", "Tunnel inactive, 0 edge connections", 0),
    (tunnel("healthy", [False], success=False), Status.UNKNOWN, None, None, None),
    (tunnel("private", [False]), Status.UNKNOWN, None, None, None),
    (b'{"success":true,"result":{"status":"healthy","connections":"private"}}', Status.UNKNOWN, None, None, None),
    (b"private", Status.UNKNOWN, None, None, None),
    ((401, b"private"), Status.UNKNOWN, None, "HTTP 401", None),
    ((403, b"private"), Status.UNKNOWN, None, "HTTP 403", None),
    ((429, b"private"), Status.UNKNOWN, None, "HTTP 429", None),
    (TimeoutError("private"), Status.UNKNOWN, None, "Cloudflare API request timed out", None),
])
def test_cloudflare_tunnel(homelab, body, expected, condition, summary, connections):
    respond = respond_with(TUNNEL_URL, body, timeout_seconds=10, token="secret-token")
    result, observation, (ok, text) = probe("cloudflared", "get_cloudflared_health", respond)
    assert result.status is expected
    assert result.condition == condition
    assert observation.error is None
    assert ok == (expected == Status.OK)
    if summary:
        assert text == summary
    # Never forward the public IP, data center, names, connector IDs or the token.
    leaked = repr((result, observation, text))
    assert "private" not in leaked and "203.0.113.9" not in leaked and "secret-token" not in leaked
    if connections is None:
        assert result.measurements == ()
    else:
        (edges,) = result.measurements
        assert (edges.key, edges.value, edges.target, edges.direction) == ("edge_connections", connections, 1, "min")


@pytest.mark.parametrize("name, value", [
    ("CLOUDFLARE_ACCOUNT_ID", "not-hex"), ("CLOUDFLARE_ACCOUNT_ID", "../../zones"),
    ("CLOUDFLARE_TUNNEL_ID", "12345678"), ("CLOUDFLARE_TUNNEL_ID", TUNNEL + "/connections"),
    ("CLOUDFLARE_API_TOKEN", "two words"),
])
def test_invalid_cloudflare_settings(homelab, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(config.SettingError) as error:
        config.load_checks()
    assert value not in str(error.value)


@pytest.mark.parametrize("body, expected, summary", [
    (b"<html><title>Calibre-Web | Login</title>private</html>", Status.OK, "Login page served"),
    ((500, b"private"), Status.FAILING, "HTTP 500"),
    ((502, b"private"), Status.FAILING, "HTTP 502"),
    (b"<html><title>Some other app</title>private</html>", Status.UNKNOWN, None),
    (b"calibre" + b" " * 262144, Status.UNKNOWN, None),
    ((401, b"private"), Status.UNKNOWN, "HTTP 401"),
    (TimeoutError("private"), Status.UNKNOWN, "Calibre-Web request timed out"),
    (ConnectionRefusedError("private"), Status.UNKNOWN, "Calibre-Web connection failed"),
])
def test_calibre_web_reachability(homelab, body, expected, summary):
    respond = respond_with("http://192.0.2.9:8083/login", body)
    result, observation, (ok, text) = probe("calibre-web", "get_calibre_web_health", respond)
    assert result.status is expected
    assert observation.error is None
    assert ok == (expected == Status.OK)
    if summary:
        assert text == summary
    assert "private" not in repr((result, observation, text))

import asyncio
import ssl
import time
from io import BytesIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

from clanker_on_call import config, diagnostics
from clanker_on_call.monitoring.checks.runner import Status, run_check

HOSTNAME = "media.private.example"


@pytest.fixture
def npm(monkeypatch):
    for name, value in {
        "NPM_IP": "192.0.2.5", "NPM_TLS_SERVER_NAME": HOSTNAME, "CLANKER_INCLUDE_XMLTV": "false",
        "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "test",
        "VM_MCP_URL": "http://unused", "VM_MCP_TOKEN": "test", "GUIDE_CHANNELS": "24.1",
    }.items():
        monkeypatch.delenv(name + "_FILE", raising=False)
        monkeypatch.setenv(name, value)
    for name in ("NPM_ADMIN_PORT", "NPM_TLS_PORT", "NPM_CERT_MIN_DAYS"):
        monkeypatch.delenv(name, raising=False)


def probe(name):
    check_name = {"get_npm_admin_health": "npm-admin", "get_npm_proxy_health": "npm-proxy"}[name]
    check = next(c for c in config.load_checks() if c.name == check_name)
    factory = next(f for spec, f in config.tool_factories().items() if spec.name == name)
    result = run_check(check)
    observation = asyncio.run(diagnostics._probe(name, factory, {}, config.Limits()))
    return result, observation, diagnostics._summary(name, observation, 24)


# Configuration

def test_optional_and_validated(npm, monkeypatch):
    names = {check.name for check in config.load_checks()}
    assert {"npm-admin", "npm-proxy"} <= names
    monkeypatch.delenv("NPM_TLS_SERVER_NAME")
    assert "npm-proxy" not in {check.name for check in config.load_checks()}
    assert "get_npm_proxy_health" not in config.investigation_tools()
    assert "get_npm_admin_health" in config.investigation_tools()
    monkeypatch.delenv("NPM_IP")
    assert not any(check.name.startswith("npm-") for check in config.load_checks())
    assert not any(name.startswith("get_npm_") for name in config.investigation_tools())


@pytest.mark.parametrize("name, value", [
    ("NPM_IP", "http://192.0.2.5"),
    ("NPM_IP", "npm.local"),
    ("NPM_TLS_SERVER_NAME", "https://media.example"),
    ("NPM_TLS_SERVER_NAME", "localhost"),
    ("NPM_TLS_SERVER_NAME", "media.example/path"),
    ("NPM_ADMIN_PORT", "0"),
    ("NPM_TLS_PORT", "443x"),
    ("NPM_CERT_MIN_DAYS", "-1"),
    ("NPM_CERT_MIN_DAYS", "nan"),
    ("NPM_CERT_MIN_DAYS", "soon"),
])
def test_invalid_settings(npm, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(config.SettingError):
        config.load_npm()


# Admin plane

@pytest.mark.parametrize("body, expected", [
    (b'{"status":"OK","setup":true,"version":{"major":2,"minor":12,"revision":3}}', Status.OK),
    (b'{"status":"OK","version":"private"}', Status.OK),
    (b'{"status":"maintenance"}', Status.FAILING),
    (b'{"version":{"major":2}}', Status.UNKNOWN),
    (b'["private"]', Status.UNKNOWN),
    (b"<html>private</html>", Status.UNKNOWN),
    (b"{}" + b" " * 65536, Status.UNKNOWN),
    (TimeoutError("private"), Status.UNKNOWN),
    (ConnectionRefusedError("private"), Status.UNKNOWN),
    (502, Status.UNKNOWN),
])
def test_admin_status(npm, body, expected):
    def respond(request, timeout):
        assert request.full_url == "http://192.0.2.5:81/api/"
        assert request.get_method() == "GET" and timeout == 5
        assert "Authorization" not in request.headers
        if isinstance(body, int):
            raise HTTPError("private", body, "private", {}, BytesIO(b"private"))
        if isinstance(body, Exception):
            raise body
        response = BytesIO(body)
        response.status = 200
        return response

    with patch("urllib.request.urlopen", side_effect=respond):
        result, observation, (ok, summary) = probe("get_npm_admin_health")
    assert result.status is expected
    assert observation.error is None
    assert ok == (expected == Status.OK)
    assert "private" not in repr((result, observation, summary))
    if expected == Status.UNKNOWN:
        assert result.measurements == ()
    else:
        assert result.measurements[0].key == "latency"
    if body is not None and isinstance(body, bytes) and b"major" in body and b"12" in body:
        assert observation.data["version"] == "2.12.3" and summary == "Status OK, version 2.12.3"
    if body == 502:
        assert summary == "HTTP 502"


# Proxy plane

def certificate(days):
    expires = time.gmtime(time.time() + days * 86400)
    return {"notAfter": time.strftime("%b %d %H:%M:%S %Y GMT", expires), "subject": "private"}


def verify_error(code):
    error = ssl.SSLCertVerificationError(1, "private")
    error.verify_code = code
    return error


def ssl_error(reason):
    error = ssl.SSLError(1, "private")
    error.reason = reason
    return error


class Handshake:
    """Stand-in for an SSLContext. Records the SNI and returns or raises the outcome."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.server_hostname = None

    def wrap_socket(self, raw, server_hostname):
        self.server_hostname = server_hostname
        if isinstance(self.outcome, Exception):
            raise self.outcome
        tls = MagicMock()
        tls.__enter__.return_value = tls
        tls.getpeercert.return_value = self.outcome
        tls.version.return_value = "TLSv1.3"
        return tls


@pytest.mark.parametrize("outcome, connect, expected, summary", [
    (certificate(60), None, Status.OK, "Certificate 60 d left, 14 d target"),
    (certificate(5), None, Status.FAILING, "Certificate 5 d left, 14 d target"),
    (verify_error(10), None, Status.FAILING, "Certificate expired"),
    (verify_error(62), None, Status.FAILING, "Certificate does not match the configured hostname"),
    (verify_error(20), None, Status.FAILING, "Certificate not trusted"),
    (ssl_error("TLSV1_UNRECOGNIZED_NAME"), None, Status.FAILING, "Proxy does not serve the configured hostname"),
    (ssl_error("WRONG_VERSION_NUMBER"), None, Status.UNKNOWN, "TLS handshake failed"),
    ({}, None, Status.UNKNOWN, "Unreadable certificate expiry"),
    ({"notAfter": "private"}, None, Status.UNKNOWN, "Unreadable certificate expiry"),
    (None, ConnectionRefusedError("private"), Status.UNKNOWN, "Nginx Proxy Manager connection failed"),
    (None, TimeoutError("private"), Status.UNKNOWN, "Nginx Proxy Manager request timed out"),
])
def test_proxy_handshake(npm, outcome, connect, expected, summary):
    contexts = []

    def context():
        contexts.append(Handshake(outcome))
        return contexts[-1]

    def create_connection(address, timeout):
        assert address == ("192.0.2.5", 443) and timeout == 5
        if connect:
            raise connect
        return MagicMock()

    with (patch("ssl.create_default_context", side_effect=context),
          patch("socket.create_connection", side_effect=create_connection)):
        result, observation, (ok, text) = probe("get_npm_proxy_health")
    assert result.status is expected
    assert ok == (expected == Status.OK)
    assert text == summary
    if not connect:
        assert all(c.server_hostname == HOSTNAME for c in contexts)
    # Neither the private hostname nor raw error text reaches checks, tools or summaries.
    assert "private" not in repr((result, observation, text))
    if expected == Status.UNKNOWN:
        assert result.measurements == ()
    elif "d left" in summary:
        latency, days = result.measurements
        assert (days.key, days.unit, days.target, days.direction) == ("cert_days", "d", 14, "min")
        assert days.meets_target() == (expected == Status.OK)
    else:
        assert [m.key for m in result.measurements] == ["latency"]


def test_custom_ports_and_threshold(npm, monkeypatch):
    monkeypatch.setenv("NPM_ADMIN_PORT", "8181")
    monkeypatch.setenv("NPM_TLS_PORT", "8443")
    monkeypatch.setenv("NPM_CERT_MIN_DAYS", "3")
    client = config.load_npm()
    assert client is not None
    assert (client.admin_port, client.tls_port, client.cert_min_days) == (8181, 8443, 3)
    with (patch("ssl.create_default_context", return_value=Handshake(certificate(5))),
          patch("socket.create_connection", return_value=MagicMock()) as connect):
        assert client.probe_proxy()["healthy"] is True
    assert connect.call_args.args[0] == ("192.0.2.5", 8443)

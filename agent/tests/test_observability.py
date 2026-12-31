import asyncio
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from clanker_on_call import config, diagnostics
from clanker_on_call.monitoring.checks.runner import Status, run_check


@pytest.fixture
def observability(monkeypatch):
    for name, value in {
        "GRAFANA_URL": "http://192.0.2.7:3000", "LOKI_URL": "http://192.0.2.7:3100/",
        "CLANKER_INCLUDE_XMLTV": "false", "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "test",
        "JELLYFIN_EXTERNAL_URL": "https://proxy.invalid",
        "VM_MCP_URL": "http://unused", "VM_MCP_TOKEN": "test", "GUIDE_CHANNELS": "24.1",
    }.items():
        monkeypatch.delenv(name + "_FILE", raising=False)
        monkeypatch.setenv(name, value)


def respond_with(url, body):
    def respond(request, timeout):
        assert request.full_url == url
        assert request.get_method() == "GET" and timeout == 5
        assert "Authorization" not in request.headers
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


def test_optional_and_validated(observability, monkeypatch):
    names = {check.name for check in config.load_checks()}
    assert {"grafana", "loki"} <= names
    tools = config.investigation_tools()
    assert {"get_grafana_health", "get_loki_health"} <= set(tools)
    # Adding these must not rebind the Jellyfin HTTPS origin captured by its factory.
    assert tools["get_jellyfin_external_health"].client.origin == "https://proxy.invalid"
    monkeypatch.delenv("GRAFANA_URL")
    monkeypatch.delenv("LOKI_URL")
    assert not {"grafana", "loki"} & {check.name for check in config.load_checks()}
    for value in ("192.0.2.7:3000", "ftp://192.0.2.7", "http://192.0.2.7:3000/api",
                  "http://user:pass@192.0.2.7", "http://192.0.2.7:0", "http://192.0.2.7?x=1"):
        monkeypatch.setenv("GRAFANA_URL", value)
        with pytest.raises(config.SettingError):
            config.load_checks()


@pytest.mark.parametrize("body, expected, summary", [
    (b'{"commit":"abc","database":"ok","version":"11.4.0"}', Status.OK, "Database OK, version 11.4.0"),
    (b'{"database":"ok","version":"<script>private</script>"}', Status.OK, "Database OK"),
    ((503, b'{"database":"failing","version":"11.4.0"}'), Status.FAILING, "Database failing"),
    ((503, b"private"), Status.UNKNOWN, "HTTP 503"),
    ((503, b'{"database":"failing"}' + b" " * 65536), Status.UNKNOWN, "HTTP 503"),
    ((401, b"private"), Status.UNKNOWN, "HTTP 401"),
    (b'{"database":"private"}', Status.UNKNOWN, None),
    (b"<html>private</html>", Status.UNKNOWN, None),
    (b"{}" + b" " * 65536, Status.UNKNOWN, None),
    (TimeoutError("private"), Status.UNKNOWN, "Grafana request timed out"),
    (ConnectionRefusedError("private"), Status.UNKNOWN, "Grafana connection failed"),
])
def test_grafana_health(observability, body, expected, summary):
    respond = respond_with("http://192.0.2.7:3000/api/health", body)
    result, observation, (ok, text) = probe("grafana", "get_grafana_health", respond)
    assert result.status is expected
    assert observation.error is None
    assert ok == (expected == Status.OK)
    if summary:
        assert text == summary
    assert "private" not in repr((result, observation, text))
    if expected == Status.UNKNOWN:
        assert result.measurements == ()
    else:
        assert [m.key for m in result.measurements] == ["latency"]


@pytest.mark.parametrize("body, expected, summary", [
    (b"ready\n", Status.OK, "Ready"),
    ((503, b"Ingester not ready: private"), Status.FAILING, "Not ready"),
    (b"Not ready: private", Status.UNKNOWN, None),
    (b"ready" + b" " * 65536, Status.UNKNOWN, None),
    ((404, b"private"), Status.UNKNOWN, "HTTP 404"),
    (TimeoutError("private"), Status.UNKNOWN, "Loki request timed out"),
    (ConnectionRefusedError("private"), Status.UNKNOWN, "Loki connection failed"),
])
def test_loki_ready(observability, body, expected, summary):
    respond = respond_with("http://192.0.2.7:3100/ready", body)
    result, observation, (ok, text) = probe("loki", "get_loki_health", respond)
    assert result.status is expected
    assert observation.error is None
    assert ok == (expected == Status.OK)
    if summary:
        assert text == summary
    assert "private" not in repr((result, observation, text))

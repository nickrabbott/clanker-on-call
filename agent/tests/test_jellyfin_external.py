import asyncio
from unittest.mock import patch

import httpx2 as httpx
import pytest

from clanker_on_call import config
from clanker_on_call.diagnostics import _probe
from clanker_on_call.monitoring.checks.runner import Status, run_check


@pytest.fixture
def configured(monkeypatch):
    for key, value in {
        "JELLYFIN_API_HOST": "nas.invalid", "JELLYFIN_API_PORT": "30013",
        "JELLYFIN_API_KEY": "private-key", "GUIDE_CHANNELS": "12",
        "CLANKER_INCLUDE_XMLTV": "false", "VM_MCP_URL": "http://unused.invalid",
        "VM_MCP_TOKEN": "unused", "JELLYFIN_EXTERNAL_URL": "https://proxy.invalid/",
    }.items():
        monkeypatch.delenv(key + "_FILE", raising=False)
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("code,body,expected", [
    (200, "Healthy", Status.OK), (200, "Login", Status.UNKNOWN),
    (302, "", Status.UNKNOWN), (502, "private", Status.FAILING),
    (None, "", Status.UNKNOWN),
])
def test_separate_paths(configured, code, body, expected):
    requests = []

    def respond(request):
        requests.append(request)
        assert str(request.url) == "https://proxy.invalid/health"
        assert "authorization" not in request.headers
        if code is None:
            raise httpx.ConnectError("private")
        return httpx.Response(code, text=body, headers={"Location": "https://other.invalid"})

    checks = {c.name: c for c in config.load_checks()}
    direct = checks["jellyfin"].client
    assert direct.jellyfin_url == "http://nas.invalid:30013"
    client = httpx.Client
    with patch.object(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw)), \
         patch.object(direct, "probe_health", return_value={"healthy": True, "body": "Healthy", "duration_ms": 1}):
        assert run_check(checks["jellyfin"]).status == Status.OK
        assert run_check(checks["jellyfin-external"]).status == expected
        name = "get_jellyfin_external_health"
        factory = next(make for spec, make in config.tool_factories().items() if spec.name == name)
        result = asyncio.run(_probe(name, factory, {}, config.Limits()))
        assert result.error is None
        assert result.data["healthy"] is {Status.OK: True, Status.UNKNOWN: None, Status.FAILING: False}[expected]
        assert "private" not in str(result)
        assert len(requests) == 2


def test_disabled(configured, monkeypatch):
    monkeypatch.setenv("JELLYFIN_EXTERNAL_URL", "")
    assert "jellyfin-external" not in {c.name for c in config.load_checks()}
    assert "get_jellyfin_external_health" not in config.load_tools()


@pytest.mark.parametrize("url", ["http://proxy.invalid", "https://a:b@proxy.invalid", "https://proxy.invalid/x"])
def test_origin_only(configured, monkeypatch, url):
    monkeypatch.setenv("JELLYFIN_EXTERNAL_URL", url)
    with pytest.raises(config.SettingError, match="services.jellyfin.external_url"):
        config.load_checks()

import asyncio
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from clanker_on_call import config, diagnostics
from clanker_on_call.monitoring.checks.runner import Status, run_check


@pytest.fixture
def tuner(monkeypatch):
    for name, value in {
        "HDHOMERUN_IP": "192.0.2.1", "CLANKER_INCLUDE_XMLTV": "false",
        "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "test",
        "VM_MCP_URL": "http://unused", "VM_MCP_TOKEN": "test", "GUIDE_CHANNELS": "24.1",
    }.items():
        monkeypatch.delenv(name + "_FILE", raising=False)
        monkeypatch.setenv(name, value)


def test_optional_tuner(tuner, monkeypatch):
    monkeypatch.delenv("HDHOMERUN_IP")
    assert "get_hdhomerun_health" not in config.investigation_tools()
    assert all(check.name != "hdhomerun" for check in config.load_checks())
    monkeypatch.setenv("HDHOMERUN_IP", "http://invalid/path")
    with pytest.raises(config.SettingError):
        config.load_hdhomerun()


@pytest.mark.parametrize("body, expected", [
    (b'{"DeviceID":"ABCD1234","TunerCount":4,"DeviceAuth":"private"}', Status.OK),
    (b'{"DeviceID":"ABCD1234","TunerCount":0}', Status.FAILING),
    (b'{"DeviceID":"ABCD1234","TunerCount":true}', Status.UNKNOWN),
    (b'{"TunerCount":4}', Status.UNKNOWN),
    (b'[{"DeviceAuth":"private"}]', Status.UNKNOWN),
    (b"private", Status.UNKNOWN),
    (b"[]" + b" " * 1048576, Status.UNKNOWN),
    (TimeoutError("private"), Status.UNKNOWN),
    (403, Status.UNKNOWN),
])
def test_tuner_poll_and_dispatch(tuner, body, expected):
    def respond(request, timeout):
        assert request.full_url == "http://192.0.2.1/discover.json"
        assert request.get_method() == "GET" and timeout == 5
        if isinstance(body, int):
            raise HTTPError("private", body, "private", {}, BytesIO(b"private"))
        if isinstance(body, Exception):
            raise body
        response = BytesIO(body)
        response.status = 200
        return response

    name = "get_hdhomerun_health"
    check = next(c for c in config.load_checks() if c.name == "hdhomerun")
    factory = next(f for spec, f in config.tool_factories().items() if spec.name == name)
    with patch("urllib.request.urlopen", side_effect=respond):
        result = run_check(check)
        observation = asyncio.run(diagnostics._probe(name, factory, {}, config.Limits()))
    assert result.status is expected
    assert observation.error is None
    assert observation.data["healthy"] is (None if expected == Status.UNKNOWN else expected == Status.OK)
    ok, summary = diagnostics._summary(name, observation, 24)
    assert ok == (expected == Status.OK)
    assert "private" not in repr((result, observation, summary))
    assert "ABCD1234" not in repr((result, observation, summary))
    if expected == Status.OK:
        assert observation.data["tuner_count"] == 4
        assert observation.data["reachable"] is True
    if isinstance(body, TimeoutError):
        assert observation.data["reachable"] is None
    if body == 403:
        assert summary == "HTTP 403"

"""Exercise the production tools and client with only the HTTP transport replaced."""

import asyncio
import json
from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from clanker_on_call import config
from clanker_on_call.services.jellyfin import JellyfinClient
from clanker_on_call.tools.registry import Arguments


@pytest.fixture
def catalog(monkeypatch):
    client = JellyfinClient("jellyfin.invalid", 8096, "private-key")
    monkeypatch.setattr(config, "load_jellyfin", lambda: client)
    monkeypatch.delenv("GUIDE_CHANNELS_FILE", raising=False)
    monkeypatch.setenv("GUIDE_CHANNELS", "24.1, 36.1, 48.1")
    return config.load_tools()


@pytest.fixture
def http():
    with patch("urllib.request.urlopen") as mock:
        yield mock


def response(body):
    raw = BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
    raw.status = 200
    return raw


def read(catalog, name):
    data = asyncio.run(catalog[name].execute(Arguments()))
    assert "private-key" not in json.dumps(data, allow_nan=False)
    return data


def test_health_without_credentials(catalog, http):
    http.return_value = response(b"Healthy")
    data = read(catalog, "get_jellyfin_health")
    assert data["healthy"] is True
    assert data["duration_ms"] >= 0
    request = http.call_args.args[0]
    assert request.selector == "/health"
    assert request.get_method() == "GET"
    assert not request.has_header("Authorization")


@pytest.mark.parametrize("status, body, expected", [
    (401, b"private-key", None),
    (403, b"Forbidden", None),
    (503, b"Unhealthy", False),
    (503, b"proxy error", None),
])
def test_http_failure_evidence(catalog, http, status, body, expected):
    headers = {"Set-Cookie": "private-key", "Server": "private-key", "Retry-After": "60"}
    http.side_effect = HTTPError("unused", status, "private-key", headers, BytesIO(body))
    data = read(catalog, "get_jellyfin_health")
    assert data["status_code"] == status
    assert data["retry_after"] == "60"
    assert data["healthy"] is expected


@pytest.mark.parametrize("reason, code", [
    (TimeoutError(), "service_timeout_error"),
    (URLError(TimeoutError()), "service_timeout_error"),
    (URLError(ConnectionRefusedError()), "service_connection_error"),
])
def test_network_failure(catalog, http, reason, code):
    http.side_effect = reason
    data = read(catalog, "get_jellyfin_health")
    assert data["healthy"] is None
    assert data["code"] == code


def test_coverage(catalog, http):
    http.side_effect = [
        response({"Items": [{"Number": n, "Id": n} for n in ("24.1", "36.1", "48.1", "99")]}),
        response({"Items": [{"EndDate": "2026-12-21T10:00:00-06:00"}]}),
        response({"Items": [{"EndDate": "2026-12-21T11:00:00Z"}]}),
        response({"Items": []}),
    ]
    with patch("clanker_on_call.tools.xmltv.datetime") as clock:
        clock.now.return_value = datetime(2026, 12, 21, 12, tzinfo=UTC)
        data = read(catalog, "get_jellyfin_guide_coverage")
    assert data["observed_at"] == "2026-12-21T12:00:00+00:00"
    assert data["channels"] == {
        "24.1": {"guide_end": "2026-12-21T16:00:00+00:00", "coverage_hours": 4},
        "36.1": {"guide_end": "2026-12-21T11:00:00+00:00", "coverage_hours": 0},
        "48.1": {"guide_end": None, "coverage_hours": 0},
    }
    requests = [call.args[0] for call in http.call_args_list]
    assert all(r.get_method() == "GET" for r in requests)
    assert [parse_qs(urlsplit(r.full_url).query)["channelIds"][0] for r in requests[1:]] == [
        "24.1", "36.1", "48.1"
    ]


def test_refresh_status_only_reads(catalog, http):
    http.return_value = response([
        {"Key": "Other"},
        {"Key": "RefreshGuide", "State": "Idle", "Triggers": [{"Type": "DailyTrigger"}],
         "LastExecutionResult": {"Status": "Failed", "ErrorMessage": "private-key"}},
    ])
    data = read(catalog, "get_jellyfin_refresh_status")
    assert data["State"] == "Idle"
    assert data["LastExecutionResult"] == {"Status": "Failed"}
    assert data["Triggers"] == [{"Type": "DailyTrigger"}]
    http.assert_called_once()
    request = http.call_args.args[0]
    assert (request.get_method(), request.selector) == ("GET", "/ScheduledTasks")


@pytest.mark.parametrize("tool", ["get_jellyfin_refresh_status", "get_jellyfin_guide_coverage"])
def test_authenticated_reads_preserve_status(catalog, http, tool):
    http.side_effect = HTTPError("unused", 403, "private-key", {}, BytesIO(b"private-key"))
    assert read(catalog, tool)["status_code"] == 403

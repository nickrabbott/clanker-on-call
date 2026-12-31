import asyncio
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from clanker_on_call.services import jellyfin
from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.jellyfin import JellyfinClient, dvr_state
from clanker_on_call.tools.jellyfin import JellyfinRecordingsTool
from clanker_on_call.tools.registry import Arguments

NOW = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
HORIZON = timedelta(minutes=30)
REAL_CLIENT = httpx2.AsyncClient


def timer(start_minutes, length_minutes=30, status="New", pre=0, post=0, now=NOW, **extra):
    start = now + timedelta(minutes=start_minutes)
    return {"Id": "private", "Name": "private", "ChannelName": "private", "Status": status,
            "StartDate": start.strftime("%Y-%m-%dT%H:%M:%S.0000000Z"),
            "EndDate": (start + timedelta(minutes=length_minutes)).strftime("%Y-%m-%dT%H:%M:%S.0000000Z"),
            "PrePaddingSeconds": pre, "PostPaddingSeconds": post, **extra}


# Counting rules

def test_idle_and_later_recordings():
    state = dvr_state([timer(120)], 0, NOW, HORIZON)
    assert state == {"recording": 0, "upcoming": 0, "scheduled": 1, "next_start_minutes": 120.0,
                     "horizon_minutes": 30}
    assert dvr_state([], 0, NOW, HORIZON)["next_start_minutes"] is None


@pytest.mark.parametrize("timers, recording, upcoming", [
    ([timer(-10)], 1, 0),                                  # inside the scheduled window
    ([timer(-40, post=900)], 1, 0),                        # ended at -10 but post padding runs to +5
    ([timer(-40)], 0, 0),                                  # finished
    ([timer(5, pre=600)], 1, 0),                           # pre padding already started
    ([timer(20)], 0, 1),                                   # starts within the horizon
    ([timer(35, pre=600)], 0, 1),                          # padding brings it inside the horizon
    ([timer(40, status="InProgress")], 1, 0),              # Jellyfin says it is recording
    ([timer(-10, status="Cancelled"), timer(-10, status="Completed"), timer(-10, status="Error")], 0, 0),
    ([timer(-10, status="ConflictedOk"), timer(10, status="ConflictedNotOk")], 1, 1),
])
def test_windows_and_padding(timers, recording, upcoming):
    state = dvr_state(timers, 0, NOW, HORIZON)
    assert (state["recording"], state["upcoming"]) == (recording, upcoming)


def test_either_source_counts_as_recording():
    assert dvr_state([timer(120)], 2, NOW, HORIZON)["recording"] == 2
    assert dvr_state([timer(-5), timer(-5)], 1, NOW, HORIZON)["recording"] == 2


@pytest.mark.parametrize("timers", [
    "private", [None], [timer(10, status="Paused")], [timer(10, StartDate="2026-12-31T20:10:00")],
    [timer(10, StartDate=None)], [timer(10, pre=-1)], [timer(10, pre=True)], [timer(10, length_minutes=-5)],
])
def test_unrecognized_timers_raise(timers):
    with pytest.raises(ValueError):
        dvr_state(timers, 0, NOW, HORIZON)


# HTTP boundary

def serve(monkeypatch, timers_response, recordings_response, seen):
    def handler(request):
        seen.append(request)
        assert request.headers["Authorization"] == 'MediaBrowser Token="key"'
        if request.url.path == "/LiveTv/Timers":
            return timers_response
        assert request.url.path == "/LiveTv/Recordings"
        assert dict(request.url.params) == {"IsInProgress": "true", "Limit": "0"}
        return recordings_response

    monkeypatch.setattr(jellyfin.httpx, "AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx2.MockTransport(handler), **kw))


def run(client):
    return asyncio.run(JellyfinRecordingsTool(client).execute(Arguments()))


def test_tool_counts_without_titles(monkeypatch):
    seen = []
    # The client reads the real clock, so build these timers from it.
    now = datetime.now(UTC)
    timers = [timer(10, now=now), timer(240, now=now)]
    serve(monkeypatch, httpx2.Response(200, json={"Items": timers, "TotalRecordCount": 2}),
          httpx2.Response(200, json={"Items": [], "TotalRecordCount": 1}), seen)
    data = run(JellyfinClient("192.0.2.4", 8096, "key"))
    assert data["recording"] == 1 and data["upcoming"] == 1 and data["scheduled"] == 2
    assert 0 < data["next_start_minutes"] <= 10
    assert "private" not in repr(data) and "key" not in repr(data)
    assert {request.method for request in seen} == {"GET"}


@pytest.mark.parametrize("timers_response, recordings_response", [
    (httpx2.Response(401, text="private"), httpx2.Response(200, json={"TotalRecordCount": 0})),
    (httpx2.Response(200, json={"Items": []}), httpx2.Response(500, text="private")),
    (httpx2.Response(200, text="private"), httpx2.Response(200, json={"TotalRecordCount": 0})),
    (httpx2.Response(200, json={"Items": []}), httpx2.Response(200, json={"TotalRecordCount": "1"})),
    (httpx2.Response(200, json=[timer(10, status="Paused")]), httpx2.Response(200, json={"TotalRecordCount": 0})),
    (httpx2.Response(200, content=b"[" + b" " * (2 * 1024 * 1024) + b"]"),
     httpx2.Response(200, json={"TotalRecordCount": 0})),
])
def test_uncertain_dvr_state_is_an_error(monkeypatch, timers_response, recordings_response):
    serve(monkeypatch, timers_response, recordings_response, [])
    data = run(JellyfinClient("192.0.2.4", 8096, "key"))
    assert "error" in data and "recording" not in data
    assert "private" not in repr(data)
    with pytest.raises(ServiceError):
        serve(monkeypatch, timers_response, recordings_response, [])
        asyncio.run(JellyfinClient("192.0.2.4", 8096, "key").recordings())

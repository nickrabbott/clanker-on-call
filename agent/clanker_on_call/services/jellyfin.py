"""Client for the Jellyfin API."""

import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from http.client import HTTPException
from urllib.error import HTTPError

import httpx2 as httpx

from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.http import open_response


def _health_body(response) -> dict:
    """Only expose recognized status text, even for an intermediary's error page."""
    body = response.read(256).strip()
    if body in (b"Healthy", b"Degraded", b"Unhealthy"):
        return {"body": body.decode()}
    return {"body_omitted": True}


class JellyfinClient:
    def __init__(self, host, port, api_key, scheme="http"):
        self.host = host
        self.port = port
        self.api_key = api_key
        self.scheme = scheme

    @property
    def jellyfin_url(self):
        return f"{self.scheme}://{self.host}:{self.port}"

    @property
    def auth_headers(self):
        return {"Authorization": f'MediaBrowser Token="{self.api_key}"'}

    def _error_details(self, error: HTTPError) -> dict:
        details = {}
        for name in ("Content-Type", "Retry-After", "Server"):
            value = error.headers.get(name) if error.headers else None
            if value and not (self.api_key and self.api_key in value):
                details[name.lower().replace("-", "_")] = value[:128]
        return details

    def _health_error_details(self, error: HTTPError) -> dict:
        details = self._error_details(error)
        try:
            details.update(_health_body(error))
        except (OSError, HTTPException):
            details["body_omitted"] = True
        return details

    def probe_health(self) -> dict:
        """Preserve endpoint evidence for investigations, including unknown health."""
        start = time.monotonic()
        request = urllib.request.Request(f"{self.jellyfin_url}/health")
        try:
            with open_response(
                request, "Jellyfin", timeout=10, error_details=self._health_error_details
            ) as response:
                evidence = {"status_code": response.status, **_health_body(response)}
        except ServiceError as error:
            evidence = {"error": str(error), "code": error.code, **error.details}

        status = evidence.get("status_code")
        state = evidence.get("body")
        healthy = None
        if status == 200 and state == "Healthy":
            healthy = True
        elif status in (200, 503) and state in ("Unhealthy", "Degraded"):
            healthy = False
        return {
            **evidence,
            "healthy": healthy,
            "duration_ms": round((time.monotonic() - start) * 1000, 2),
        }

    def guide_ends(self, channels):
        """Map each channel number to when its listings end, or None if it has none."""
        ids = {channel.get("Number"): channel["Id"] for channel in self.channels()}
        if missing := [number for number in channels if number not in ids]:
            raise ValueError(f"Jellyfin has no channel {', '.join(missing)}")
        return {number: self.guide_end(ids[number]) for number in channels}

    def refresh_task(self):
        for task in self._get("/ScheduledTasks"):
            if task["Key"] == "RefreshGuide":
                return task
        raise ServiceError("Jellyfin guide refresh task was not found")

    async def idle_guide_task(self) -> str:
        """Resolve only RefreshGuide on the configured server. Never follow redirects."""
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
                response = await client.get(f"{self.jellyfin_url}/ScheduledTasks", headers=self.auth_headers)
            if response.status_code != 200:
                raise ServiceError("Task lookup failed", details={"status_code": response.status_code})
            tasks = response.json()
            if not isinstance(tasks, list):
                raise ValueError
            task, = [t for t in tasks if isinstance(t, dict) and t.get("Key") == "RefreshGuide"]
            identifier = task.get("Id")
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", identifier):
                raise ValueError
            if task.get("State") != "Idle":
                raise ServiceError("Guide task is not idle")
            return identifier
        except (httpx.HTTPError, ValueError, RecursionError):
            raise ServiceError("Cannot identify Jellyfin guide task") from None

    async def start_guide_task(self, identifier: str) -> int:
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
                response = await client.post(f"{self.jellyfin_url}/ScheduledTasks/Running/{identifier}",
                                             headers=self.auth_headers)
            return response.status_code
        except httpx.HTTPError:
            raise ServiceError("Guide task request unconfirmed") from None

    def _get(self, path, **params):
        url = f"{self.jellyfin_url}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers=self.auth_headers)
        with open_response(request, "Jellyfin", error_details=self._error_details) as response:
            return json.load(response)

    def channels(self):
        return self._get("/LiveTv/Channels")["Items"]

    def guide_end(self, channel_id):
        """When this channel's listings run out, or None if it has none."""
        programs = self._get(
            "/LiveTv/Programs",
            channelIds=channel_id,
            sortBy="StartDate",
            sortOrder="Descending",
            limit=1,
        )["Items"]
        return datetime.fromisoformat(programs[0]["EndDate"]) if programs else None

    async def playback(self) -> dict:
        """Return aggregate playback only. Paused and transcoding sessions count."""
        try:
            async with httpx.AsyncClient(timeout=4, trust_env=False, follow_redirects=False) as client:
                async with client.stream("GET", f"{self.jellyfin_url}/Sessions", headers=self.auth_headers) as response:
                    if response.status_code != 200:
                        raise ServiceError("Session lookup failed", details={"status_code": response.status_code})
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 2 * 1024 * 1024:
                            raise ValueError
            sessions = json.loads(body)
            if not isinstance(sessions, list):
                raise ValueError
            occupied = 0
            for session in sessions:
                if not isinstance(session, dict) or not isinstance(session.get("Id"), str) or not session["Id"]:
                    raise ValueError
                state = session.get("PlayState")
                if not isinstance(state, dict) or type(state.get("IsPaused")) is not bool:
                    raise ValueError
                if (session.get("NowPlayingItem") is not None or session.get("TranscodingInfo") is not None
                        or state["IsPaused"] or state.get("MediaSourceId") or state.get("PlayMethod")
                        or state.get("LiveStreamId") or state.get("PositionTicks") is not None):
                    occupied += 1
            return {"sessions": len(sessions), "occupied": occupied}
        except (httpx.HTTPError, ValueError, RecursionError):
            raise ServiceError("Playback state unavailable") from None


class JellyfinExternal:
    """Observe the HTTPS ingress from this host without credentials or redirects."""

    def __init__(self, origin: str):
        self.origin = origin

    def probe_health(self) -> dict:
        start = time.monotonic()
        evidence = {"healthy": None}
        try:
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
                with client.stream("GET", self.origin + "/health") as response:
                    status = response.status_code
                    evidence["status_code"] = status
                    if status >= 500:
                        evidence.update(healthy=False, body=f"HTTP {status}")
                    elif status == 200:
                        body = next(response.iter_bytes(chunk_size=256), b"").strip()
                        if body in (b"Healthy", b"Degraded", b"Unhealthy"):
                            evidence.update(healthy=body == b"Healthy", body=body.decode())
                    if evidence["healthy"] is None:
                        evidence.update(error="Unexpected HTTPS health response", code="unexpected_response")
        except httpx.TimeoutException:
            evidence.update(error="HTTPS probe timed out", code="service_timeout_error")
        except httpx.HTTPError:
            evidence.update(error="HTTPS probe failed", code="service_connection_error")
        evidence["duration_ms"] = round(1000 * (time.monotonic() - start))
        return evidence

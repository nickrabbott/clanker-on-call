"""Client for the Jellyfin API."""

import json
import socket
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from http import HTTPStatus
from http.client import HTTPException
from urllib.error import HTTPError, URLError

from clanker_on_call.services.errors import (
    ServiceAuthenticationError,
    ServiceConnectionError,
    ServiceError,
    ServiceTimeoutError,
)


def _transport_failure(reason: object) -> ServiceError:
    if isinstance(reason, TimeoutError):
        return ServiceTimeoutError("Jellyfin request timed out")
    if isinstance(reason, socket.gaierror):
        return ServiceConnectionError("Jellyfin hostname could not be resolved")
    if isinstance(reason, ConnectionRefusedError):
        return ServiceConnectionError("Jellyfin connection refused")
    return ServiceConnectionError("Jellyfin connection failed")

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

    @contextmanager
    def _response(self, request, timeout=30):
        """Keep transport details here. Never expose raw headers, URLs or exception text."""
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                yield response
        except HTTPError as error:
            with error:
                details = {"status_code": error.code}
                for name in ("Content-Type", "Retry-After", "Server"):
                    value = error.headers.get(name) if error.headers else None
                    if value and not (self.api_key and self.api_key in value):
                        details[name.lower().replace("-", "_")] = value[:128]
                if request.selector == "/health":
                    try:
                        details.update(_health_body(error))
                    except (OSError, HTTPException):
                        details["body_omitted"] = True
                reason = HTTPStatus(error.code).phrase if error.code in HTTPStatus else "HTTP error"
                kind = ServiceAuthenticationError if error.code == 401 else ServiceError
                raise kind(f"Jellyfin HTTP {error.code} {reason}", details=details) from error
        except URLError as error:
            raise _transport_failure(error.reason) from error
        except OSError as error:
            raise _transport_failure(error) from error
        except (HTTPException, json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ServiceError("Invalid response from Jellyfin") from error

    def probe_health(self) -> dict:
        """Preserve endpoint evidence for investigations, including unknown health."""
        start = time.monotonic()
        request = urllib.request.Request(f"{self.jellyfin_url}/health")
        try:
            with self._response(request, timeout=10) as response:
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

    def _get(self, path, **params):
        url = f"{self.jellyfin_url}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers=self.auth_headers)
        with self._response(request) as response:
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

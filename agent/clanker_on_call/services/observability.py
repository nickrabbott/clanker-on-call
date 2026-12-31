"""Read-only Grafana and Loki health probes. Neither endpoint needs credentials.

- Grafana GET /api/health answers 200 with {"database": "ok", ...}, or 503
  when its database is unreachable.
- Loki GET /ready answers 200 with "ready", or 503 with a reason while it is
  starting or a component is not ready. The reason text is never forwarded.
"""

import json
import re
import time
import urllib.request
from urllib.error import HTTPError

from .errors import ServiceError
from .http import open_response

LIMIT = 64 * 1024
TIMEOUT_SECONDS = 5
VERSION = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}(?:[-+][0-9A-Za-z.-]{1,32})?")


def _grafana_database(body: bytes) -> str | None:
    """Return the database field of a Grafana health body, or None if unrecognized."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if isinstance(data, dict) and data.get("database") in ("ok", "failing"):
        return data["database"]
    return None


class GrafanaClient:
    def __init__(self, origin: str):
        self.origin = origin

    def probe_health(self) -> dict:
        request = urllib.request.Request(f"{self.origin}/api/health", headers={"Accept": "application/json"})
        start = time.monotonic()
        evidence: dict = {"healthy": None, "reachable": None}

        def unhealthy_details(error: HTTPError) -> dict:
            # Grafana reports a failing database with 503 and the same JSON shape.
            if error.code == 503:
                body = error.read(LIMIT + 1)
                database = _grafana_database(body) if len(body) <= LIMIT else None
                if database:
                    return {"database": database}
            return {}

        try:
            with open_response(request, "Grafana", timeout=TIMEOUT_SECONDS,
                               error_details=unhealthy_details) as response:
                evidence["status_code"] = response.status
                body = response.read(LIMIT + 1)
                if response.status != 200 or len(body) > LIMIT:
                    raise ServiceError("Unexpected Grafana health response")
                try:
                    data = json.loads(body)
                except (ValueError, RecursionError):
                    raise ServiceError("Invalid Grafana health JSON") from None
                if not isinstance(data, dict) or data.get("database") not in ("ok", "failing"):
                    raise ServiceError("Unrecognized Grafana health response")
                evidence.update(reachable=True, healthy=data["database"] == "ok", database=data["database"])
                if isinstance(data.get("version"), str) and VERSION.fullmatch(data["version"]):
                    evidence["version"] = data["version"]
        except ServiceError as error:
            if error.details.get("database") == "failing":
                evidence.update(reachable=True, healthy=False, database="failing",
                                status_code=error.details["status_code"])
            else:
                evidence.update(error=str(error), code=error.code, **error.details)
        evidence["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
        return evidence


class LokiClient:
    def __init__(self, origin: str):
        self.origin = origin

    def probe_ready(self) -> dict:
        request = urllib.request.Request(f"{self.origin}/ready")
        start = time.monotonic()
        evidence: dict = {"healthy": None, "reachable": None}
        try:
            with open_response(request, "Loki", timeout=TIMEOUT_SECONDS) as response:
                evidence["status_code"] = response.status
                body = response.read(LIMIT + 1)
                if response.status != 200 or len(body) > LIMIT or body.strip() != b"ready":
                    raise ServiceError("Unrecognized Loki readiness response")
                evidence.update(reachable=True, healthy=True)
        except ServiceError as error:
            if error.details.get("status_code") == 503:
                # Loki answered and reports a component not ready. Keep its reason out.
                evidence.update(reachable=True, healthy=False, status_code=503)
            else:
                evidence.update(error=str(error), code=error.code, **error.details)
        evidence["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
        return evidence

"""Read-only Grafana and Loki health probes. Neither endpoint needs credentials.

- Grafana GET /api/health answers 200 with {"database": "ok", ...}, or 503
  when its database is unreachable.
- Loki GET /ready answers 200 with "ready", or 503 with a reason while it is
  starting or a component is not ready. The reason text is never forwarded.
- Loki's read API (labels, label values, query_range) serves investigations.
  It is read-only by design. Queries are bounded in time range, entries,
  line length and response size.
"""

import json
import re
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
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


QUERY_LIMIT = 8 * 1024 * 1024
QUERY_TIMEOUT_SECONDS = 20
MAX_LINE = 2000


def _loki_error(error: HTTPError) -> dict:
    # Loki explains rejected LogQL in plain text, such as a parse error position. It echoes only the query.
    try:
        text = error.read(2000).decode("utf-8", "replace").strip()
    except OSError:
        return {}
    return {"reason": " ".join(text.split())[:400]} if text else {}


def _iso(nanoseconds: str) -> str:
    return datetime.fromtimestamp(int(nanoseconds) / 1e9, UTC).isoformat(timespec="milliseconds")


class LokiReader:
    """Read-only access to Loki's query API for investigations."""

    def __init__(self, origin: str):
        self.origin = origin

    def _get(self, path: str, params: dict) -> dict:
        url = f"{self.origin}{path}?{urllib.parse.urlencode(params)}" if params else f"{self.origin}{path}"
        request = urllib.request.Request(url)
        with open_response(request, "Loki", timeout=QUERY_TIMEOUT_SECONDS, error_details=_loki_error) as response:
            body = response.read(QUERY_LIMIT + 1)
        if len(body) > QUERY_LIMIT:
            raise ServiceError("Loki response too large; narrow the query or time range")
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise ServiceError("Invalid response from Loki") from None
        if not isinstance(data, dict) or data.get("status") != "success":
            raise ServiceError("Unrecognized Loki response")
        return data["data"]

    def labels(self, start: int, end: int, values_per_label: int = 50) -> dict:
        window = {"start": start, "end": end}
        names = self._get("/loki/api/v1/labels", window)
        if not isinstance(names, list):
            raise ServiceError("Unrecognized Loki response")
        labels = {}
        for name in [n for n in names if isinstance(n, str)][:50]:
            values = self._get(f"/loki/api/v1/label/{urllib.parse.quote(name, safe='')}/values", window)
            values = [v for v in values if isinstance(v, str)] if isinstance(values, list) else []
            labels[name] = {"values": values[:values_per_label], "count": len(values)}
        return {"labels": labels, "window_start": _iso(str(start)), "window_end": _iso(str(end))}

    def query_range(self, query: str, start: int, end: int, limit: int, direction: str, step: str) -> dict:
        params = {"query": query, "start": start, "end": end, "limit": limit, "direction": direction}
        if step:
            params["step"] = step
        data = self._get("/loki/api/v1/query_range", params)
        kind, result = data.get("resultType"), data.get("result")
        if not isinstance(result, list):
            raise ServiceError("Unrecognized Loki response")
        if kind == "streams":
            streams, entries = [], []
            for stream in result:
                labels = stream.get("stream") if isinstance(stream, dict) else None
                if not isinstance(labels, dict):
                    continue
                streams.append(labels)
                for value in stream.get("values") or []:
                    if isinstance(value, list) and len(value) >= 2 and isinstance(value[1], str):
                        line = value[1] if len(value[1]) <= MAX_LINE else value[1][:MAX_LINE] + " …"
                        entries.append({"time": _iso(value[0]), "stream": len(streams) - 1, "line": line})
            # Chronological, so the model reads the incident in order.
            entries.sort(key=lambda entry: entry["time"])
            return {"type": "logs", "streams": streams, "entries": entries, "count": len(entries),
                    "limit_reached": len(entries) >= limit}
        if kind == "matrix":
            series = [{"metric": item.get("metric"), "values": [[_iso(str(int(float(t) * 1e9))), v]
                                                               for t, v in item.get("values") or []]}
                      for item in result if isinstance(item, dict)]
            return {"type": "metric", "series": series, "count": len(series)}
        raise ServiceError(f"Unsupported Loki result type {kind!r}")

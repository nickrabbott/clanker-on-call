"""Read-only Calibre-Web Automated reachability. No login.

Calibre-Web has no health endpoint. GET /login on the direct LAN origin
must answer 200 with a page that identifies itself as Calibre-Web, so an
unrelated app on the same port cannot pass. Page content is never returned.
"""

import time
import urllib.request

from .errors import ServiceError
from .http import open_response

LIMIT = 256 * 1024
TIMEOUT_SECONDS = 5


class CalibreWebClient:
    def __init__(self, origin: str):
        self.origin = origin

    def probe_health(self) -> dict:
        request = urllib.request.Request(f"{self.origin}/login")
        start = time.monotonic()
        evidence: dict = {"healthy": None, "reachable": None}
        try:
            with open_response(request, "Calibre-Web", timeout=TIMEOUT_SECONDS) as response:
                evidence["status_code"] = response.status
                body = response.read(LIMIT + 1)
                if response.status != 200 or len(body) > LIMIT or b"calibre" not in body.lower():
                    raise ServiceError("Unrecognized Calibre-Web login page")
                evidence.update(reachable=True, healthy=True)
        except ServiceError as error:
            status = error.details.get("status_code")
            if type(status) is int and status >= 500:
                # The server answered with an application error.
                evidence.update(reachable=True, healthy=False, status_code=status)
            else:
                evidence.update(error=str(error), code=error.code, **error.details)
        evidence["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
        return evidence

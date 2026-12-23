"""Read-only HDHomeRun discovery diagnostics."""

import json
import re
import time
import urllib.request

from .errors import ServiceError
from .http import open_response


class HdHomerunClient:
    def __init__(self, ip: str):
        self.ip = ip

    def probe_health(self) -> dict:
        """Verify discovery without forwarding device credentials or identifiers."""
        request = urllib.request.Request(f"http://{self.ip}/discover.json")
        start = time.monotonic()
        evidence = {"healthy": None, "reachable": None}
        try:
            with open_response(request, "HDHomeRun", timeout=5) as response:
                evidence["status_code"] = response.status
                limit = 1024 * 1024
                body = response.read(limit + 1)
                if response.status != 200 or len(body) > limit:
                    raise ServiceError("Unexpected HDHomeRun discovery response")
                try:
                    device = json.loads(body)
                except (ValueError, RecursionError):
                    raise ServiceError("Invalid HDHomeRun discovery JSON") from None
                if not isinstance(device, dict):
                    raise ServiceError("Invalid HDHomeRun discovery response")
                device_id = device.get("DeviceID")
                count = device.get("TunerCount")
                if not isinstance(device_id, str) or not re.fullmatch(r"[0-9A-Fa-f]{8}", device_id):
                    raise ServiceError("Unrecognized HDHomeRun device")
                evidence["reachable"] = True
                if type(count) is not int or count < 0:
                    raise ServiceError("Invalid HDHomeRun tuner count")
                evidence.update(healthy=count > 0, tuner_count=count)
        except ServiceError as error:
            evidence.update(error=str(error), code=error.code, **error.details)
        evidence["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
        return evidence

"""Fixed TrueNAS SCALE 24.10 REST reads over a pinned TLS connection."""

import hashlib
import hmac
import http.client
import json
import re
import ssl
from contextlib import closing
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter


class _App(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    name: str
    state: str
    version: str
    human_version: str
    upgrade_available: bool
    custom_app: bool


_apps = TypeAdapter(list[_App])


class _PinMismatch(Exception):
    pass


class _PinnedConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, pin):
        # The configured leaf digest authenticates this self-signed endpoint.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        super().__init__(host, port, context=context, timeout=5)
        self.pin = pin

    def connect(self):
        super().connect()
        digest = hashlib.sha256(self.sock.getpeercert(binary_form=True)).digest()
        if not hmac.compare_digest(digest, self.pin):
            self.close()
            raise _PinMismatch


class TrueNasClient:
    def __init__(self, url: str, fingerprint: str, key: str):
        origin = urlsplit(url)
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.path not in ("", "/") or origin.query or origin.fragment or origin.port == 0):
            raise ValueError("Invalid TrueNAS HTTPS origin")
        if not re.fullmatch(r"(?:[a-fA-F0-9]{2}:){31}[a-fA-F0-9]{2}|[a-fA-F0-9]{64}", fingerprint):
            raise ValueError("Invalid SHA-256 fingerprint")
        if not key.isascii() or not key.isprintable() or not key.strip():
            raise ValueError("Invalid API key")
        self.host, self.port = origin.hostname, origin.port
        self.pin = bytes.fromhex(fingerprint.replace(":", ""))
        self._key = key

    def _read(self, path: str) -> dict:
        try:
            with closing(_PinnedConnection(self.host, self.port, self.pin)) as conn:
                conn.request("GET", "/api/v2.0/" + path, headers={"Authorization": f"Bearer {self._key}"})
                with conn.getresponse() as response:
                    if response.status != 200:
                        return {"error": f"TrueNAS HTTP {response.status}", "status_code": response.status}
                    limit = 2 * 1024 * 1024
                    body = response.read(limit + 1)
                    if len(body) > limit:
                        return {"error": "TrueNAS response too large"}
            data = json.loads(body)
            if path == "system/state":
                if data not in ("READY", "BOOTING", "SHUTTING_DOWN"):
                    raise ValueError
                return {"state": data, "healthy": data == "READY"}
            apps = _apps.validate_python(data)
            return {"apps": [app.model_dump() for app in apps], "count": len(apps)}
        except _PinMismatch:
            return {"error": "TrueNAS certificate fingerprint mismatch", "code": "pin_mismatch"}
        except TimeoutError:
            return {"error": "TrueNAS request timed out", "code": "service_timeout_error"}
        except (OSError, http.client.HTTPException):
            return {"error": "TrueNAS connection failed", "code": "service_connection_error"}
        except (ValueError, RecursionError):
            return {"error": "Invalid TrueNAS response"}

    def probe_health(self) -> dict:
        return self._read("system/state")

    def apps(self) -> dict:
        return self._read("app")

    def updates(self) -> dict:
        result = self.apps()
        if "error" in result:
            return result
        updates = [app for app in result["apps"] if app["upgrade_available"]]
        return {"apps": updates, "count": len(updates)}

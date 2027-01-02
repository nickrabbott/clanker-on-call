"""Read-only Nginx Proxy Manager probes. No admin credentials.

NPM has two planes that fail independently:

- The admin API (default port 81, plain HTTP) answers GET /api/ without login.
- The OpenResty proxy (443) serves every proxied host. A TLS handshake that
  presents one configured hostname (SNI) proves the proxy is serving and
  yields that host's certificate expiry. Upstream health is out of scope:
  each service keeps its own checks.
"""

import json
import socket
import ssl
import time
import urllib.parse
import urllib.request

from clanker_on_call.tools.sanitize import hide_secrets, redact

from . import npm_reads
from .errors import ServiceAuthenticationError, ServiceError
from .http import open_response, translate_transport_error
from .reviewed import ReviewedReads

SERVICE = "Nginx Proxy Manager"
STATUS_LIMIT = 64 * 1024
TIMEOUT_SECONDS = 5

# OpenSSL verify codes worth naming. Everything else is "untrusted".
VERIFY_CODES = {
    9: "tls_cert_not_yet_valid",
    10: "tls_cert_expired",
    62: "tls_hostname_mismatch",
}
VERIFY_MESSAGES = {
    "tls_cert_not_yet_valid": "Certificate not yet valid",
    "tls_cert_expired": "Certificate expired",
    "tls_hostname_mismatch": "Certificate does not match the configured hostname",
    "tls_untrusted": "Certificate not trusted",
}


def _version(value) -> str | None:
    """Accept only {"major": int, "minor": int, "revision": int}."""
    if not isinstance(value, dict):
        return None
    parts = [value.get("major"), value.get("minor"), value.get("revision")]
    if all(type(part) is int and 0 <= part < 10000 for part in parts):
        return ".".join(str(part) for part in parts)
    return None


class NpmClient:
    def __init__(self, ip: str, admin_port: int = 81, server_name: str | None = None,
                 tls_port: int = 443, cert_min_days: float = 14):
        self.ip = ip
        self.admin_port = admin_port
        self.server_name = server_name
        self.tls_port = tls_port
        self.cert_min_days = cert_min_days

    def probe_admin(self) -> dict:
        """Unauthenticated status endpoint. Healthy when NPM reports status OK."""
        request = urllib.request.Request(f"http://{self.ip}:{self.admin_port}/api/",
                                         headers={"Accept": "application/json"})
        start = time.monotonic()
        evidence: dict = {"healthy": None, "reachable": None}
        try:
            with open_response(request, SERVICE, timeout=TIMEOUT_SECONDS) as response:
                evidence["status_code"] = response.status
                body = response.read(STATUS_LIMIT + 1)
                if response.status != 200 or len(body) > STATUS_LIMIT:
                    raise ServiceError("Unexpected Nginx Proxy Manager status response")
                try:
                    data = json.loads(body)
                except (ValueError, RecursionError):
                    raise ServiceError("Invalid Nginx Proxy Manager status JSON") from None
                if not isinstance(data, dict) or not isinstance(data.get("status"), str):
                    raise ServiceError("Unrecognized Nginx Proxy Manager status response")
                evidence["reachable"] = True
                evidence["healthy"] = data["status"] == "OK"
                version = _version(data.get("version"))
                if version:
                    evidence["version"] = version
        except ServiceError as error:
            evidence.update(error=str(error), code=error.code, **error.details)
        evidence["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
        return evidence

    def probe_proxy(self) -> dict:
        """Verified TLS handshake with SNI. Never sends an HTTP request."""
        start = time.monotonic()
        evidence: dict = {"healthy": None, "reachable": None}
        if not self.server_name:
            evidence.update(error="No proxy hostname configured", code="not_configured")
            return evidence
        try:
            context = ssl.create_default_context()
            with socket.create_connection((self.ip, self.tls_port), timeout=TIMEOUT_SECONDS) as raw:
                with context.wrap_socket(raw, server_hostname=self.server_name) as tls:
                    certificate = tls.getpeercert()
                    tls_version = tls.version()
            evidence["reachable"] = True
            if not certificate:
                raise ValueError("No peer certificate")
            expires = ssl.cert_time_to_seconds(certificate["notAfter"])
            days = round((expires - time.time()) / 86400, 1)
            evidence.update(healthy=days >= self.cert_min_days, cert_days=days,
                            cert_min_days=self.cert_min_days)
            if tls_version:
                evidence["tls_version"] = tls_version
        # The order matters: both SSL errors are subclasses of OSError.
        except ssl.SSLCertVerificationError as error:
            # The proxy answered and presented a certificate clients would reject.
            code = VERIFY_CODES.get(error.verify_code, "tls_untrusted")
            evidence.update(healthy=False, reachable=True, code=code, error=VERIFY_MESSAGES[code])
        except ssl.SSLError as error:
            if error.reason == "TLSV1_UNRECOGNIZED_NAME":
                # NPM is up but no longer serves this hostname.
                evidence.update(healthy=False, reachable=True, code="tls_unrecognized_name",
                                error="Proxy does not serve the configured hostname")
            else:
                evidence.update(error="TLS handshake failed", code="tls_handshake_failed")
        except OSError as error:
            failure = translate_transport_error(error, SERVICE)
            evidence.update(error=str(failure), code=failure.code)
        except (KeyError, TypeError, ValueError):
            evidence.update(healthy=None, error="Unreadable certificate expiry", code="tls_invalid")
        evidence["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
        return evidence


NPM_READS = ReviewedReads(
    npm_reads.ALLOWED, npm_reads.ACTIONS, npm_reads.CREDENTIALS, npm_reads.MEDIA,
    "/nginx/proxy-hosts, /nginx/certificates, /logs/sources, /logs/tail, /audit-log, /reports/hosts, "
    "/nginx/access-lists, /nginx/streams and /settings")
READ_LIMIT = 8 * 1024 * 1024


class NpmReader:
    """Reviewed GET reads of NPM's API. The only other request is the fixed login that issues a token."""

    def __init__(self, ip: str, admin_port: int, email: str, password: str):
        self.base = f"http://{ip}:{admin_port}/api"
        self.email, self.password = email, password
        self._token: str | None = None

    def _login(self) -> str:
        body = json.dumps({"identity": self.email, "secret": self.password}).encode()
        request = urllib.request.Request(f"{self.base}/tokens", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        with open_response(request, SERVICE, timeout=TIMEOUT_SECONDS, error_details=_npm_error) as response:
            data = json.loads(response.read(STATUS_LIMIT))
        if not isinstance(data, dict) or not isinstance(data.get("token"), str):
            raise ServiceError("Unrecognized Nginx Proxy Manager login response")
        return data["token"]

    def _get(self, url: str) -> tuple[str, bytes]:
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}",
                                                       "Accept": "application/json"})
        with open_response(request, SERVICE, timeout=20, error_details=_npm_error) as response:
            return response.headers.get("Content-Type") or "", response.read(READ_LIMIT + 1)

    def read(self, path: str, params: dict) -> dict:
        if reason := NPM_READS.refusal(path, params):
            return {"error": reason, "code": "refused"}
        query = urllib.parse.urlencode({k: str(v).lower() if type(v) is bool else v for k, v in params.items()})
        url = self.base + urllib.parse.quote(path, safe="/:@,()&!+") + (f"?{query}" if query else "")
        if self._token is None:
            self._token = self._login()
        try:
            kind, body = self._get(url)
        except ServiceAuthenticationError:
            # Tokens expire; log in again once.
            self._token = self._login()
            kind, body = self._get(url)
        if len(body) > READ_LIMIT:
            return {"error": "Nginx Proxy Manager response over 8 MiB; add parameters such as lines"}
        secrets = (self.password, self._token or "")
        if "json" in kind:
            try:
                return {"data": hide_secrets(json.loads(body))}
            except (ValueError, RecursionError):
                raise ServiceError("Invalid Nginx Proxy Manager JSON") from None
        lines = body.decode("utf-8", "replace").splitlines()
        return {"data": {"lines": [redact(line[:2000], secrets) for line in lines]}}


def _npm_error(error) -> dict:
    # NPM explains refusals as {"error": {"message": ...}}. The message names the problem, not the input.
    try:
        data = json.loads(error.read(2000))
        message = data.get("error", {}).get("message") if isinstance(data, dict) else None
    except (OSError, ValueError, AttributeError):
        return {}
    return {"reason": str(message)[:300]} if message else {}

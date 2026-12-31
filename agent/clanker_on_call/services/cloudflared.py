"""Read-only Cloudflare Tunnel status from the Cloudflare API.

cloudflared only connects outbound, so the tunnel is observed from Cloudflare's
side: GET /accounts/{account}/cfd_tunnel/{tunnel} with a token limited to
reading tunnels. The origin is fixed and both IDs are validated, so no setting
can redirect the request or the token. Only the status and the number of
active edge connections are returned. The public origin IP, data center
codes, tunnel name and connector details are never forwarded.
"""

import json
import re
import time
import urllib.request

from .errors import ServiceError
from .http import open_response

API = "https://api.cloudflare.com/client/v4"
LIMIT = 256 * 1024
TIMEOUT_SECONDS = 10
STATES = ("healthy", "degraded", "down", "inactive")
ACCOUNT = re.compile(r"[0-9a-f]{32}")
TUNNEL = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class CloudflareTunnelClient:
    def __init__(self, account_id: str, tunnel_id: str, token: str):
        account_id, tunnel_id = account_id.lower(), tunnel_id.lower()
        if not ACCOUNT.fullmatch(account_id):
            raise ValueError("Invalid Cloudflare account ID")
        if not TUNNEL.fullmatch(tunnel_id):
            raise ValueError("Invalid Cloudflare tunnel ID")
        if not token.isascii() or not token.isprintable() or not token.strip() or " " in token:
            raise ValueError("Invalid Cloudflare API token")
        self.url = f"{API}/accounts/{account_id}/cfd_tunnel/{tunnel_id}"
        self._token = token

    def probe_tunnel(self) -> dict:
        request = urllib.request.Request(self.url, headers={
            "Authorization": f"Bearer {self._token}", "Accept": "application/json"})
        start = time.monotonic()
        evidence: dict = {"healthy": None, "reachable": None}
        try:
            with open_response(request, "Cloudflare API", timeout=TIMEOUT_SECONDS) as response:
                evidence["status_code"] = response.status
                body = response.read(LIMIT + 1)
                if response.status != 200 or len(body) > LIMIT:
                    raise ServiceError("Unexpected Cloudflare API response")
                try:
                    data = json.loads(body)
                except (ValueError, RecursionError):
                    raise ServiceError("Invalid Cloudflare API JSON") from None
                result = data.get("result") if isinstance(data, dict) and data.get("success") is True else None
                if not isinstance(result, dict) or result.get("status") not in STATES:
                    raise ServiceError("Unrecognized Cloudflare tunnel response")
                connections = result.get("connections")
                if not isinstance(connections, list) or not all(isinstance(c, dict) for c in connections):
                    raise ServiceError("Unrecognized Cloudflare tunnel connections")
                # A connection waiting to reconnect is not serving traffic.
                active = sum(1 for c in connections if c.get("is_pending_reconnect") is not True)
                status = result["status"]
                evidence.update(reachable=True, healthy=status == "healthy", tunnel_status=status,
                                edge_connections=active)
        except ServiceError as error:
            evidence.update(error=str(error), code=error.code, **error.details)
        evidence["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
        return evidence

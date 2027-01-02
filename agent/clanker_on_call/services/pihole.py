"""Read-only Pi-hole probes.

DNS health needs no credentials. Pi-hole's job is answering DNS, so the probe
sends real queries over UDP:

- pi.hole is answered by Pi-hole itself, so it proves FTL is serving.
- A test domain (default example.com) proves upstream forwarding works.
- An optional known-blocked domain proves blocking is effective.

Statistics support both Pi-hole APIs. Neither offers read-only credentials.

- v5: GET /admin/api.php?summaryRaw with the API token from Settings > API. v5
  answers an unauthorized request with [] rather than 401, and its counts run
  since midnight. The token travels in the URL, so the Pi-hole's own web
  server may log it.
- v6: POST /api/auth with an app password, fixed GET reads, then DELETE
  /api/auth so sessions never accumulate. Counts cover the last 24 hours.

Top domains, clients and query logs are never requested.
"""

import json
import secrets
import socket
import struct
import time
import urllib.parse
import urllib.request

from .errors import ServiceError
from .http import open_response, translate_transport_error

DNS_TIMEOUT = 3
API_TIMEOUT = 5
LIMIT = 256 * 1024
NOERROR, SERVFAIL, NXDOMAIN = 0, 2, 3
BLOCKING_STATES = ("enabled", "disabled", "failed", "unknown")


# DNS wire format, only what a health probe needs (RFC 1035).

def _encode_name(name: str) -> bytes:
    encoded = bytearray()
    for label in name.rstrip(".").split("."):
        raw = label.encode("ascii")
        if not 0 < len(raw) < 64:
            raise ValueError("Invalid DNS name")
        encoded += bytes([len(raw)]) + raw
    return bytes(encoded + b"\0")


def build_query(ident: int, name: str) -> bytes:
    """One A question with recursion desired."""
    header = struct.pack("!HHHHHH", ident, 0x0100, 1, 0, 0, 0)
    return header + _encode_name(name) + struct.pack("!HH", 1, 1)


def _skip_name(data: bytes, offset: int) -> int:
    for _ in range(128):
        if offset >= len(data):
            raise ValueError("Truncated DNS name")
        length = data[offset]
        if length == 0:
            return offset + 1
        if length & 0xC0 == 0xC0:
            if offset + 2 > len(data):
                raise ValueError("Truncated DNS pointer")
            return offset + 2
        if length & 0xC0:
            raise ValueError("Invalid DNS label")
        offset += 1 + length
    raise ValueError("DNS name too long")


def parse_response(data: bytes, ident: int) -> tuple[int, list[str]]:
    """Return the response code and any IPv4 answers. Raise on anything malformed."""
    if len(data) < 12:
        raise ValueError("Short DNS response")
    rid, flags, questions, answers, _, _ = struct.unpack("!HHHHHH", data[:12])
    if rid != ident or not flags & 0x8000 or (flags >> 11) & 0xF != 0 or questions != 1:
        raise ValueError("Unexpected DNS response")
    offset = _skip_name(data, 12) + 4
    addresses = []
    for _ in range(answers):
        offset = _skip_name(data, offset)
        if offset + 10 > len(data):
            raise ValueError("Truncated DNS answer")
        rtype, rclass, _, length = struct.unpack("!HHIH", data[offset:offset + 10])
        offset += 10
        if offset + length > len(data):
            raise ValueError("Truncated DNS data")
        if rtype == 1 and rclass == 1 and length == 4:
            addresses.append(socket.inet_ntoa(data[offset:offset + 4]))
        offset += length
    return flags & 0xF, addresses


def resolve(ip: str, name: str, port: int = 53, timeout: float = DNS_TIMEOUT) -> tuple[int, list[str], float]:
    """Send one query and wait for the matching reply. Returns code, addresses and milliseconds."""
    ident = secrets.randbelow(65536)
    query = build_query(ident, name)
    start = time.monotonic()
    deadline = start + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        # A connected UDP socket only accepts replies from the Pi-hole's address and port.
        sock.connect((ip, port))
        sock.send(query)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            sock.settimeout(remaining)
            data = sock.recv(4096)
            try:
                code, addresses = parse_response(data, ident)
            except ValueError:
                continue  # Ignore stray or malformed datagrams until the deadline.
            return code, addresses, round((time.monotonic() - start) * 1000, 2)


class PiholeDns:
    def __init__(self, ip: str, test_domain: str = "example.com", blocked_domain: str | None = None,
                 port: int = 53):
        self.ip = ip
        self.test_domain = test_domain
        self.blocked_domain = blocked_domain
        self.port = port

    def _blocked(self, code: int, addresses: list[str]) -> bool:
        """Pi-hole blocks with NXDOMAIN, an empty answer, 0.0.0.0 or its own address."""
        if code == NXDOMAIN or (code == NOERROR and not addresses):
            return True
        return code == NOERROR and all(address in ("0.0.0.0", self.ip) for address in addresses)

    def probe_dns(self) -> dict:
        evidence: dict = {"healthy": None, "reachable": None}
        try:
            code, addresses, _ = resolve(self.ip, "pi.hole", self.port)
        except (OSError, TimeoutError) as error:
            failure = translate_transport_error(error, "Pi-hole DNS")
            evidence.update(error=str(failure), code=failure.code)
            return evidence
        evidence.update(reachable=True, local_ok=code == NOERROR and bool(addresses))
        try:
            code, addresses, elapsed = resolve(self.ip, self.test_domain, self.port)
            evidence.update(upstream_ok=code == NOERROR and bool(addresses), upstream_ms=elapsed,
                            upstream_rcode=code)
        except (OSError, TimeoutError):
            # Pi-hole answered pi.hole, so a missing upstream answer is a forwarding failure.
            evidence.update(upstream_ok=False, upstream_rcode=None)
        evidence["blocking_ok"] = None
        if self.blocked_domain:
            try:
                code, addresses, _ = resolve(self.ip, self.blocked_domain, self.port)
                evidence["blocking_ok"] = self._blocked(code, addresses)
            except (OSError, TimeoutError):
                evidence["blocking_ok"] = False
        evidence["healthy"] = (evidence["local_ok"] and evidence["upstream_ok"]
                               and evidence["blocking_ok"] is not False)
        return evidence


def _count(value) -> int:
    if type(value) is not int or value < 0:
        raise ServiceError("Unrecognized Pi-hole statistics")
    return value


class PiholeApi:
    """Pi-hole statistics. v6 sends the password only to POST /api/auth. v5 sends its token per read."""

    def __init__(self, origin: str, password: str | None, gravity_max_days: float = 14, version: int = 6):
        if version not in (5, 6):
            raise ValueError("Unsupported Pi-hole API version")
        self.origin = origin
        self._password = password
        self.gravity_max_days = gravity_max_days
        self.version = version

    def _call(self, method: str, path: str, sid: str | None = None, body: dict | None = None):
        headers = {"Accept": "application/json"}
        if sid:
            headers["X-FTL-SID"] = sid
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        request = urllib.request.Request(f"{self.origin}{path}", data=data, headers=headers, method=method)
        with open_response(request, "Pi-hole API", timeout=API_TIMEOUT) as response:
            raw = response.read(LIMIT + 1)
            if method == "DELETE":
                return None
            if response.status != 200 or len(raw) > LIMIT:
                raise ServiceError("Unexpected Pi-hole API response")
            try:
                return json.loads(raw)
            except (ValueError, RecursionError):
                raise ServiceError("Invalid Pi-hole API JSON") from None

    def read_v5(self, query: str):
        """GET one query string built by v5_query, with the password as auth when one is set."""
        if self._password:
            query += "&" + urllib.parse.urlencode({"auth": self._password})
        request = urllib.request.Request(f"{self.origin}/admin/api.php?{query}", headers={"Accept": "application/json"})
        with open_response(request, "Pi-hole API", timeout=API_TIMEOUT) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ServiceError("Pi-hole response over 8 MiB; ask for fewer queries")
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise ServiceError("Invalid Pi-hole API JSON") from None

    def _login(self) -> str:
        try:
            data = self._call("POST", "/api/auth", body={"password": self._password})
        except ServiceError as error:
            if error.details.get("status_code") == 404:
                raise ServiceError("Pi-hole v6 API not found (v5 is not supported)") from None
            raise
        session = data.get("session") if isinstance(data, dict) else None
        sid = session.get("sid") if isinstance(session, dict) else None
        if not isinstance(session, dict) or session.get("valid") is not True or not isinstance(sid, str) or not sid:
            raise ServiceError("Pi-hole login refused")
        return sid

    def _logout(self, sid: str):
        try:
            self._call("DELETE", "/api/auth", sid)
        except ServiceError:
            pass  # The session expires on its own. Never let logout hide the reading.

    def stats(self) -> dict:
        evidence: dict = {"healthy": None, "reachable": None}
        sid = None
        try:
            if self.version == 5:
                evidence.update(reachable=True, **self._parse_v5(self._summary_v5()))
                return evidence
            if self._password:
                sid = self._login()
            blocking = self._call("GET", "/api/dns/blocking", sid)
            summary = self._call("GET", "/api/stats/summary", sid)
            evidence.update(reachable=True, **self._parse(blocking, summary))
        except ServiceError as error:
            evidence.update(error=str(error), code=error.code, **error.details)
        finally:
            if sid:
                self._logout(sid)
        return evidence

    def _summary_v5(self):
        query = "summaryRaw"
        if self._password:
            query += "&" + urllib.parse.urlencode({"auth": self._password})
        try:
            data = self._call("GET", "/admin/api.php?" + query)
        except ServiceError as error:
            if error.details.get("status_code") == 404:
                raise ServiceError("Pi-hole v5 API not found (set PIHOLE_API_VERSION=6 for v6)") from None
            raise
        if data == []:
            # v5 signals a missing or wrong token with an empty list.
            raise ServiceError("Pi-hole API token rejected or required")
        return data

    def _parse_v5(self, data) -> dict:
        if not isinstance(data, dict) or data.get("status") not in ("enabled", "disabled"):
            raise ServiceError("Unrecognized Pi-hole statistics")
        gravity = data.get("gravity_last_updated")
        updated = gravity.get("absolute") if isinstance(gravity, dict) else None
        exists = gravity.get("file_exists") if isinstance(gravity, dict) else None
        return self._reading(data["status"], None, _count(data.get("dns_queries_today")),
                             _count(data.get("ads_blocked_today")), _count(data.get("domains_being_blocked")),
                             _count(updated) if exists is True else 0, "today")

    def _reading(self, state, timer, total, blocked, domains, updated, window) -> dict:
        # A list that has never been built has no age. Treat it as stale.
        age = round((time.time() - updated) / 86400, 1) if updated else None
        fresh = age is not None and age <= self.gravity_max_days
        return {
            "healthy": state == "enabled" and fresh and domains > 0,
            "blocking": state,
            "blocking_timer": None if timer is None else round(timer),
            "queries": total,
            "blocked": blocked,
            "window": window,
            "percent_blocked": round(blocked / total * 100, 1) if total else 0.0,
            "list_domains": domains,
            "gravity_age_days": age,
            "gravity_max_days": self.gravity_max_days,
        }

    def _parse(self, blocking, summary) -> dict:
        state = blocking.get("blocking") if isinstance(blocking, dict) else None
        timer = blocking.get("timer") if isinstance(blocking, dict) else None
        queries = summary.get("queries") if isinstance(summary, dict) else None
        gravity = summary.get("gravity") if isinstance(summary, dict) else None
        if (state not in BLOCKING_STATES or not isinstance(queries, dict) or not isinstance(gravity, dict)):
            raise ServiceError("Unrecognized Pi-hole statistics")
        total, blocked = _count(queries.get("total")), _count(queries.get("blocked"))
        domains, updated = _count(gravity.get("domains_being_blocked")), _count(gravity.get("last_update"))
        if timer is not None and (isinstance(timer, bool) or not isinstance(timer, (int, float)) or timer < 0):
            raise ServiceError("Unrecognized Pi-hole blocking timer")
        return self._reading(state, timer, total, blocked, domains, updated, "24 h")


# Pi-hole v5 serves every command from /admin/api.php, and takes actions such as ?disable and ?list=...&add=
# as GET parameters, unauthenticated when no web password is set. So the query string is built here from
# fixed read commands and typed options; the model never supplies parameter names.
V5_READS = {
    "summary": "Totals for today: queries, blocked, percent, clients, gravity size and status.",
    "overTimeData10mins": "Queries and blocked queries per 10 minutes over the last 24 hours.",
    "topItems": "Most queried and most blocked domains.",
    "topClients": "Clients with the most queries.",
    "getForwardDestinations": "Upstream DNS servers and their share of queries.",
    "getQueryTypes": "Share of A, AAAA, PTR and other query types.",
    "getCacheInfo": "DNS cache size, insertions and evictions.",
    "recentBlocked": "The most recently blocked domain.",
    "getAllQueries": "Individual queries with time, type, domain, client, status and reply, newest last.",
    "getClientNames": "Known clients and their names.",
    "overTimeDataClients": "Queries per client per 10 minutes over the last 24 hours.",
    "list": "Entries of one domain list: black, white, regex_black or regex_white.",
    "versions": "Installed Pi-hole, web and FTL versions.",
}
LISTS = ("black", "white", "regex_black", "regex_white")


def v5_query(command: str, count: int | None = None, since: int | None = None, until: int | None = None,
             client: str = "", domain: str = "", domain_list: str = "") -> str:
    """The exact query string for one read command. Raises ValueError for anything else."""
    if command not in V5_READS:
        raise ValueError(f"Not a reviewed read. Commands: {', '.join(V5_READS)}")
    params: list[tuple[str, str]] = []
    if command in ("topItems", "topClients"):
        params.append((command, str(count or 10)))
    elif command == "getAllQueries":
        params.append(("getAllQueries", str(count or 100)))
        if since is not None and until is not None:
            params += [("from", str(since)), ("until", str(until))]
        if client:
            params.append(("client", client))
        if domain:
            params.append(("domain", domain))
    elif command == "list":
        if domain_list not in LISTS:
            raise ValueError(f"list needs domain_list: one of {', '.join(LISTS)}")
        params.append(("list", domain_list))
    else:
        params.append((command, ""))
    return "&".join(f"{urllib.parse.quote(k)}={urllib.parse.quote(v, safe='')}" if v else urllib.parse.quote(k)
                    for k, v in params)


"""Fixed TrueNAS SCALE 24.10 REST operations over a pinned TLS connection."""

import hashlib
import hmac
import http.client
import json
import re
import ssl
from collections.abc import Callable
from contextlib import closing
from urllib.parse import quote, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter

from clanker_on_call.services import truenas_reads
from clanker_on_call.tools.sanitize import redact


class _App(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    name: str
    state: str
    version: str
    human_version: str
    upgrade_available: bool
    custom_app: bool
    latest_version: str | None = None
    image_updates_available: bool | None = None


class _Container(BaseModel):
    model_config = ConfigDict(strict=True)
    service_name: str
    state: str


class _Workloads(BaseModel):
    model_config = ConfigDict(strict=True)
    containers: int
    container_details: list[_Container]


class _Upgrade(BaseModel):
    model_config = ConfigDict(strict=True)
    latest_version: str
    latest_human_version: str
    upgrade_version: str
    upgrade_human_version: str
    changelog: str | None = None


_apps = TypeAdapter(list[_App])


POOL_STATES = ("ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "UNAVAIL", "REMOVED")


def _pool(row: dict) -> dict:
    """Keep pool name, state, health, usage and the last scan. No disks, paths or topology."""
    if (not isinstance(row.get("name"), str) or not row["name"] or row.get("status") not in POOL_STATES
            or type(row.get("healthy")) is not bool):
        raise ValueError
    pool = {"name": row["name"], "status": row["status"], "healthy": row["healthy"], "used_percent": None}
    size, allocated = row.get("size"), row.get("allocated")
    # Offline pools can report null sizes. Usage is then unknown, not zero.
    if type(size) is int and type(allocated) is int and size > 0 and 0 <= allocated <= size:
        pool["used_percent"] = round(allocated / size * 100, 1)
    scan = row.get("scan")
    if (isinstance(scan, dict) and scan.get("function") in ("SCRUB", "RESILVER")
            and scan.get("state") in ("SCANNING", "FINISHED", "CANCELED")
            and type(scan.get("errors")) is int and scan["errors"] >= 0):
        pool["scan"] = {"function": scan["function"], "state": scan["state"], "errors": scan["errors"]}
    return pool


# Broad reads. The API key may be full admin, so this code is the only barrier: GET only, and only the
# reviewed reads in truenas_reads.py. TrueNAS serves some actions as GET, so GET alone is not enough.
READ_PATH = r"^[a-z0-9_]+(?:/[a-z0-9_.:@-]+){0,7}$"
READ_FILTER = r"^[a-z0-9_.]{1,64}$"
READ_LIMIT = 8 * 1024 * 1024
_ID = "{id_}"
SECRET_FIELD = re.compile(r"(?i)pass(word|wd|phrase)?$|pass(word|wd|phrase)_|pwd|secret|token|api_?key|"
                          r"private_?key|privatekey|bindpw|credential|keytab|hash$|^key$|^otp|psk|community|"
                          r"^attributes$")


def _endpoint(path: str) -> str:
    """The OpenAPI path a concrete path calls: the segment after id/ becomes {id_}."""
    parts = path.split("/")
    return "/".join(_ID if index and parts[index - 1] == "id" else part for index, part in enumerate(parts))


def refused_read(path: str) -> str | None:
    if not re.fullmatch(READ_PATH, path) or ".." in path:
        return "Path must be an API path such as pool, pool/dataset or system/info"
    endpoint = _endpoint(path)
    if endpoint in truenas_reads.CREDENTIALS:
        return "Returns credentials and is never read"
    if endpoint in truenas_reads.ACTIONS:
        return "Changes state despite being a GET, so it is never called"
    if endpoint not in truenas_reads.ALLOWED:
        section = path.split("/", 1)[0]
        nearby = sorted(p for p in truenas_reads.ALLOWED if p == section or p.startswith(section + "/"))
        return ("Not a reviewed read. " + (f"Reads under {section}: {', '.join(nearby[:40])}" if nearby
                                           else "Top-level reads include pool, disk, alert/list, app, vm, service, "
                                                "interface, system/info, sharing/nfs and replication."))
    return None


def hide_secrets(value):
    """Replace secret-named fields' values. Flags and numbers stay, so 'password_disabled: true' still reads."""
    if isinstance(value, dict):
        return {key: "[redacted]" if SECRET_FIELD.search(key) and isinstance(value[key], (str, list, dict))
                and value[key] else hide_secrets(value[key]) for key in value}
    if isinstance(value, list):
        return [hide_secrets(item) for item in value]
    return value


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

    def read(self, path: str, filters: dict | None = None) -> dict:
        """GET one API path with optional equality filters. Returns parsed JSON with secret fields hidden."""
        if reason := refused_read(path):
            return {"error": reason, "code": "refused"}
        filters = filters or {}
        if len(filters) > 5 or not all(isinstance(k, str) and re.fullmatch(READ_FILTER, k) for k in filters) \
                or not all(type(v) in (str, int, bool) for v in filters.values()):
            return {"error": "Up to five filters of field name to text, number or flag", "code": "refused"}
        query = urlencode({k: str(v).lower() if type(v) is bool else v for k, v in filters.items()})
        target = "/api/v2.0/" + quote(path, safe="/._-") + (f"?{query}" if query else "")
        try:
            with closing(_PinnedConnection(self.host, self.port, self.pin)) as conn:
                conn.request("GET", target, headers={"Authorization": f"Bearer {self._key}"})
                with conn.getresponse() as response:
                    body = response.read(READ_LIMIT + 1)
                    if response.status != 200:
                        detail = redact(body[:300].decode(errors="replace"), (self._key,))
                        return {"error": f"TrueNAS HTTP {response.status}", "status_code": response.status,
                                "detail": detail}
            if len(body) > READ_LIMIT:
                return {"error": "TrueNAS response over 8 MiB; add filters or read a narrower path"}
            return {"data": hide_secrets(json.loads(body))}
        except _PinMismatch:
            return {"error": "TrueNAS certificate fingerprint mismatch", "code": "pin_mismatch"}
        except TimeoutError:
            return {"error": "TrueNAS request timed out", "code": "service_timeout_error"}
        except (OSError, http.client.HTTPException) as error:
            return {"error": f"TrueNAS connection failed: {type(error).__name__}", "code": "service_error"}
        except ValueError:
            return {"error": "TrueNAS returned invalid JSON", "code": "invalid_response"}

    def redeploy_jellyfin(self, ready: Callable[[], bool]) -> dict:
        """Submit exactly one app.redeploy job. No model-selected app or payload."""
        return self._request("app/redeploy", ready=ready)

    def vms(self, names: frozenset[str] | None, expected: frozenset[str] | None) -> dict:
        """Filter inventory before any guest data reaches observers or model tools."""
        result = self._request("vm", names=names)
        if "error" in result:
            return result
        for guest in result["vms"]:
            guest["expected_running"] = guest["autostart"] if expected is None else guest["name"] in expected
        wanted = names or expected or frozenset()
        result["missing"] = sorted(wanted - {guest["name"] for guest in result["vms"]})
        return result

    def pools(self, names: frozenset[str] | None) -> dict:
        """Filter by configured names before any pool data reaches observers or model tools."""
        result = self._request("pool", names=names)
        if "error" in result:
            return result
        result["missing"] = sorted((names or frozenset()) - {pool["name"] for pool in result["pools"]})
        return result

    def upgrade_jellyfin(self, version: str, ready: Callable[[], bool]) -> dict:
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
            raise ValueError("Invalid catalog version")
        return self._request("app/upgrade", ready=ready, version=version)

    def start_vm(self, vm_id: int, ready: Callable[[], bool]) -> dict:
        if type(vm_id) is not int or vm_id <= 0:
            raise ValueError("Invalid VM ID")
        return self._request("vm/start", vm_id=vm_id, ready=ready)

    def _request(self, path: str, *, ready=None, app=None, job_id=None, names=None, vm_id=None, version=None) -> dict:
        try:
            with closing(_PinnedConnection(self.host, self.port, self.pin)) as conn:
                headers = {"Authorization": f"Bearer {self._key}"}
                if path == "app/redeploy":
                    conn.connect()
                    if not ready():
                        return {"error": "Playback check expired", "outcome": "not started"}
                    headers["Content-Type"] = "application/json"
                    conn.request("POST", "/api/v2.0/app/redeploy", body=b'"jellyfin"', headers=headers)
                elif path == "app/upgrade":
                    conn.connect()
                    if not ready():
                        return {"error": "Approval expired", "outcome": "not started"}
                    headers["Content-Type"] = "application/json"
                    body = json.dumps({"app_name": "jellyfin", "options": {"app_version": version}}).encode()
                    conn.request("POST", "/api/v2.0/app/upgrade", body=body, headers=headers)
                elif path == "vm/start":
                    conn.connect()
                    if not ready():
                        return {"error": "VM check expired", "outcome": "not started"}
                    headers["Content-Type"] = "application/json"
                    conn.request("POST", f"/api/v2.0/vm/id/{vm_id}/start", body=b"{}", headers=headers)
                elif path == "app/upgrade_summary":
                    headers["Content-Type"] = "application/json"
                    body = json.dumps({"app_name": app, "options": {}}).encode()
                    conn.request("POST", "/api/v2.0/app/upgrade_summary", body=body, headers=headers)
                elif path == "core/get_jobs":
                    conn.request("GET", f"/api/v2.0/core/get_jobs?id={job_id}&limit=1", headers=headers)
                else:
                    conn.request("GET", "/api/v2.0/" + path, headers=headers)
                with conn.getresponse() as response:
                    if response.status != 200 and not (path in ("app/redeploy", "vm/start", "app/upgrade") and response.status == 202):
                        return {"error": f"TrueNAS HTTP {response.status}", "status_code": response.status}
                    limit = 2 * 1024 * 1024
                    body = response.read(limit + 1)
                    if len(body) > limit:
                        return {"error": "TrueNAS response too large"}
            if path == "vm/start" and body.strip() in (b"", b"null", b"true"):
                return {"outcome": "accepted", "verification": "pending"}
            data = json.loads(body)
            if path in ("app/redeploy", "app/upgrade"):
                if type(data) is not int or data <= 0:
                    raise ValueError
                return {"outcome": "accepted", "job_id": data, "verification": "pending"}
            if path == "vm/start":
                return {"outcome": "unconfirmed"}
            if path == "vm":
                if not isinstance(data, list):
                    raise ValueError
                guests = {}
                for row in data:
                    if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                        raise ValueError
                    name = row["name"]
                    if names is not None and name not in names:
                        continue
                    status = row.get("status")
                    if (not name or name in guests or type(row.get("id")) is not int
                            or type(row.get("autostart")) is not bool or not isinstance(status, dict)
                            or status.get("state") not in ("RUNNING", "STOPPED", "SUSPENDED")):
                        raise ValueError
                    guests[name] = {"id": row["id"], "name": name, "state": status["state"],
                                    "autostart": row["autostart"]}
                return {"vms": list(guests.values()), "count": len(guests)}
            if path == "pool":
                if not isinstance(data, list):
                    raise ValueError
                pools = {}
                for row in data:
                    if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                        raise ValueError
                    if names is not None and row["name"] not in names:
                        continue
                    if row["name"] in pools:
                        raise ValueError
                    pools[row["name"]] = _pool(row)
                return {"pools": list(pools.values()), "count": len(pools)}
            if path == "system/state":
                if data not in ("READY", "BOOTING", "SHUTTING_DOWN"):
                    raise ValueError
                return {"state": data, "healthy": data == "READY"}
            if path == "core/get_jobs":
                if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
                    return {"error": "App job unavailable"}
                job = data[0]
                if job.get("id") != job_id or job.get("method") not in (
                    "app.start", "app.stop", "app.redeploy", "app.upgrade", "app.update", "app.rollback"
                ):
                    return {"error": "App job unavailable"}
                if job.get("state") not in ("WAITING", "RUNNING", "SUCCESS", "FAILED", "ABORTED"):
                    raise ValueError
                return {"job_id": job_id, "method": job["method"], "state": job["state"]}
            if path == "app/upgrade_summary":
                summary = _Upgrade.model_validate(data).model_dump()
                if notes := summary["changelog"]:
                    notes = redact(notes, (self._key,))
                    summary["changelog"] = notes[:2000]
                    summary["changelog_truncated"] = len(notes) > 2000
                return summary
            if app is not None:
                if not isinstance(data, list):
                    raise ValueError
                rows = [r for r in data if isinstance(r, dict) and r.get("name") == app]
                if len(rows) != 1:
                    return {"error": "App unavailable"}
                result = _App.model_validate(rows[0]).model_dump()
                workloads = rows[0].get("active_workloads")
                result["active_workloads"] = None
                if workloads is not None and workloads != {}:
                    result["active_workloads"] = _Workloads.model_validate(workloads).model_dump()
                return result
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
        return self._request("system/state")

    def apps(self) -> dict:
        return self._request("app")

    def app_status(self, app: str) -> dict:
        return self._request("app", app=app)

    def upgrade_preview(self, app: str) -> dict:
        return self._request("app/upgrade_summary", app=app)

    def update_details(self, app: str) -> dict:
        current = self.app_status(app)
        if "error" in current:
            return current
        current.pop("active_workloads")
        if not current["upgrade_available"]:
            return current
        preview = self.upgrade_preview(app)
        return {**current, **preview}

    def job_status(self, job_id: int) -> dict:
        return self._request("core/get_jobs", job_id=job_id)

    def updates(self) -> dict:
        result = self.apps()
        if "error" in result:
            return result
        updates = [app for app in result["apps"] if app["upgrade_available"] or app["image_updates_available"]]
        return {"apps": updates, "count": len(updates)}

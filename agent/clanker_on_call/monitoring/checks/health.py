"""Check that a service is up."""

import time

from clanker_on_call.monitoring.checks.runner import Reading
from clanker_on_call.monitoring.measurements import CONDITIONS, Measurement
from clanker_on_call.services.vm import UbuntuMcpClient
from clanker_on_call.services.hdhomerun import HdHomerunClient
from clanker_on_call.services.nginx import NpmClient
from clanker_on_call.services.calibre import CalibreWebClient
from clanker_on_call.services.cloudflared import CloudflareTunnelClient
from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.observability import GrafanaClient, LokiClient, LokiReader, PrometheusReader
from clanker_on_call.services.pihole import PiholeApi, PiholeDns


class HdHomerunProbe:
    name = "hdhomerun"

    def __init__(self, client: HdHomerunClient):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_health()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        summary = f"{evidence['tuner_count']} tuners reported · {evidence['duration_ms']} ms"
        measurements = (
            Measurement("latency", evidence["duration_ms"], "ms"),
            Measurement("tuners", evidence["tuner_count"], "count", target=1, direction="min"),
        )
        return Reading(evidence["healthy"], summary, measurements)


class NpmAdminProbe:
    name = "npm-admin"

    def __init__(self, client: NpmClient):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_admin()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        state = "Status OK" if evidence["healthy"] else "Status not OK"
        summary = f"{state} · {evidence['duration_ms']} ms"
        return Reading(evidence["healthy"], summary, (Measurement("latency", evidence["duration_ms"], "ms"),))


class NpmProxyProbe:
    """A handshake for one hostname. Upstream outages belong to that service's checks."""

    name = "npm-proxy"

    def __init__(self, client: NpmClient):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_proxy()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        latency = Measurement("latency", evidence["duration_ms"], "ms")
        if "cert_days" not in evidence:
            # Definite TLS failure such as an expired cert or an unserved hostname.
            return Reading(False, f"{evidence['error']} · {evidence['duration_ms']} ms", (latency,))
        days = Measurement("cert_days", evidence["cert_days"], "d",
                           target=evidence["cert_min_days"], direction="min")
        summary = (f"TLS OK · certificate {evidence['cert_days']:g} d left · "
                   f"{evidence['cert_min_days']:g} d target · {evidence['duration_ms']} ms")
        return Reading(evidence["healthy"], summary, (latency, days))


class GrafanaProbe:
    name = "grafana"

    def __init__(self, client: GrafanaClient):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_health()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        state = "Database OK" if evidence["healthy"] else "Database failing"
        summary = f"{state} · {evidence['duration_ms']} ms"
        return Reading(evidence["healthy"], summary, (Measurement("latency", evidence["duration_ms"], "ms"),))


class LokiProbe:
    name = "loki"

    def __init__(self, client: LokiClient):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_ready()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        state = "Ready" if evidence["healthy"] else "Not ready"
        summary = f"{state} · {evidence['duration_ms']} ms"
        return Reading(evidence["healthy"], summary, (Measurement("latency", evidence["duration_ms"], "ms"),))


TUNNEL_CONDITIONS = {"healthy": "Healthy", "degraded": "Degraded", "down": "Unhealthy", "inactive": "Unhealthy"}


class CloudflaredProbe:
    """Cloudflare's view of the tunnel. Anything but healthy fails."""

    name = "cloudflared"

    def __init__(self, client: CloudflareTunnelClient):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_tunnel()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        count = evidence["edge_connections"]
        status = evidence["tunnel_status"]
        noun = "edge connection" if count == 1 else "edge connections"
        summary = f"Tunnel {status} · {count} {noun}"
        measurements = (Measurement("edge_connections", count, "count", target=1, direction="min"),)
        return Reading(evidence["healthy"], summary, measurements, TUNNEL_CONDITIONS[status])


class CalibreWebProbe:
    name = "calibre-web"

    def __init__(self, client: CalibreWebClient):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_health()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        state = "Login page served" if evidence["healthy"] else f"HTTP {evidence['status_code']}"
        summary = f"{state} · {evidence['duration_ms']} ms"
        return Reading(evidence["healthy"], summary, (Measurement("latency", evidence["duration_ms"], "ms"),))


class PiholeDnsProbe:
    """Local answer proves FTL. Upstream and optional blocking answers prove the rest."""

    name = "pihole"

    def __init__(self, client: PiholeDns):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_dns()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        if not evidence["local_ok"]:
            return Reading(False, "pi.hole not answered", (), "Unhealthy")
        parts = []
        measurements = ()
        if evidence["upstream_ok"]:
            parts.append(f"Upstream resolving · {evidence['upstream_ms']:g} ms")
            measurements = (Measurement("latency", evidence["upstream_ms"], "ms"),)
        else:
            parts.append("Upstream not resolving")
        if evidence["blocking_ok"] is True:
            parts.append("blocking effective")
        elif evidence["blocking_ok"] is False:
            parts.append("test domain not blocked")
        condition = "Healthy" if evidence["healthy"] else "Degraded"
        return Reading(evidence["healthy"], " · ".join(parts), measurements, condition)


class PiholeBlockingProbe:
    """Blocking enabled with fresh lists. A paused or stale Pi-hole still answers DNS."""

    name = "pihole-blocking"

    def __init__(self, client: PiholeApi):
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.stats()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        age = evidence["gravity_age_days"]
        lists = "lists never built" if age is None else f"lists {age:g} d old"
        summary = (f"Blocking {evidence['blocking']} · {evidence['list_domains']:,} list domains · "
                   f"{evidence['percent_blocked']:g}% blocked ({evidence['window']}) · {lists}")
        measurements = [Measurement("percent_blocked", evidence["percent_blocked"], "%"),
                        Measurement("list_domains", evidence["list_domains"], "count", target=1, direction="min")]
        if age is not None:
            measurements.append(Measurement("gravity_age", age, "d", target=evidence["gravity_max_days"],
                                            direction="max"))
        condition = "Healthy" if evidence["healthy"] else "Degraded"
        return Reading(evidence["healthy"], summary, tuple(measurements), condition)


class JellyfinProbe:
    """Distinguish inconclusive HTTP or network failures from reported ill health."""

    name = "jellyfin"

    def __init__(self, client, name="jellyfin"):
        self.name = name
        self.client = client

    def check(self) -> Reading:
        evidence = self.client.probe_health()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence.get("error", "Unrecognized health response"))
        summary = f"{evidence['body']} · {evidence['duration_ms']} ms"
        latency = Measurement("latency", evidence["duration_ms"], "ms")
        # The HTTPS probe can report "HTTP 503" instead of a Jellyfin state.
        condition = evidence["body"] if evidence["body"] in CONDITIONS else None
        return Reading(evidence["healthy"], summary, (latency,), condition)


class TrueNasProbe:
    name = "truenas"

    def __init__(self, client):
        self.client = client

    def check(self) -> tuple[bool, str]:
        result = self.client.probe_health()
        if "error" in result:
            raise RuntimeError(result["error"])
        return result["healthy"], result["state"]


def pool_condition(pools) -> str:
    states = {pool["status"] for pool in pools}
    if states - {"ONLINE", "DEGRADED"}:
        return "Unhealthy"
    if "DEGRADED" in states or not all(pool["healthy"] for pool in pools):
        return "Degraded"
    return "Healthy"


def scan_phrase(pool) -> str | None:
    """Describe the last scrub or resilver in words. None when TrueNAS reported no usable scan."""
    scan = pool.get("scan")
    if not scan:
        return None
    kind = scan["function"].lower()
    if scan["state"] == "SCANNING":
        return "resilvering" if kind == "resilver" else "scrub running"
    if scan["state"] == "CANCELED":
        return f"last {kind} canceled"
    if scan["errors"]:
        return f"last {kind} found {scan['errors']} errors"
    return f"last {kind} clean"


def pool_line(pool, state: str | None = None) -> str:
    parts = [pool["name"] + (f" {state}" if state else "")]
    if pool["used_percent"] is not None:
        parts.append(f"{pool['used_percent']:g}% used")
    if phrase := scan_phrase(pool):
        parts.append(phrase)
    return " · ".join(parts)


class TrueNasPoolsProbe:
    """ZFS pool state, TrueNAS health flag and capacity. A degraded pool fails."""

    name = "truenas-pools"

    def __init__(self, client, names: frozenset[str] | None, max_used: float):
        self.client = client
        self.names = names
        self.max_used = max_used

    def check(self) -> Reading:
        result = self.client.pools(self.names)
        if "error" in result:
            raise RuntimeError(result["error"])
        if result["missing"]:
            raise RuntimeError("Configured pool missing")
        pools = result["pools"]
        if not pools:
            raise RuntimeError("No pools discovered")
        problems = []
        for pool in pools:
            used = pool["used_percent"]
            if pool["status"] != "ONLINE":
                problems.append(pool_line(pool, pool["status"]))
            elif not pool["healthy"]:
                problems.append(pool_line(pool, "unhealthy"))
            elif used is not None and used > self.max_used:
                problems.append(pool_line(pool, "over limit"))
        usage = [pool["used_percent"] for pool in pools if pool["used_percent"] is not None]
        measurements = ()
        if usage:
            fullest = max(usage)
            measurements = (Measurement("pool_used", fullest, "%", target=self.max_used, direction="max"),)
        limit = f"limit {self.max_used:g}%"
        if problems:
            summary = "; ".join(problems) + f" · {limit}"
        elif len(pools) <= 3:
            # Few pools fit on a card. Describe each one.
            summary = "; ".join(pool_line(pool) for pool in pools) + f" · {limit}"
        elif usage:
            summary = f"{len(pools)} pools ONLINE · fullest {max(usage):g}% used · {limit}"
        else:
            summary = f"{len(pools)} pools ONLINE · usage unavailable"
        return Reading(not problems, summary, measurements, pool_condition(pools))


def vm_detail(guest):
    return f"{guest['name']} {guest['state']} (ID {guest['id']})"


def stopped_vm_summary(guest):
    detail = vm_detail({**guest, "state": "STOPPED"})
    return f"truenas-vms failing. Latest check: {detail}"


class TrueNasVmsProbe:
    verification = None
    name = "truenas-vms"

    def __init__(self, client, names: frozenset[str] | None, expected: frozenset[str] | None):
        self.client = client
        self.names = names
        self.expected = expected

    def check(self) -> tuple[bool, str]:
        result = self.client.vms(self.names, self.expected)
        if "error" in result or result["missing"]:
            raise RuntimeError(result.get("error", "Configured VM missing"))
        guests = result["vms"]
        failures = [g for g in guests if g["expected_running"] and g["state"] != "RUNNING"]
        pending = self.verification(self.name) if self.verification else None
        if pending:
            target = [g for g in guests if stopped_vm_summary(g) == pending.baseline]
            if len(target) != 1:
                raise RuntimeError("Cannot verify original VM identity")
            if target[0]["state"] != "RUNNING" and target[0] not in failures:
                failures.append(target[0])
        detail = ", ".join(vm_detail(g) for g in failures or guests)
        return not failures, detail or "No VMs discovered"


class UbuntuHostProbe:
    """Disk, memory, systemd units and clock sync on the VM. A pending reboot is shown, not failed."""

    name = "ubuntu-host"

    def __init__(self, client: UbuntuMcpClient, disk_max: float, memory_min: float):
        self.client = client
        self.disk_max = disk_max
        self.memory_min = memory_min

    def check(self) -> Reading:
        host = self.client.host_status()
        problems = []
        measured = [disk for disk in host["disks"] if "used_percent" in disk]
        for disk in host["disks"]:
            if disk.get("error") == "not mounted":
                problems.append(f"{disk['mount']} not mounted")
            elif "used_percent" in disk and disk["used_percent"] > self.disk_max:
                problems.append(f"{disk['mount']} {disk['used_percent']:g}% used")
        memory = host["memory_available_percent"]
        if memory is not None and memory < self.memory_min:
            problems.append(f"memory {memory:g}% available")
        if host["system_state"] == "degraded" or (host["failed_units"] or 0) > 0:
            count = host["failed_units"]
            problems.append(f"{count} failed units" if count else "systemd degraded")
        if host["time_synchronized"] is False:
            problems.append("clock not synchronized")
        load = host["load"][0] / host["cpus"]
        days = host["uptime_seconds"] / 86400
        measurements = []
        if measured:
            fullest = max(measured, key=lambda disk: disk["used_percent"])
            measurements.append(Measurement("disk_used", fullest["used_percent"], "%",
                                            target=self.disk_max, direction="max"))
        if memory is not None:
            measurements.append(Measurement("memory_available", memory, "%",
                                            target=self.memory_min, direction="min"))
        measurements += [Measurement("load_per_cpu", round(load, 2), "count"),
                         Measurement("uptime", round(days, 1), "d")]
        if problems:
            summary = "; ".join(problems)
        else:
            parts = [f"Up {days:.1f} d", f"load {load:.2f}/CPU"]
            if memory is not None:
                parts.append(f"memory {memory:g}% available")
            if measured:
                parts.append(f"fullest disk {fullest['mount']} {fullest['used_percent']:g}%")
            summary = " · ".join(parts)
        if host["reboot_required"]:
            summary += " · reboot pending"
        return Reading(not problems, summary, tuple(measurements), "Degraded" if problems else "Healthy")


class UbuntuMcpProbe:
    name = "ubuntu-mcp"

    def __init__(self, client: UbuntuMcpClient):
        self.client = client

    def check(self) -> tuple[bool, str]:
        self.client.check_connection()
        return True, "MCP session initialized"


METRICS_STALE_SECONDS = 300
LOGS_QUIET_SECONDS = 3600


class PrometheusProbe:
    name = "prometheus"

    def __init__(self, reader: PrometheusReader):
        self.reader = reader

    def check(self) -> Reading:
        evidence = self.reader.probe_ready()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        state = "Ready" if evidence["healthy"] else "Not ready"
        return Reading(evidence["healthy"], f"{state} · {evidence['duration_ms']} ms",
                       (Measurement("latency", evidence["duration_ms"], "ms"),))


class MetricsFreshProbe:
    """Every host that sent metrics in the last hour must have sent one in the last five minutes.

    Catches a stopped shipper, which otherwise looks like a quiet system: metrics just stop.
    """

    name = "metrics-fresh"
    QUERY = "time() - max by (host) (max_over_time(timestamp(up)[1h:1m]))"

    def __init__(self, reader: PrometheusReader):
        self.reader = reader

    def check(self) -> Reading:
        try:
            result = self.reader.query(self.QUERY, None, int(time.time()), 0)
        except ServiceError as error:
            raise RuntimeError(str(error)) from None
        ages = {}
        for series in result.get("series") or []:
            host = (series.get("metric") or {}).get("host") or "unlabelled"
            try:
                ages[host] = float(series["value"])
            except (KeyError, TypeError, ValueError):
                continue
        if not ages:
            return Reading(False, "No metrics received in the last hour")
        stale = sorted(host for host, age in ages.items() if age > METRICS_STALE_SECONDS)
        oldest = max(ages.values())
        summary = (f"Stale: {', '.join(stale)} · newest sample {oldest / 60:.0f} min old" if stale
                   else f"{len(ages)} host{'s' if len(ages) != 1 else ''} reporting · oldest {oldest:.0f} s")
        return Reading(not stale, summary, (Measurement("oldest_sample", round(oldest), "s", METRICS_STALE_SECONDS, "max"),))


class LogsFreshProbe:
    """Every log job seen in the last day must have sent a line in the last hour."""

    name = "logs-fresh"

    def __init__(self, reader: LokiReader):
        self.reader = reader

    def check(self) -> Reading:
        now = time.time_ns()
        try:
            labels = self.reader.labels(now - 86_400 * 10**9, now)
            jobs = set((labels["labels"].get("job") or {}).get("values") or [])
            recent = self.reader.query_range('sum by (job) (count_over_time({job=~".+"}[1h]))',
                                             now - LOGS_QUIET_SECONDS * 10**9, now, 100, "backward", "1h")
        except ServiceError as error:
            raise RuntimeError(str(error)) from None
        if not jobs:
            return Reading(False, "No logs received in the last day")
        active = {(series.get("metric") or {}).get("job") for series in recent.get("series") or []
                  if any(float(value) > 0 for _, value in series.get("values") or [])}
        quiet = sorted(jobs - active)
        summary = (f"Quiet for an hour: {', '.join(quiet)}" if quiet
                   else f"{len(jobs)} log job{'s' if len(jobs) != 1 else ''} arriving")
        return Reading(not quiet, summary, (Measurement("quiet_jobs", len(quiet), "jobs", 0, "max"),))

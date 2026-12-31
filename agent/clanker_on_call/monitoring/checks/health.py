"""Check that a service is up."""

from clanker_on_call.monitoring.checks.runner import Reading
from clanker_on_call.monitoring.measurements import CONDITIONS, Measurement
from clanker_on_call.services.vm import UbuntuMcpClient
from clanker_on_call.services.hdhomerun import HdHomerunClient
from clanker_on_call.services.nginx import NpmClient
from clanker_on_call.services.observability import GrafanaClient, LokiClient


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


class UbuntuMcpProbe:
    name = "ubuntu-mcp"

    def __init__(self, client: UbuntuMcpClient):
        self.client = client

    def check(self) -> tuple[bool, str]:
        self.client.check_connection()
        return True, "MCP session initialized"

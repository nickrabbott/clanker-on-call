"""Check that a service is up."""

from clanker_on_call.services.vm import UbuntuMcpClient
from clanker_on_call.services.hdhomerun import HdHomerunClient


class HdHomerunProbe:
    name = "hdhomerun"

    def __init__(self, client: HdHomerunClient):
        self.client = client

    def check(self) -> tuple[bool, str]:
        evidence = self.client.probe_health()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence["error"])
        return evidence["healthy"], f"{evidence['tuner_count']} tuners reported · {evidence['duration_ms']} ms"


class JellyfinProbe:
    """Distinguish inconclusive HTTP or network failures from reported ill health."""

    name = "jellyfin"

    def __init__(self, client, name="jellyfin"):
        self.name = name
        self.client = client

    def check(self):
        evidence = self.client.probe_health()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence.get("error", "Unrecognized health response"))
        return evidence["healthy"], f"{evidence['body']} · {evidence['duration_ms']} ms"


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

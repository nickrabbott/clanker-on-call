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


class UbuntuMcpProbe:
    name = "ubuntu-mcp"

    def __init__(self, client: UbuntuMcpClient):
        self.client = client

    def check(self) -> tuple[bool, str]:
        self.client.check_connection()
        return True, "MCP session initialized"

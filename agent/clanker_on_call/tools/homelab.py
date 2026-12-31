"""Read-only tools for cloudflared and Calibre-Web Automated."""

import asyncio

from pydantic import JsonValue

from clanker_on_call.services.calibre import CalibreWebClient
from clanker_on_call.services.cloudflared import CloudflareTunnelClient
from clanker_on_call.tools.registry import Arguments, ToolSpec


class CloudflaredReadyTool:
    spec = ToolSpec(
        name="get_cloudflared_health",
        description=(
            "Read the Cloudflare Tunnel status (healthy, degraded, down or inactive) and the number of "
            "active edge connections, as reported by the Cloudflare API. Null means unknown. "
            "This does not test Cloudflare Access, DNS or any proxied application."
        ),
    )

    def __init__(self, client: CloudflareTunnelClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_tunnel)


class CalibreWebHealthTool:
    spec = ToolSpec(
        name="get_calibre_web_health",
        description=(
            "Check that Calibre-Web Automated serves its login page on the LAN. Null means unknown. "
            "This does not test the library, ingest or downloads."
        ),
    )

    def __init__(self, client: CalibreWebClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_health)

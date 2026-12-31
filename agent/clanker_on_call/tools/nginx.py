"""Read-only Nginx Proxy Manager tools. One per plane, matching the checks."""

import asyncio

from pydantic import JsonValue

from clanker_on_call.services.nginx import NpmClient
from clanker_on_call.tools.registry import Arguments, ToolSpec


class NpmAdminHealthTool:
    spec = ToolSpec(
        name="get_npm_admin_health",
        description=(
            "Check the Nginx Proxy Manager admin API status endpoint. Null means unknown. "
            "The admin API can fail while proxied routes keep working, and the reverse."
        ),
    )

    def __init__(self, client: NpmClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_admin)


class NpmProxyHealthTool:
    spec = ToolSpec(
        name="get_npm_proxy_health",
        description=(
            "Check that the Nginx Proxy Manager proxy completes a verified TLS handshake for one "
            "configured hostname and report days until its certificate expires. Null means unknown. "
            "This does not test upstream services or other proxied hosts."
        ),
    )

    def __init__(self, client: NpmClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_proxy)

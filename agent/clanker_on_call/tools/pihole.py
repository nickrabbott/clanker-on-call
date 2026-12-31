"""Read-only Pi-hole tools. No query logs, clients or top domains."""

import asyncio

from pydantic import JsonValue

from clanker_on_call.services.pihole import PiholeApi, PiholeDns
from clanker_on_call.tools.registry import Arguments, ToolSpec


class PiholeDnsTool:
    spec = ToolSpec(
        name="get_pihole_dns",
        description=(
            "Query Pi-hole over DNS: pi.hole (answered locally by FTL), a test domain (upstream forwarding) "
            "and optionally a known-blocked domain (blocking effective). Null means unknown. "
            "If Pi-hole answers locally but not upstream, suspect upstream DNS or internet access."
        ),
    )

    def __init__(self, client: PiholeDns):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_dns)


class PiholeStatsTool:
    spec = ToolSpec(
        name="get_pihole_stats",
        description=(
            "Read Pi-hole blocking state, query and blocked counts (window is 'today' on v5, '24 h' on v6), "
            "blocklist domain count and blocklist age. Null means unknown. No query logs, clients or domains."
        ),
    )

    def __init__(self, client: PiholeApi):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.stats)

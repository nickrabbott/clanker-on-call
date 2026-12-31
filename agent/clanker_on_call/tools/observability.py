"""Read-only Grafana and Loki tools."""

import asyncio

from pydantic import JsonValue

from clanker_on_call.services.observability import GrafanaClient, LokiClient
from clanker_on_call.tools.registry import Arguments, ToolSpec


class GrafanaHealthTool:
    spec = ToolSpec(
        name="get_grafana_health",
        description=(
            "Check Grafana's health endpoint, including whether its database is reachable. "
            "Null means unknown. This does not test dashboards, data sources or alerting."
        ),
    )

    def __init__(self, client: GrafanaClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_health)


class LokiReadyTool:
    spec = ToolSpec(
        name="get_loki_health",
        description=(
            "Check whether Loki reports itself ready to ingest and query logs. Null means unknown. "
            "This does not show whether log shippers are sending data."
        ),
    )

    def __init__(self, client: LokiClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_ready)

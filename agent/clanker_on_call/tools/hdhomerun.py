"""Read-only HDHomeRun tool."""

import asyncio

from pydantic import JsonValue

from clanker_on_call.services.hdhomerun import HdHomerunClient
from clanker_on_call.tools.registry import Arguments, ToolSpec


class HdHomerunHealthTool:
    spec = ToolSpec(
        name="get_hdhomerun_health",
        description=(
            "Check HDHomeRun discovery and reported tuner count. Null means unknown. "
            "This does not test signal, playback or free tuner slots."
        ),
    )

    def __init__(self, client: HdHomerunClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_health)

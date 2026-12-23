from pydantic import JsonValue
from clanker_on_call.tools.registry import Arguments, ToolSpec


class FakeJellyfinHealthTool:
    spec = ToolSpec(
        name="get_jellyfin_health",
        description="fake jellyfin tool spec, accepts no tool arguments",
    )

    def __init__(self, healthy: bool):
        self.healthy = healthy

    async def execute(self, arguments: Arguments) -> JsonValue:
        return {"healthy": self.healthy}
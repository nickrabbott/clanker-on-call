from collections import deque

from clanker_on_call.agent.models import Context, Turn
from clanker_on_call.tools.registry import ToolSpec


class ScriptedModel:
    """Replay predetermined turns. Any unexpected extra request fails the test."""

    def __init__(self, *turns: Turn) -> None:
        self.turns = deque(turns)
        self.requests: list[tuple[Context, tuple[ToolSpec, ...], int]] = []

    async def generate(
        self, context: Context, tools: tuple[ToolSpec, ...], *, max_output_tokens: int
    ) -> Turn:
        self.requests.append((context, tools, max_output_tokens))
        if not self.turns:
            raise AssertionError("Unexpected model request")
        return self.turns.popleft()

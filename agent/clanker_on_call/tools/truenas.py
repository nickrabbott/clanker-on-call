"""No model-supplied URLs, paths, filters or credentials."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import JsonValue

from .registry import Arguments, ToolSpec


HEALTH = ToolSpec("get_truenas_health", "Read TrueNAS system readiness, excluding pool and app health.")
APPS = ToolSpec("get_truenas_apps", "List TrueNAS app states and installed versions. Stopped may be intentional.")
UPDATES = ToolSpec("get_truenas_app_updates", "List apps flagged for upgrade with installed versions only. No OS updates.")


@dataclass(frozen=True)
class TrueNasTool:
    spec: ToolSpec
    read: Callable[[], dict]

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.read)

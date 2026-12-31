"""Read-only Jellyfin diagnostics."""

import asyncio
from collections.abc import Callable

from pydantic import JsonValue

from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.jellyfin import JellyfinClient, JellyfinExternal
from clanker_on_call.tools.registry import Arguments, ToolSpec
from clanker_on_call.tools.xmltv import guide_coverage


async def _read(operation: Callable[[], dict]) -> JsonValue:
    """Run a blocking diagnostic and preserve client-sanitized failures as evidence."""
    try:
        return await asyncio.to_thread(operation)
    except ServiceError as error:
        return {"error": str(error), "code": error.code, **error.details}


class JellyfinHealthTool:
    spec = ToolSpec(
        name="get_jellyfin_health",
        description="Probe direct Jellyfin API health. Null health means the result is inconclusive.",
    )

    def __init__(self, client: JellyfinClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await _read(self.client.probe_health)


class JellyfinGuideCoverageTool:
    spec = ToolSpec(
        name="get_jellyfin_guide_coverage",
        description="Read the last listing and hours remaining for each monitored channel.",
    )

    def __init__(self, client: JellyfinClient, channels: list[str]):
        self.client = client
        self.channels = tuple(channels)

    def _coverage(self) -> dict:
        try:
            ends = self.client.guide_ends(self.channels)
        except (KeyError, ValueError):
            return {"error": "Invalid guide data or missing configured channel", "code": "guide_invalid"}
        return guide_coverage(ends)

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await _read(self._coverage)


class JellyfinRefreshStatusTool:
    spec = ToolSpec(
        name="get_jellyfin_refresh_status",
        description="Read the guide refresh task state, schedule and last execution result.",
    )

    def __init__(self, client: JellyfinClient):
        self.client = client

    def _status(self) -> dict:
        task = self.client.refresh_task()
        # Avoid forwarding arbitrary task metadata, exception text or stack traces.
        status = {key: task[key] for key in ("Key", "State", "CurrentProgressPercentage") if key in task}
        fields = ("Type", "TimeOfDayTicks", "DayOfWeek", "IntervalTicks", "MaxRuntimeTicks")
        status["Triggers"] = [
            {key: trigger[key] for key in fields if key in trigger}
            for trigger in task.get("Triggers") or []
        ]
        last = task.get("LastExecutionResult")
        status["LastExecutionResult"] = {
            key: last[key] for key in ("Status", "StartTimeUtc", "EndTimeUtc") if key in last
        } if last else None
        return status

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await _read(self._status)


class JellyfinPlaybackTool:
    spec = ToolSpec("get_jellyfin_playback", "Count Jellyfin sessions and occupied sessions, including paused playback.")

    def __init__(self, client: JellyfinClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        try:
            return await self.client.playback()
        except ServiceError as error:
            return {"error": str(error), **error.details}


class JellyfinRecordingsTool:
    spec = ToolSpec(
        "get_jellyfin_recordings",
        "Count Jellyfin DVR recordings in progress, recordings starting within the next 30 minutes "
        "including padding, and scheduled timers, with minutes until the next start. "
        "Restarting Jellyfin interrupts a recording. No titles or channels.",
    )

    def __init__(self, client: JellyfinClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        try:
            return await self.client.recordings()
        except ServiceError as error:
            return {"error": str(error), **error.details}


class JellyfinExternalHealthTool:
    spec = ToolSpec(
        "get_jellyfin_external_health",
        "Probe the user-facing HTTPS route from Clanker. Compare with direct Jellyfin health. "
        "A proxy error alone does not establish a Jellyfin failure.",
    )

    def __init__(self, client: JellyfinExternal):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await _read(self.client.probe_health)

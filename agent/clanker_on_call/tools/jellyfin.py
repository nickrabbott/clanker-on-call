"""Read-only Jellyfin diagnostics."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from pydantic import Field, JsonValue, field_validator

from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.jellyfin import JellyfinClient, JellyfinExternal
from clanker_on_call.tools.registry import Arguments, ToolSpec
from clanker_on_call.tools.sanitize import clean, fit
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


class JellyfinGetArguments(Arguments):
    path: str = Field(min_length=2, max_length=400, pattern=r"^(?:/[A-Za-z0-9 _.,:@'()&!+-]{1,200}){1,10}$",
                      description="API path such as /System/Info, /System/Logs, /System/ActivityLog/Entries, "
                                  "/ScheduledTasks, /Sessions, /Library/VirtualFolders, /LiveTv/Info, "
                                  "/LiveTv/Timers, /Plugins, /Items or /Items/{itemId}.")
    params: dict[Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{0,39}$")], str | int | bool] = Field(
        default_factory=dict, max_length=12,
        description="Query parameters the endpoint declares, such as {\"name\": \"log_20270101.log\"} for "
                    "/System/Logs/Log or {\"minDate\": \"2027-01-01T00:00:00Z\", \"limit\": 100} for activity. "
                    "A refused parameter lists the accepted ones.")
    limit: int = Field(200, ge=1, le=1000, description="Items of a list, or last lines of a log, to return.")
    offset: int = Field(0, ge=0, description="Items of a list to skip, for paging.")
    fields: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,64}$")]] = Field(
        default_factory=list, max_length=30, description="Top-level fields to keep in each item.")
    grep: str = Field("", max_length=200, description="Regular expression a log line must match.")

    @field_validator("grep")
    @classmethod
    def _compiles(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as error:
            raise ValueError(f"Invalid regular expression: {error}") from None
        return value


JELLYFIN_GET = ToolSpec(
    "jellyfin_get",
    "Read the Jellyfin API with GET: server info and storage, log files, activity log, scheduled tasks, sessions, "
    "devices, users, libraries and paths, live TV tuners, guide, timers and recordings, plugins and items. Log "
    "files return their last matching lines. Only reviewed reads and their declared parameters are allowed; a "
    "refused path lists the reads in its section. Secret fields are redacted.", JellyfinGetArguments)


@dataclass(frozen=True)
class JellyfinGetTool:
    read: Callable[..., dict]
    budget: int
    secrets: tuple[str, ...] = ()
    spec: ToolSpec = JELLYFIN_GET

    async def execute(self, arguments: Arguments) -> JsonValue:
        values = arguments.model_dump()
        try:
            result = await asyncio.to_thread(self.read, values["path"], values["params"], values["limit"],
                                             values["grep"])
        except ServiceError as error:
            return clean({"error": str(error), **error.details}, self.secrets)
        if "error" in result:
            return clean(result, self.secrets)
        data = clean(result["data"], self.secrets)
        fields = values["fields"]
        if isinstance(data, dict) and isinstance(data.get("lines"), list):
            output = {"path": values["path"], **data}
            return fit(output, self.budget, keep_end=True)
        # Jellyfin wraps most lists as {"Items": [...], "TotalRecordCount": n}.
        items, total = None, None
        if isinstance(data, list):
            items, total = data, len(data)
        elif isinstance(data, dict) and isinstance(data.get("Items"), list):
            items, total = data["Items"], data.get("TotalRecordCount", len(data["Items"]))
        if items is None:
            if fields and isinstance(data, dict):
                data = {k: data[k] for k in fields if k in data}
            return fit({"path": values["path"], "result": data}, self.budget, keep_end=False)
        start = values["offset"]
        page = items[start:start + values["limit"]]
        if fields:
            page = [{k: item[k] for k in fields if k in item} if isinstance(item, dict) else item for item in page]
        output = {"path": values["path"], "total": total, "offset": start, "items": page,
                  "more": start + len(page) < len(items)}
        fitted = fit(output, self.budget, keep_end=False)
        if isinstance(fitted.get("items"), list) and not fitted["items"] and page:
            fitted["hint"] = "Each item is larger than the result limit. Ask for fewer fields with fields."
        return fitted

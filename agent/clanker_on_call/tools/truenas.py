"""No model-supplied URLs, paths, filters or credentials."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import Field, JsonValue

from .registry import Arguments, ToolSpec


VMS = ToolSpec("get_truenas_vms", "List monitored VM IDs, names and power states. Use expected_running to assess stopped guests. Running does not establish guest readiness.")
HEALTH = ToolSpec("get_truenas_health", "Read TrueNAS system readiness, excluding pool and app health.")
APPS = ToolSpec("get_truenas_apps", "List TrueNAS app states and installed versions. Stopped may be intentional.")
POOLS = ToolSpec("get_truenas_pools", "List monitored ZFS pools with state, health flag, percent used and last scrub or resilver. No disk-level or SMART data.")
UPDATES = ToolSpec("get_truenas_app_updates", "List app and image update flags and available catalog versions. No OS updates.")


class AppArguments(Arguments):
    app: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,127}$", description="Exact installed app name")


class JobArguments(Arguments):
    job_id: int = Field(gt=0, le=2147483647, description="TrueNAS app job ID")


STATUS = ToolSpec("get_truenas_app_status", "Read one installed app and its container service states.", AppArguments)
DETAILS = ToolSpec("get_truenas_app_update_details", "Preview one app's upgrade and untrusted catalog changelog. Never installs.", AppArguments)
JOB = ToolSpec("get_truenas_job_status", "Read an app lifecycle job state. Success does not prove service health.", JobArguments)


@dataclass(frozen=True)
class TrueNasTool:
    spec: ToolSpec
    read: Callable[..., dict]

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.read, **arguments.model_dump())

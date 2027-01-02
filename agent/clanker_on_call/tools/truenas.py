"""No model-supplied URLs, paths, filters or credentials."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from pydantic import Field, JsonValue

from .registry import Arguments, ToolSpec
from .sanitize import clean, fit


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


class TrueNasGetArguments(Arguments):
    path: str = Field(min_length=1, max_length=200, pattern=r"^[a-z0-9_]+(?:/[a-z0-9_.:@-]+){0,7}$",
                      description="REST path under /api/v2.0/ without a leading slash, such as pool, pool/dataset, "
                                  "disk, alert/list, system/info, app, vm, service, interface, sharing/nfs, "
                                  "pool/snapshottask, replication, smart/test/results, core/get_jobs or pool/id/1.")
    filters: dict[Annotated[str, Field(pattern=r"^[a-z0-9_.]{1,64}$")], str | int | bool] = Field(
        default_factory=dict, max_length=5,
        description="Equality filters on top-level fields of a list, such as {\"name\": \"tank\"}.")
    fields: list[Annotated[str, Field(pattern=r"^[a-z0-9_.]{1,64}$")]] = Field(
        default_factory=list, max_length=30,
        description="Top-level fields to keep in each item, such as [\"name\", \"used\", \"available\"]. "
                    "Use when items are large.")
    limit: int = Field(50, ge=1, le=500, description="Items of a list to return.")
    offset: int = Field(0, ge=0, description="Items of a list to skip, for paging.")


GET = ToolSpec(
    "truenas_get",
    "Read any TrueNAS SCALE REST API path with GET: pools, datasets, disks, alerts, apps, VMs, services, network, "
    "shares, snapshots, replication, SMART results, jobs and system information. Only reviewed read endpoints are "
    "allowed; a refused path lists the allowed reads in its section. Secret fields are redacted.",
    TrueNasGetArguments)


# ZFS properties arrive as {"value", "rawvalue", "parsed", "source"}. The display value is enough.
_PROPERTY = {"value", "rawvalue", "parsed"}


def compact(value):
    if isinstance(value, dict):
        if _PROPERTY <= value.keys():
            return value["value"]
        result = {}
        for key, item in value.items():
            if key == "children" and isinstance(item, list) and all(isinstance(c, dict) for c in item):
                # Nested dataset trees repeat every child in full; each child is also its own item.
                result[key] = [c.get("name", c.get("id")) for c in item]
            else:
                result[key] = compact(item)
        return result
    if isinstance(value, list):
        return [compact(item) for item in value]
    return value


@dataclass(frozen=True)
class TrueNasGetTool:
    read: Callable[..., dict]
    budget: int
    secrets: tuple[str, ...] = ()
    spec: ToolSpec = GET

    async def execute(self, arguments: Arguments) -> JsonValue:
        values = arguments.model_dump()
        result = await asyncio.to_thread(self.read, values["path"], values["filters"])
        if "error" in result:
            return clean(result, self.secrets)
        data = compact(clean(result["data"], self.secrets))
        fields = values["fields"]
        if isinstance(data, list):
            start = values["offset"]
            page = data[start:start + values["limit"]]
            if fields:
                page = [{k: item[k] for k in fields if k in item} if isinstance(item, dict) else item
                        for item in page]
            output = {"path": values["path"], "total": len(data), "offset": start, "items": page,
                      "more": start + len(page) < len(data)}
        else:
            if fields and isinstance(data, dict):
                data = {k: data[k] for k in fields if k in data}
            output = {"path": values["path"], "result": data}
        fitted = fit(output, self.budget, keep_end=False)
        if isinstance(fitted.get("items"), list) and not fitted["items"] and output.get("items"):
            fitted["hint"] = "Each item is larger than the result limit. Ask for fewer fields with fields."
        return fitted

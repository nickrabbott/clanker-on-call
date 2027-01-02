"""Read-only adapter for the Ubuntu export service."""

import asyncio
import json
import math
import re

import httpx2
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client


class McpReadError(RuntimeError):
    """Safe diagnostics for the transport boundary."""


class McpToolError(RuntimeError):
    """The server refused a reader request. Its message names the input, never file contents."""


def _transport_error(error: Exception) -> McpReadError:
    """The MCP transport can wrap HTTP failures in nested task groups."""
    if isinstance(error, ExceptionGroup):
        return _transport_error(error.exceptions[0])
    if isinstance(error, httpx2.HTTPStatusError):
        return McpReadError(f"MCP HTTP {error.response.status_code}")
    if isinstance(error, (TimeoutError, httpx2.TimeoutException)):
        return McpReadError("MCP timed out")
    if isinstance(error, httpx2.ConnectError):
        return McpReadError("MCP connection failed")
    return McpReadError("MCP initialization or read failed")


SYSTEM_STATES = {"initializing", "starting", "running", "degraded", "maintenance", "stopping", "offline"}


def _number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid host metric")
    return float(value)


def _optional(value, kinds):
    if value is None:
        return None
    if isinstance(value, bool) and bool not in kinds:
        raise ValueError("Invalid host metric")
    if not isinstance(value, kinds):
        raise ValueError("Invalid host metric")
    return value


def parse_host(data) -> dict:
    """Validate host_status from the VM. Keep only known fields. Raise ValueError on anything else."""
    if not isinstance(data, dict):
        raise ValueError("Invalid host status")
    load = data.get("load")
    if not isinstance(load, list) or len(load) != 3:
        raise ValueError("Invalid host load")
    cpus = data.get("cpus")
    if type(cpus) is not int or not 0 < cpus <= 4096:
        raise ValueError("Invalid CPU count")
    disks = []
    raw_disks = data.get("disks")
    if not isinstance(raw_disks, list) or len(raw_disks) > 32:
        raise ValueError("Invalid disk list")
    for item in raw_disks:
        if not isinstance(item, dict) or not isinstance(item.get("mount"), str) or not item["mount"].startswith("/") \
                or len(item["mount"]) > 256:
            raise ValueError("Invalid disk entry")
        if "used_percent" in item:
            disks.append({"mount": item["mount"], "used_percent": _number(item["used_percent"])})
        elif item.get("error") in ("not mounted", "network filesystem not measured"):
            disks.append({"mount": item["mount"], "error": item["error"]})
        else:
            raise ValueError("Invalid disk entry")
    memory = data.get("memory_available_percent")
    state = data.get("system_state")
    failed = _optional(data.get("failed_units"), (int,))
    if state is not None and state not in SYSTEM_STATES:
        raise ValueError("Invalid system state")
    if not isinstance(data.get("reboot_required"), bool):
        raise ValueError("Invalid reboot flag")
    return {
        "uptime_seconds": _number(data.get("uptime_seconds")),
        "load": [_number(value) for value in load],
        "cpus": cpus,
        "memory_available_percent": None if memory is None else _number(memory),
        "swap_used_percent": _number(data.get("swap_used_percent")),
        "disks": disks,
        "system_state": state,
        "failed_units": failed,
        "reboot_required": data["reboot_required"],
        "time_synchronized": _optional(data.get("time_synchronized"), (bool,)),
        "revision": _revision(data.get("revision")),
    }


def _revision(value):
    # Older servers send none. Anything unexpected is dropped rather than failing the health read.
    if isinstance(value, str) and REVISION.fullmatch(value):
        return value
    return None


REVISION = re.compile(r"^[0-9a-f]{7,40}(-dirty)?$|^unknown \(installed outside a Git checkout\)$")

# Broad read-only diagnostics that take validated arguments. See ubuntu-mcp/readers.py.
READERS = frozenset({"journal", "journal_span", "list_units", "unit_details", "read_file", "file_info",
                     "list_dir", "disk_usage", "packages", "package_owner", "processes", "resources",
                     "network", "connections", "mounts", "resolve"})


def reader_payload(result) -> dict:
    """A reader's dict, sent as structured content or as one JSON text part depending on the SDK version."""
    if not isinstance(result, types.CallToolResult):
        raise RuntimeError("Unexpected MCP response")
    texts = [part.text for part in result.content if isinstance(part, types.TextContent)]
    if result.is_error:
        raise McpToolError(" ".join(texts) or "Reader refused the request")
    payload = result.structured_content
    if payload is None and len(texts) == 1:
        try:
            payload = json.loads(texts[0])
        except ValueError:
            raise RuntimeError("Unexpected MCP response") from None
    if not isinstance(payload, dict):
        raise RuntimeError("Unexpected MCP response")
    return payload


class UbuntuMcpClient:
    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token

    async def read(self, name: str) -> str:
        if name not in {"tvguide_export_status", "tvguide_export_logs", "host_status"}:
            raise PermissionError("Only export and host diagnostics are available")
        try:
            return await self._request(name)
        except Exception as error:
            raise _transport_error(error) from error

    async def investigate(self, name: str, arguments: dict) -> dict:
        """Call one broad reader. Returns its result, or {"error": ...} when the server refuses the request."""
        if name not in READERS:
            raise PermissionError("Not a diagnostic reader")
        try:
            return await self._call(name, arguments, timeout=28)
        except McpToolError as error:
            return {"error": str(error).replace(self.token, "<redacted>")[:500]}
        except Exception as error:
            raise _transport_error(error) from error

    async def _call(self, name: str, arguments: dict, timeout: float) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"}
        async with asyncio.timeout(timeout):
            # httpx stops reading after 5 seconds by default. Journal reads over a large journal take longer.
            async with httpx2.AsyncClient(headers=headers, trust_env=False, timeout=timeout) as http:
                async with streamable_http_client(self.url, http_client=http) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        result = await session.call_tool(name, arguments)
        return reader_payload(result)

    def check_connection(self) -> None:
        """Complete an authenticated MCP handshake without invoking an export tool."""
        try:
            asyncio.run(self._request(None))
        except Exception as error:
            raise _transport_error(error) from error

    async def _request(self, name: str | None) -> str:
        headers = {"Authorization": f"Bearer {self.token}"}
        async with asyncio.timeout(20):
            async with httpx2.AsyncClient(headers=headers, trust_env=False, timeout=20) as http:
                async with streamable_http_client(self.url, http_client=http) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        if name is None:
                            return ""
                        result = await session.call_tool(name, {})
        if not isinstance(result, types.CallToolResult) or result.is_error:
            raise RuntimeError("MCP read failed")
        if name in ("tvguide_export_status", "host_status") and result.structured_content is not None:
            return json.dumps(result.structured_content)
        if len(result.content) == 1 and isinstance(result.content[0], types.TextContent):
            return result.content[0].text
        raise RuntimeError("Unexpected MCP response")

    def call_tool(self, name: str) -> str:
        """Bridge for the synchronous monitoring thread only."""
        return asyncio.run(self.read(name))

    def export_status(self) -> dict:
        return json.loads(self.call_tool("tvguide_export_status"))

    def host_status(self) -> dict:
        return parse_host(json.loads(self.call_tool("host_status")))

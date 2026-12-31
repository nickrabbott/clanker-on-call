import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import JsonValue

from clanker_on_call.services.vm import McpReadError, UbuntuMcpClient
from clanker_on_call.services.xmltv import XMLTVFile
from clanker_on_call.tools.sanitize import redact
from clanker_on_call.tools.registry import Arguments, ToolSpec


@dataclass
class XmltvCoverageTool:
    source: XMLTVFile
    channels: tuple[str, ...]
    spec = ToolSpec("get_xmltv_coverage", "Hours of listings in the upstream XMLTV file by channel.")

    async def execute(self, arguments: Arguments) -> JsonValue:
        try:
            ends = await asyncio.to_thread(self.source.guide_ends, self.channels)
        except FileNotFoundError:
            return {"error": "XMLTV file missing", "code": "xmltv_missing"}
        except PermissionError:
            return {"error": "XMLTV permission denied", "code": "xmltv_denied"}
        except (KeyError, ValueError):
            return {"error": "Invalid XMLTV data or missing configured channel", "code": "xmltv_invalid"}
        return guide_coverage(ends)


@dataclass
class UbuntuHostTool:
    client: UbuntuMcpClient
    spec = ToolSpec(
        "get_ubuntu_host",
        "Read Ubuntu VM uptime, load, memory, swap, fixed local disk usage, systemd state with failed unit "
        "count, pending reboot and clock sync. Network mounts are never measured. Null means unknown.",
    )

    async def execute(self, arguments: Arguments) -> JsonValue:
        try:
            return await asyncio.to_thread(self.client.host_status)
        except McpReadError as error:
            return {"error": str(error), "code": "mcp_read"}
        except ValueError:
            return {"error": "Unrecognized host status", "code": "host_invalid"}


@dataclass
class XmltvStatus:
    client: UbuntuMcpClient
    spec = ToolSpec("get_export_status", "Inspect Ubuntu export, timer and NFS mount state.")

    async def execute(self, arguments: Arguments) -> JsonValue:
        try:
            status = json.loads(await self.client.read("tvguide_export_status"))
        except McpReadError as error:
            return {"error": str(error), "code": "mcp_read"}
        except ValueError:
            return {"error": "Invalid MCP status", "code": "mcp_invalid"}
        if not isinstance(status, dict):
            return {"error": "Invalid MCP status", "code": "mcp_invalid"}
        return status


@dataclass
class ExportLogsTool:
    client: UbuntuMcpClient
    spec = ToolSpec("get_export_logs", "Read the last 50 lines of the Ubuntu export journal.")

    async def execute(self, arguments: Arguments) -> JsonValue:
        try:
            return redact(await self.client.read("tvguide_export_logs"), (self.client.token,))
        except McpReadError as error:
            return {"error": str(error), "code": "mcp_read"}


def guide_coverage(ends: dict[str, datetime | None]) -> dict:
    now = datetime.now(UTC)
    return {
        "observed_at": now.isoformat(),
        "channels": {
            channel: {
                "guide_end": end.astimezone(UTC).isoformat() if end else None,
                "coverage_hours": round(max(0, (end - now).total_seconds()) / 3600, 2)
                if end else 0,
            }
            for channel, end in ends.items()
        },
    }

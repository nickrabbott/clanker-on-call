"""Read-only adapter for the Ubuntu export service."""

import asyncio
import json

import httpx2
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client


class McpReadError(RuntimeError):
    """Safe diagnostics for the transport boundary."""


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


class UbuntuMcpClient:
    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token

    async def read(self, name: str) -> str:
        if name not in {"tvguide_export_status", "tvguide_export_logs"}:
            raise PermissionError("Only export diagnostics are available")
        try:
            return await self._request(name)
        except Exception as error:
            raise _transport_error(error) from error

    def check_connection(self) -> None:
        """Complete an authenticated MCP handshake without invoking an export tool."""
        try:
            asyncio.run(self._request(None))
        except Exception as error:
            raise _transport_error(error) from error

    async def _request(self, name: str | None) -> str:
        headers = {"Authorization": f"Bearer {self.token}"}
        async with asyncio.timeout(20):
            async with httpx2.AsyncClient(headers=headers, trust_env=False) as http:
                async with streamable_http_client(self.url, http_client=http) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        if name is None:
                            return ""
                        result = await session.call_tool(name, {})
        if not isinstance(result, types.CallToolResult) or result.is_error:
            raise RuntimeError("MCP read failed")
        if name == "tvguide_export_status" and result.structured_content is not None:
            return json.dumps(result.structured_content)
        if len(result.content) == 1 and isinstance(result.content[0], types.TextContent):
            return result.content[0].text
        raise RuntimeError("Unexpected MCP response")

    def call_tool(self, name: str) -> str:
        """Bridge for the synchronous monitoring thread only."""
        return asyncio.run(self.read(name))

    def export_status(self) -> dict:
        return json.loads(self.call_tool("tvguide_export_status"))

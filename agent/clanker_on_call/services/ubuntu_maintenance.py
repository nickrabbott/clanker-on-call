"""Independent HTTPS client for fixed maintenance operations. Never exposed to models."""

import asyncio
import json
import hashlib
import ssl
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field


class Package(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(max_length=160)
    current: str | None = Field(max_length=256)
    target: str = Field(max_length=256)
    security: bool


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope: Literal["security", "all", "reboot"]
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    boot: str = Field(max_length=36)
    reboot_required: bool
    packages: list[Package] = Field(max_length=500)


class UbuntuMaintenance:
    def __init__(self, url, token, ca_path=None):
        origin = urlsplit(url)
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.path != "/mcp" or origin.query or origin.fragment or len(token) < 32):
            raise ValueError("Dedicated Ubuntu maintenance HTTPS endpoint and token required")
        self.url, self.token = url, token
        self.context = ssl.create_default_context(cafile=ca_path)

    async def _call(self, name, arguments):
        async with asyncio.timeout(35), httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {self.token}"}, trust_env=False,
            timeout=30, follow_redirects=False, verify=self.context,
        ) as client:
            async with streamable_http_client(self.url, http_client=client) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments)
        if result.is_error:
            raise ValueError("Guest maintenance unavailable")
        return result.structured_content or json.loads(result.content[0].text)

    async def preview(self, scope):
        data = await self._call("maintenance_preview", {"scope": scope})
        preview_only = data.pop("preview_only", False)
        if type(preview_only) is not bool:
            raise ValueError("Invalid maintenance grant")
        plan = Plan.model_validate(data)
        UUID(plan.boot)
        payload = json.dumps(plan.model_dump(exclude={"digest"}), sort_keys=True).encode()
        if hashlib.sha256(payload).hexdigest() != plan.digest:
            raise ValueError("Preview digest mismatch")
        if plan.scope != scope or (scope == "reboot" and plan.packages):
            raise ValueError("Unexpected plan")
        return {**plan.model_dump(), "preview_only": preview_only}

    async def submit(self, plan):
        result = await self._call("maintenance_submit", {"scope": plan["scope"], "digest": plan["digest"]})
        if result.get("state") != "submitted":
            raise ValueError("Guest request unconfirmed")
        return plan["digest"]

    async def status(self, plan):
        result = await self._call("maintenance_status", {"scope": plan["scope"], "digest": plan["digest"]})
        return result["state"]

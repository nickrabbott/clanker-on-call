"""Read-only Nginx Proxy Manager tools. One per plane, matching the checks."""

import asyncio
from typing import Annotated

from pydantic import Field, JsonValue

from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.nginx import NpmClient, NpmReader
from clanker_on_call.tools.registry import Arguments, ToolSpec
from clanker_on_call.tools.sanitize import clean, fit, shape


class NpmAdminHealthTool:
    spec = ToolSpec(
        name="get_npm_admin_health",
        description=(
            "Check the Nginx Proxy Manager admin API status endpoint. Null means unknown. "
            "The admin API can fail while proxied routes keep working, and the reverse."
        ),
    )

    def __init__(self, client: NpmClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_admin)


class NpmProxyHealthTool:
    spec = ToolSpec(
        name="get_npm_proxy_health",
        description=(
            "Check that the Nginx Proxy Manager proxy completes a verified TLS handshake for one "
            "configured hostname and report days until its certificate expires. Null means unknown. "
            "This does not test upstream services or other proxied hosts."
        ),
    )

    def __init__(self, client: NpmClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_proxy)


class NpmGetArguments(Arguments):
    path: str = Field(min_length=2, max_length=300, pattern=r"^(?:/[A-Za-z0-9_.-]{1,100}){1,6}$",
                      description="Path under /api, such as /nginx/proxy-hosts, /nginx/certificates, /logs/sources, "
                                  "/logs/tail, /audit-log, /reports/hosts or /nginx/proxy-hosts/{hostID}.")
    params: dict[Annotated[str, Field(pattern=r"^[a-z_]{1,40}$")], str | int | bool] = Field(
        default_factory=dict, max_length=8,
        description="Query parameters the endpoint declares, such as {\"expand\": \"certificate\"}, or for "
                    "/logs/tail {\"type\": ..., \"host_id\": 3, \"lines\": 200, \"level\": \"error\", "
                    "\"search\": \"upstream\"} using a source from /logs/sources.")
    limit: int = Field(200, ge=1, le=1000, description="Items of a list to return.")
    offset: int = Field(0, ge=0, description="Items of a list to skip, for paging.")
    fields: list[Annotated[str, Field(pattern=r"^[a-z_]{1,64}$")]] = Field(
        default_factory=list, max_length=30, description="Top-level fields to keep in each item.")


class NpmGetTool:
    spec = ToolSpec(
        name="npm_get",
        description=(
            "Read Nginx Proxy Manager's API with GET: proxy, redirection and 404 hosts, streams, certificates and "
            "their expiry, access lists, settings and host statistics. /logs and /audit-log need an admin and "
            "answer 403 to this View-only user: read NPM's access and error logs from Loki with "
            "loki_query and job=\"nginx-proxy-manager\". Only reviewed reads are allowed; certificate keys and "
            "tokens are refused and secret fields are redacted."
        ),
        input_model=NpmGetArguments,
    )

    def __init__(self, reader: NpmReader, budget: int):
        self.reader = reader
        self.budget = budget

    async def execute(self, arguments: NpmGetArguments) -> JsonValue:
        secrets = (self.reader.password,)
        try:
            result = await asyncio.to_thread(self.reader.read, arguments.path, arguments.params)
        except ServiceError as error:
            return clean({"error": str(error), **error.details}, secrets)
        if "error" in result:
            return result
        data = clean(result["data"], secrets)
        if isinstance(data, dict) and isinstance(data.get("lines"), list):
            return fit({"path": arguments.path, **data}, self.budget, keep_end=True)
        return shape(arguments.path, data, arguments.limit, arguments.offset, arguments.fields, self.budget)

"""Optional separate HTTPS MCP listener for operator-approved Ubuntu maintenance."""

import json
import os
from pathlib import Path
import subprocess
from typing import Literal

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from server import RequireToken

app = MCPServer("ubuntu-maintenance")
Scope = Literal["security", "all", "reboot"]


def invoke(action, scope, digest=""):
    enabled = scope in os.environ.get("MAINTENANCE_SCOPES", "").split(",")
    if action == "submit" and not enabled:
        raise ValueError("Scope disabled")
    result = subprocess.run(["/usr/bin/sudo", "-n", "/usr/local/sbin/clanker-maintenance"],
                            input=json.dumps(dict(action=action, scope=scope, digest=digest)),
                            text=True, capture_output=True, check=True, timeout=25)
    data = json.loads(result.stdout)
    if action == "preview" and not enabled:
        data["preview_only"] = True
    return data


@app.tool()
def maintenance_preview(scope: Scope) -> dict:
    return invoke("preview", scope)


@app.tool()
def maintenance_submit(scope: Scope, digest: str) -> dict:
    return invoke("submit", scope, digest)


@app.tool()
def maintenance_status(scope: Scope, digest: str) -> dict:
    return invoke("status", scope, digest)


if __name__ == "__main__":
    token = Path(os.environ["MAINTENANCE_TOKEN_FILE"]).read_text().strip()
    if len(token) < 32:
        raise RuntimeError("Dedicated maintenance token required")
    host = os.environ["MAINTENANCE_HOST"]
    port = int(os.environ.get("MAINTENANCE_PORT", "8766"))
    api = app.streamable_http_app(host=host, stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=[f"{host}:{port}"]))
    uvicorn.run(RequireToken(api, token), host=host, port=port,
                ssl_certfile=os.environ["MAINTENANCE_CERT"], ssl_keyfile=os.environ["MAINTENANCE_KEY"])

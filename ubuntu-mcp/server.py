"""MCP server exposing a few narrow operations on the TV guide export.

Runs on the Ubuntu VM. It accepts no commands, unit names or paths from the
client: everything it can touch is fixed below or set by the installer.
"""

import hmac
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse

SERVICE = "tvguide.service"
TIMER = "tvguide.timer"
MOUNT = os.environ.get("XMLTV_MOUNT", "/mnt/xmltv")
COOLDOWN_SECONDS = 15 * 60
MAX_LOG_LINES = 200
# Must match deploy/clanker-on-call-mcp.sudoers exactly.
START_COMMAND = ["sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", SERVICE]

mcp = MCPServer("homelab-ubuntu")
start_lock = threading.Lock()


def run(command):
    # The SDK hides the message of any exception other than ToolError.
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ToolError(f"{command[0]} failed: {error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise ToolError(f"{command[0]} failed: {detail}")
    return result.stdout


def show(unit, *properties):
    output = run(["systemctl", "show", unit, f"--property={','.join(properties)}"])
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def share_mounted():
    # Read the mount table rather than the share: touching a hard NFS mount
    # blocks indefinitely while the NAS is unreachable.
    lines = Path("/proc/self/mountinfo").read_text().splitlines()
    return any(line.split()[4] == MOUNT for line in lines)


def redact(text):
    return re.sub(r"(DeviceAuth\W+)[\w%+/=.~-]+", r"\1<redacted>", text, flags=re.I)


@mcp.tool()
def tvguide_export_status() -> dict:
    """Report the last TV guide export, its timer, and whether the NFS share is mounted.

    active_state is "activating" while an export is running. Once it is
    "inactive" or "failed", result and exit_code describe the last run. An
    empty last_started means it has not run since the VM booted.
    """
    service = show(
        SERVICE,
        "ActiveState",
        "Result",
        "ExecMainStatus",
        "ExecMainStartTimestamp",
        "ExecMainExitTimestamp",
    )
    timer = show(TIMER, "ActiveState", "UnitFileState", "NextElapseUSecRealtime")
    return {
        "active_state": service["ActiveState"],
        "result": service["Result"],
        "exit_code": int(service["ExecMainStatus"]),
        "last_started": service["ExecMainStartTimestamp"],
        "last_finished": service["ExecMainExitTimestamp"],
        "timer_active": timer["ActiveState"] == "active",
        "timer_enabled": timer["UnitFileState"] == "enabled",
        "next_run": timer["NextElapseUSecRealtime"],
        "share_mounted": share_mounted(),
    }


@mcp.tool()
def tvguide_export_logs(lines: int = 50) -> str:
    """Return the most recent TV guide export log lines (1 to 200)."""
    lines = max(1, min(lines, MAX_LOG_LINES))
    return redact(
        run(["journalctl", "-u", SERVICE, "-n", str(lines), "--no-pager", "-o", "short-iso"])
    )


@mcp.tool()
def tvguide_rerun_export() -> str:
    """Start the TV guide export and return without waiting for it to finish.

    Poll tvguide_export_status for the outcome. Refused if an export is already
    running, one started in the last 15 minutes, or the share is not mounted.
    """
    with start_lock:
        if not share_mounted():
            return f"Refused: {MOUNT} is not mounted, so the export would not reach the NAS."
        state = show(SERVICE, "ActiveState", "ExecMainStartTimestampMonotonic")
        if state["ActiveState"] == "activating":
            return "Refused: an export is already running."
        # systemd records this in microseconds on the same clock; 0 means never run.
        started = int(state["ExecMainStartTimestampMonotonic"]) / 1_000_000
        wait = COOLDOWN_SECONDS - (time.monotonic() - started)
        if started and wait > 0:
            return f"Refused: cooling down, try again in {int(wait) + 1} seconds."
        run(START_COMMAND)
        return "Export started."


class RequireToken:
    """Reject HTTP requests that lack the shared bearer token."""

    def __init__(self, app, token):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            supplied = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                await PlainTextResponse("Unauthorized", 401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app(token, host, port):
    if len(token) < 32:
        raise RuntimeError("The MCP token must be at least 32 characters")
    app = mcp.streamable_http_app(
        host=host,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=[f"{host}:{port}"]),
    )
    return RequireToken(app, token)


if __name__ == "__main__":
    host = os.environ["MCP_HOST"]
    port = int(os.environ.get("MCP_PORT", "8765"))
    token = Path(os.environ["MCP_TOKEN_FILE"]).read_text().strip()
    uvicorn.run(build_app(token, host, port), host=host, port=port)

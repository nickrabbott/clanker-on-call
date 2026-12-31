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
# Local filesystems to measure, fixed by the installer. Never taken from the client.
HOST_DISKS = tuple(path for path in os.environ.get("HOST_DISKS", "/").split(",") if path.startswith("/"))
# Statting a hard network mount blocks while its server is down, so these are never measured.
NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "9p", "ceph", "glusterfs"}
PROC = Path("/proc")
REBOOT_FLAG = Path("/var/run/reboot-required")
SYSTEM_STATES = {"initializing", "starting", "running", "degraded", "maintenance", "stopping", "offline"}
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


def query(command):
    """Run a fixed read-only command and return its output whatever the exit code."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip()


def mount_types():
    """Map each mount point to its filesystem type from the mount table."""
    table = {}
    for line in (PROC / "self/mountinfo").read_text().splitlines():
        fields = line.split()
        if "-" in fields:
            table[fields[4]] = fields[fields.index("-") + 1]
    return table


def meminfo():
    values = {}
    for line in (PROC / "meminfo").read_text().splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[name] = int(parts[0]) * 1024
    return values


def disk(path, table):
    fstype = table.get(path)
    if fstype is None:
        return {"mount": path, "error": "not mounted"}
    if fstype in NETWORK_FS:
        return {"mount": path, "error": "network filesystem not measured"}
    stats = os.statvfs(path)
    available = stats.f_bavail * stats.f_frsize
    used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
    usable = used + available
    return {
        "mount": path,
        "used_percent": round(used / usable * 100, 1) if usable else 0.0,
        "available_gb": round(available / 1e9, 1),
    }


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
def host_status() -> dict:
    """Report VM uptime, load, memory, swap, local disk usage and systemd health.

    Disks are a fixed list of local mounts. Network filesystems are never
    statted. system_state is systemd's overall state: "degraded" means at
    least one unit failed. Values that cannot be read are null.
    """
    uptime = float((PROC / "uptime").read_text().split()[0])
    loads = [float(value) for value in (PROC / "loadavg").read_text().split()[:3]]
    memory = meminfo()
    total, available = memory.get("MemTotal", 0), memory.get("MemAvailable", 0)
    swap_total, swap_free = memory.get("SwapTotal", 0), memory.get("SwapFree", 0)
    table = mount_types()
    state = query(["systemctl", "is-system-running"])
    failed = query(["systemctl", "list-units", "--state=failed", "--no-legend", "--plain"])
    synced = query(["timedatectl", "show", "--property=NTPSynchronized", "--value"])
    return {
        "uptime_seconds": round(uptime),
        "load": loads,
        "cpus": os.cpu_count() or 1,
        "memory_total_gb": round(total / 1e9, 1),
        "memory_available_percent": round(available / total * 100, 1) if total else None,
        "swap_used_percent": round((swap_total - swap_free) / swap_total * 100, 1) if swap_total else 0.0,
        "disks": [disk(path, table) for path in HOST_DISKS],
        "system_state": state if state in SYSTEM_STATES else None,
        "failed_units": None if failed is None else len([line for line in failed.splitlines() if line.strip()]),
        "reboot_required": REBOOT_FLAG.exists(),
        "time_synchronized": {"yes": True, "no": False}.get(synced),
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

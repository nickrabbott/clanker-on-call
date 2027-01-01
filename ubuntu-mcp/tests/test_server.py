import asyncio
import json
import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import Client, ClientSession
from mcp.client.streamable_http import streamable_http_client

import server

TOKEN = "t" * 40


@pytest.fixture
def system(monkeypatch):
    """Fake systemd: tests edit `state`, and read `commands`."""
    state = {"ActiveState": "inactive", "ExecMainStartTimestampMonotonic": "0"}
    commands = []
    monkeypatch.setattr(server, "share_mounted", lambda: True)
    monkeypatch.setattr(server, "show", lambda unit, *properties: state)
    monkeypatch.setattr(server, "run", lambda command: commands.append(command) or "")
    return state, commands


def test_rerun_starts_export(system):
    assert server.tvguide_rerun_export() == "Export started."
    assert system[1] == [server.START_COMMAND]


def test_rerun_refused_while_running(system):
    system[0]["ActiveState"] = "activating"
    assert "already running" in server.tvguide_rerun_export()
    assert system[1] == []


def test_rerun_refused_during_cooldown_then_allowed(system, monkeypatch):
    system[0]["ExecMainStartTimestampMonotonic"] = "5000000000"
    monkeypatch.setattr(server.time, "monotonic", lambda: 5060)
    assert "cooling down" in server.tvguide_rerun_export()
    assert system[1] == []
    monkeypatch.setattr(server.time, "monotonic", lambda: 5000 + server.COOLDOWN_SECONDS + 1)
    assert server.tvguide_rerun_export() == "Export started."


def test_rerun_refused_without_share(system, monkeypatch):
    monkeypatch.setattr(server, "share_mounted", lambda: False)
    assert "not mounted" in server.tvguide_rerun_export()
    assert system[1] == []


def test_log_lines_are_clamped_and_redacted(monkeypatch):
    seen = []

    def fake_run(command):
        seen.append(command)
        return "GET /xmltv?DeviceAuth=abc%2B123 failed"

    monkeypatch.setattr(server, "run", fake_run)
    assert server.tvguide_export_logs(9999) == "GET /xmltv?DeviceAuth=<redacted> failed"
    assert str(server.MAX_LOG_LINES) in seen[0]


def test_failure_reason_reaches_client():
    async def call():
        async with Client(server.mcp) as client:
            return await client.call_tool("tvguide_export_logs", {})

    original = server.run
    server.run = lambda command: original(["sh", "-c", "echo no access >&2; exit 1"])
    try:
        result = asyncio.run(call())
    finally:
        server.run = original
    assert result.is_error
    assert "no access" in result.content[0].text


def test_sudoers_matches_command():
    sudoers = (server.Path(server.__file__).parent / "deploy/clanker-on-call-mcp.sudoers").read_text()
    assert "NOPASSWD: " + " ".join(server.START_COMMAND[2:]) + "\n" in sudoers


def test_short_token_rejected():
    with pytest.raises(RuntimeError):
        server.build_app("short", "127.0.0.1", 1)


def test_over_http(system):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = server.build_app(TOKEN, "127.0.0.1", port)
    web = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=web.run)
    thread.start()
    try:
        deadline = time.time() + 10
        while not web.started:
            assert time.time() < deadline
            time.sleep(0.05)
        url = f"http://127.0.0.1:{port}/mcp"
        assert httpx2.post(url, json={}).status_code == 401
        assert httpx2.post(url, json={}, headers={"Authorization": "Bearer no"}).status_code == 401
        good = {"Authorization": f"Bearer {TOKEN}"}
        assert httpx2.post(url, json={}, headers={**good, "Host": "evil.test"}).status_code == 421

        async def call():
            async with httpx2.AsyncClient(headers=good) as http:
                async with streamable_http_client(url, http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        result = await session.call_tool("tvguide_rerun_export", {})
                        # The agent parses a reader's reply as one JSON object in text or structured content.
                        info = await session.call_tool("file_info", {"path": "/"})
                        payload = info.structured_content or json.loads(info.content[0].text)
                        assert not info.is_error and payload["exists"] is True and payload["type"] == "directory"
                        return {t.name for t in tools.tools}, result.content[0].text

        names, text = asyncio.run(call())
        # An exact list, so a new tool is always a reviewed change.
        assert names == {"tvguide_export_status", "tvguide_export_logs", "tvguide_rerun_export", "host_status",
                         "journal", "journal_span", "list_units", "unit_details", "read_file", "file_info",
                         "list_dir", "disk_usage", "packages", "package_owner", "processes", "resources",
                         "network", "connections", "mounts", "resolve"}
        assert text == "Export started."
    finally:
        web.should_exit = True
        thread.join()


MOUNTINFO = """\
22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw
40 22 0:50 / /mnt/xmltv rw,relatime shared:9 - nfs4 nas:/xmltv rw
41 22 8:3 / /srv/data rw,relatime - xfs /dev/sdb1 rw
"""
MEMINFO = """\
MemTotal:        8000000 kB
MemFree:          500000 kB
MemAvailable:    2000000 kB
SwapTotal:       1000000 kB
SwapFree:         750000 kB
"""


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Fake /proc, statvfs and systemd queries. Network mounts must never be statted."""
    (tmp_path / "self").mkdir()
    (tmp_path / "self/mountinfo").write_text(MOUNTINFO)
    (tmp_path / "meminfo").write_text(MEMINFO)
    (tmp_path / "uptime").write_text("90061.52 170000.00\n")
    (tmp_path / "loadavg").write_text("0.50 0.75 1.00 2/300 4000\n")
    monkeypatch.setattr(server, "PROC", tmp_path)
    monkeypatch.setattr(server, "REBOOT_FLAG", tmp_path / "reboot-required")
    monkeypatch.setattr(server, "REVISION_FILE", tmp_path / "revision")
    monkeypatch.setattr(server, "HOST_DISKS", ("/", "/mnt/xmltv", "/srv/data", "/missing"))
    monkeypatch.setattr(server.os, "cpu_count", lambda: 4)
    statted = []

    class Stats:
        f_frsize, f_blocks, f_bfree, f_bavail = 4096, 1000, 400, 300

    def statvfs(path):
        statted.append(path)
        return Stats()

    monkeypatch.setattr(server.os, "statvfs", statvfs)
    answers = {"is-system-running": "degraded", "list-units": "a.service loaded failed failed A\n",
               "show": "yes"}
    monkeypatch.setattr(server, "query", lambda command: answers[command[1]])
    return statted, answers


def test_host_status_reads_fixed_sources(host):
    statted, _ = host
    status = server.host_status()
    assert status["uptime_seconds"] == 90062
    assert status["load"] == [0.5, 0.75, 1.0] and status["cpus"] == 4
    assert status["memory_available_percent"] == 25.0 and status["swap_used_percent"] == 25.0
    assert status["disks"] == [
        {"mount": "/", "used_percent": 66.7, "available_gb": 0.0},
        {"mount": "/mnt/xmltv", "error": "network filesystem not measured"},
        {"mount": "/srv/data", "used_percent": 66.7, "available_gb": 0.0},
        {"mount": "/missing", "error": "not mounted"},
    ]
    assert statted == ["/", "/srv/data"]
    assert status["system_state"] == "degraded" and status["failed_units"] == 1
    assert status["reboot_required"] is False and status["time_synchronized"] is True
    assert status["revision"] is None


@pytest.mark.parametrize("text, expected", [
    ("d1d52be0a1b2\n", "d1d52be0a1b2"), ("d1d52be0a1b2-dirty\n", "d1d52be0a1b2-dirty"),
    ("0123456789abcdef0123456789abcdef01234567\n", "0123456789abcdef0123456789abcdef01234567"),
    ("unknown (installed outside a Git checkout)\n", "unknown (installed outside a Git checkout)"),
    ("not a revision\n", None),
])
def test_host_status_reports_the_installed_revision(host, tmp_path, text, expected):
    (tmp_path / "revision").write_text(text)
    assert server.host_status()["revision"] == expected


def test_host_status_keeps_unknowns_null(host, tmp_path):
    _, answers = host
    answers.update({"is-system-running": "something-new", "list-units": None, "show": ""})
    (tmp_path / "reboot-required").write_text("*** System restart required ***\n")
    status = server.host_status()
    assert status["system_state"] is None and status["failed_units"] is None
    assert status["time_synchronized"] is None and status["reboot_required"] is True

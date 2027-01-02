import json
import os
from unittest.mock import patch

import httpx2
import pytest

from clanker_on_call.__main__ import cli
from clanker_on_call.history import History
from clanker_on_call.services.vm import UbuntuMcpClient


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    with patch.dict(os.environ, {}, clear=True):
        monkeypatch.setenv("CLANKER_DATA", str(tmp_path))
        yield


def test_list_without_configuration_or_connections(capsys):
    assert cli(["tools", "list"]) == 0
    text = capsys.readouterr().out
    assert "get_export_status" in text
    assert "get_export_logs" not in text
    assert "rerun" not in text
    assert cli(["tools", "run", "get_export_logs"]) == 2


def test_xmltv_only_and_validation(tmp_path, monkeypatch, capsys):
    guide = tmp_path / "guide.xml"
    guide.write_text('<tv><channel id="x"><lcn>12</lcn></channel></tv>')
    monkeypatch.setenv("XMLTV_PATH", str(guide))
    monkeypatch.setenv("GUIDE_CHANNELS", "12")
    command = ["tools", "run", "get_xmltv_coverage"]
    assert cli(command) == 0
    assert json.loads(capsys.readouterr().out)["data"]["channels"]["12"]["guide_end"] is None
    assert cli(command + ["--args", '{"unknown":1}']) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "Invalid tool arguments"
    assert cli(command + ["--args", "[]"]) == 2


def test_doctor_continues_and_does_not_run_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XMLTV_PATH", str(tmp_path / "absent"))
    monkeypatch.setenv("GUIDE_CHANNELS", "12")
    monkeypatch.setenv("VM_MCP_URL", "http://unused/mcp")
    monkeypatch.setenv("VM_MCP_TOKEN", "private-test-token")
    monkeypatch.setenv("CLANKER_INCLUDE_LOGS", "true")
    monkeypatch.setenv("CLANKER_AUTO", "true")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-model-key")
    monkeypatch.setenv("ANTHROPIC_MODEL", "unused")
    async def read(self, name):
        if name == "tvguide_export_logs":
            return "private log contents"
        return json.dumps({"active_state":"inactive", "timer_active":True, "share_mounted":True,
                           "result":"success", "last_finished":"today", "exit_code":0})
    monkeypatch.setattr(UbuntuMcpClient, "read", read)
    with patch("anthropic.AsyncAnthropic") as client:
        assert cli(["doctor"]) == 1
        client.assert_not_called()
    text = capsys.readouterr().out
    assert "services.guide.xmltv_path and mount" in text
    assert "MCP status read" in text
    assert "1 lines withheld" in text
    assert "private" not in text and "fake-model-key" not in text
    assert History(tmp_path).snapshot() == {"samples": [], "runs": []}


def test_mcp_auth_error_is_sanitized(monkeypatch, capsys):
    monkeypatch.setenv("VM_MCP_URL", "http://unused/mcp")
    monkeypatch.setenv("VM_MCP_TOKEN", "sensitive")
    async def reject(self, name):
        request = httpx2.Request("POST", "http://unused/mcp")
        httpx2.Response(401, request=request).raise_for_status()
    monkeypatch.setattr(UbuntuMcpClient, "_request", reject)
    assert cli(["doctor"]) == 1
    output = capsys.readouterr().out
    assert "MCP HTTP 401" in output
    assert "sensitive" not in output


def test_log_redaction(monkeypatch, capsys):
    monkeypatch.setenv("VM_MCP_URL", "http://unused/mcp")
    monkeypatch.setenv("VM_MCP_TOKEN", "my-token")
    monkeypatch.setenv("CLANKER_INCLUDE_LOGS", "true")
    async def logs(self, name):
        return "my-token DeviceAuth=secret-value"
    monkeypatch.setattr(UbuntuMcpClient, "read", logs)
    assert cli(["tools", "run", "get_export_logs"]) == 0
    text = capsys.readouterr().out
    assert "redacted" in text and "secret-value" not in text and "my-token" not in text


def test_complete_preflight_with_optional_checks_disabled(tmp_path, monkeypatch, capsys):
    from datetime import UTC, datetime, timedelta
    from clanker_on_call.services.jellyfin import JellyfinClient

    end = datetime.now(UTC) + timedelta(days=3)
    path = tmp_path / "guide.xml"
    path.write_text('<tv><channel id="x"><lcn>12</lcn></channel>'
                    f'<programme channel="x" stop="{end:%Y%m%d%H%M%S %z}"/></tv>')
    for key, value in {
        "XMLTV_PATH": str(path), "GUIDE_CHANNELS": "12", "VM_MCP_URL": "http://unused/mcp",
        "VM_MCP_TOKEN": "unused-token", "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "unused-key",
    }.items():
        monkeypatch.setenv(key, value)

    async def read(self, name):
        assert name == "tvguide_export_status"
        return json.dumps({"active_state":"inactive", "timer_active":True, "share_mounted":True,
                           "result":"success", "last_finished":"today", "exit_code":0})

    monkeypatch.setattr(UbuntuMcpClient, "read", read)

    probed = {}

    async def investigate(self, name, arguments):
        probed[name] = arguments
        return {"entries": [], "count": 0}

    monkeypatch.setattr(UbuntuMcpClient, "investigate", investigate)
    monkeypatch.setattr(JellyfinClient, "probe_health", lambda self: {"healthy": True, "status_code": 200})
    monkeypatch.setattr(JellyfinClient, "guide_ends", lambda self, channels: {"12": end})
    async def playback(self):
        return {"occupied": 0, "sessions": 1}

    monkeypatch.setattr(JellyfinClient, "playback", playback)

    async def recordings(self):
        return {"recording": 0, "upcoming": 0, "scheduled": 0, "next_start_minutes": None, "horizon_minutes": 30}

    monkeypatch.setattr(JellyfinClient, "recordings", recordings)
    monkeypatch.setattr(JellyfinClient, "refresh_task", lambda self: {"State": "Idle"})
    assert cli(["doctor"]) == 0
    text = capsys.readouterr().out
    # Nine Ubuntu readers answer without arguments. Seven need arguments, so doctor skips them.
    assert text.count("OK  ") == 17
    assert text.count("SKIP") == 10
    assert "FAIL" not in text
    # A reachability probe, not a scan of the whole disk.
    assert probed["disk_usage"]["path"] == "/etc" and probed["disk_usage"]["depth"] == 0


def test_stale_mac_file_excluded(monkeypatch, capsys, tmp_path):
    from clanker_on_call.config import investigation_tools, load_checks

    for key, value in {
        "CLANKER_INCLUDE_XMLTV": "false", "XMLTV_PATH_FILE": str(tmp_path / "missing"),
        "GUIDE_CHANNELS": "12", "VM_MCP_URL": "http://unused/mcp", "VM_MCP_TOKEN": "unused",
        "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "unused",
    }.items():
        monkeypatch.setenv(key, value)
    tools = investigation_tools()
    assert "get_xmltv_coverage" not in tools
    assert {"get_export_status", "get_jellyfin_guide_coverage"} <= tools.keys()
    assert "xmltv-file" not in {check.name for check in load_checks()}
    assert cli(["tools", "run", "get_xmltv_coverage"]) == 2
    capsys.readouterr()
    with patch("clanker_on_call.diagnostics.dispatch") as dispatch:
        from clanker_on_call.tools.registry import Observation
        dispatch.return_value = Observation("test", error="offline")
        assert cli(["doctor"]) == 1
    assert "services.guide.include_xmltv is off" in capsys.readouterr().out


def test_operator_guidance_and_alert_are_separate():
    from clanker_on_call.agent.context import build_context
    from clanker_on_call.incidents.models import Incident

    for source in ("manual", "monitor"):
        incident = Incident(source, "jellyfin-guide", "untrusted message")
        context = build_context(incident, (), guidance="focus on schedule", xmltv_available=False)
        assert "untrusted message" in context.problem
        assert "untrusted message" not in context.instructions
        assert ("focus on schedule" in context.instructions) == (source == "manual")
        assert "coverage as unknown" in context.instructions


def test_the_xmltv_note_appears_only_for_guide_incidents():
    from clanker_on_call.agent.context import build_context
    from clanker_on_call.incidents.models import Incident

    def note(resource, summary):
        return "coverage as unknown" in build_context(Incident("manual", resource, summary), (),
                                                      xmltv_available=False).instructions

    assert note("xmltv-file", "Coverage below target")
    assert note("homelab", "Live TV guide looks shorter than usual in Jellyfin")
    assert not note("homelab", "Web pages feel slow to load on the LAN")
    assert not note("pihole", "DNS failing")

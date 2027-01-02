import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
import pytest
from anthropic import AsyncAnthropic
from mcp.server.mcpserver import MCPServer

from clanker_on_call.agent.loop import investigate
from clanker_on_call.agent.models import Outcome, Report, StopReason, Turn
from clanker_on_call.config import Limits
from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.providers.anthropic import AnthropicModel
from clanker_on_call.services.vm import UbuntuMcpClient
from clanker_on_call.tools.registry import ToolCall
from clanker_on_call.web import dashboard
from tests.fakes.model import ScriptedModel


def test_mcp_over_in_process_http():
    server = MCPServer("test")

    @server.tool()
    def tvguide_export_status() -> dict:
        return {"share_mounted": True}

    @server.tool()
    def tvguide_export_logs() -> str:
        return "guide updated"

    async def run():
        app = server.streamable_http_app(stateless_http=True, json_response=True)
        vm = UbuntuMcpClient("http://127.0.0.1:8765/mcp", "fake")
        client = httpx2.AsyncClient

        def injected(**kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer fake"
            return client(transport=httpx2.ASGITransport(app=app), **kwargs)

        async with app.router.lifespan_context(app):
            with patch("clanker_on_call.services.vm.httpx2.AsyncClient", injected):
                assert json.loads(await vm.read("tvguide_export_status")) == {"share_mounted": True}
                assert await vm.read("tvguide_export_logs") == "guide updated"
                with pytest.raises(PermissionError):
                    await vm.read("tvguide_rerun_export")

    asyncio.run(run())


def test_sdk_round_trip(jellyfin_tool, stale_guide):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            name, args = jellyfin_tool.spec.name, {}
        else:
            name, args = "submit_report", {"conclusion": "Read health", "confidence": "high", "narrative": "Read health",
                                           "remediation": "None needed.", "evidence_ids": ["tool-1"]}
        return httpx2.Response(200, json={
            "id": "msg", "type": "message", "role": "assistant", "model": "test",
            "content": [{"type": "tool_use", "id": f"tool-{len(requests)}", "name": name, "input": args}],
            "stop_reason": "tool_use", "stop_sequence": None,
            "usage": {"input_tokens": 20, "output_tokens": 10},
        })

    async def run():
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        async with AsyncAnthropic(api_key="fake", http_client=http, max_retries=0) as client:
            return await investigate(stale_guide, model=AnthropicModel(client, "test"),
                registry={jellyfin_tool.spec.name: jellyfin_tool}, policy=GuideReads(), limits=Limits())

    assert asyncio.run(run()).reason == StopReason.COMPLETED
    result = requests[1]["messages"][-1]["content"][0]
    assert result["tool_use_id"] == "tool-1"
    assert json.loads(result["content"])["data"]["healthy"] is True


def test_reject_invented_evidence(stale_guide):
    model = ScriptedModel(Turn(Outcome(StopReason.COMPLETED, Report(
        conclusion="unverified", confidence="low", narrative="unverified", remediation="none",
        evidence_ids=["absent"])), 1, 2))
    result = asyncio.run(investigate(stale_guide, model=model, registry={}, policy=GuideReads(), limits=Limits()))
    assert result.reason == StopReason.INCONCLUSIVE


def test_budget_before_batch(stale_guide):
    model = ScriptedModel(Turn((ToolCall("a","x",{}), ToolCall("b","y",{})), 1, 2))
    result = asyncio.run(investigate(stale_guide, model=model, registry={}, policy=GuideReads(),
                                     limits=Limits(max_calls=1)))
    assert result.reason == StopReason.BUDGET_EXHAUSTED


def test_daily_investigation_limit(tmp_path, monkeypatch):
    from clanker_on_call.runtime import Runtime

    monkeypatch.setenv("CLANKER_DATA", str(tmp_path))
    monkeypatch.setenv("CLANKER_AUTO", "false")
    for key in ("VM_MCP_TOKEN", "JELLYFIN_API_KEY"):
        monkeypatch.setenv(key, "unused")
        monkeypatch.delenv(key + "_FILE", raising=False)
    monkeypatch.delenv("CLANKER_DAILY_RUNS_FILE", raising=False)
    with patch("clanker_on_call.runtime.load_checks", return_value=[]), patch(
        "clanker_on_call.runtime.investigation_tools", return_value={}
    ):
        monkeypatch.setenv("CLANKER_DAILY_RUNS", "3")
        assert Runtime().daily == 3
        monkeypatch.setenv("CLANKER_DAILY_RUNS", "")
        runtime = Runtime()
    assert runtime.daily == 20
    for _ in range(20):
        run = Incident("manual", "guide", "test")
        assert runtime.history.reserve(run, "", runtime.daily, 60) is None
        runtime.history.update(run, [], "completed")
    assert runtime.history.reserve(Incident("manual", "guide", "test"), "", runtime.daily, 60) == "daily limit"


def test_history_and_dashboard(tmp_path):
    history = History(tmp_path)
    runtime = SimpleNamespace(history=history, auto=False, interval=30, limits=Limits())
    incident = Incident("monitor", "guide", "failed")
    assert history.snapshot() == {"samples": [], "runs": []}
    history.record([{"name": "guide","status":"failing"}], "failed")
    assert history.reserve(incident, "failed", 2, 60) is None
    history.update(incident, [], "completed", {"summary": "done"})
    history = History(tmp_path)
    assert history.reserve(incident, "failed", 2, 60) == "already investigated"
    history.record([], "")
    new = Incident("monitor", "guide", "failed")
    assert history.reserve(new, "failed", 2, 60) is None
    history.update(new, [], "error")
    assert history.reserve(Incident("manual", "x", "x"), "", 2, 60) == "daily limit"

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=dashboard(runtime)),
                                      base_url="http://test") as client:
            assert "Clanker on Call" in (await client.get("/")).text
            assert (await client.get("/api/status")).json()["runs"][1]["report"]["summary"] == "done"
            assert (await client.post("/api/status")).status_code == 405
    asyncio.run(run())


def test_polling_lifespan(tmp_path, monkeypatch):
    from clanker_on_call.runtime import Runtime

    class Check:
        name = "export"

        def check(self):
            return False, "share is not mounted"

    async def run():
        monkeypatch.setenv("CLANKER_DATA", str(tmp_path))
        monkeypatch.setenv("CLANKER_AUTO", "false")
        for key in ("VM_MCP_TOKEN", "JELLYFIN_API_KEY"):
            monkeypatch.setenv(key, "unused")
            monkeypatch.delenv(key + "_FILE", raising=False)
        with patch("clanker_on_call.runtime.load_checks", return_value=[Check()]), patch(
            "clanker_on_call.runtime.investigation_tools", return_value={}
        ):
            runtime = Runtime()
        app = dashboard(runtime)
        async with app.router.lifespan_context(app):
            async with asyncio.timeout(2):
                while not runtime.history.snapshot()["samples"]:
                    await asyncio.sleep(0.01)
            data = runtime.history.snapshot()
            assert data["samples"][0]["checks"][0]["status"] == "failing"
            assert data["runs"] == []

    asyncio.run(run())


def test_real_catalog_uses_local_guide_and_no_writes(monkeypatch, tmp_path):
    from clanker_on_call.config import investigation_tools
    from clanker_on_call.tools.registry import Arguments

    guide = tmp_path / "guide.xml"
    guide.write_text('<tv><channel id="x"><lcn>24.1</lcn></channel></tv>')
    for name, value in {"TRUENAS_URL": "https://nas.invalid", "TRUENAS_API_KEY": "fake",
                        "TRUENAS_CERT_SHA256": "ab" * 32,
                        "GUIDE_CHANNELS": "24.1", "XMLTV_PATH": str(guide),
                        "HDHOMERUN_IP": "192.0.2.1",
                        "NPM_IP": "192.0.2.5", "NPM_TLS_SERVER_NAME": "proxy.invalid",
                        "GRAFANA_URL": "http://192.0.2.7:3000", "LOKI_URL": "http://192.0.2.7:3100",
                        "PROMETHEUS_URL": "http://192.0.2.7:30104", "GRAFANA_TOKEN": "glsa_fake", "NPM_EMAIL": "agent@example.invalid",
                        "NPM_PASSWORD": "fake",
                        "CLOUDFLARE_ACCOUNT_ID": "0" * 32, "CLOUDFLARE_TUNNEL_ID": "00000000-0000-0000-0000-000000000000",
                        "CLOUDFLARE_API_TOKEN": "fake",
                        "PIHOLE_IP": "192.0.2.53", "PIHOLE_API_VERSION": "5", "UBUNTU_HOST_METRICS": "true", "CALIBRE_WEB_URL": "http://192.0.2.9:8083",
                        "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "test",
                        "JELLYFIN_EXTERNAL_URL": "https://proxy.invalid",
                        "VM_MCP_URL": "http://unused", "VM_MCP_TOKEN": "test",
                        "CLANKER_INCLUDE_LOGS": "false"}.items():
        monkeypatch.setenv(name, value)
        monkeypatch.delenv(name+"_FILE", raising=False)
    tools = investigation_tools()
    assert set(tools) == GuideReads.names - {"get_export_logs"}
    result = asyncio.run(tools["get_xmltv_coverage"].execute(Arguments()))
    assert result["channels"]["24.1"]["coverage_hours"] == 0
    monkeypatch.setenv("CLANKER_INCLUDE_LOGS", "true")
    assert set(investigation_tools()) == GuideReads.names


def test_oversized_result_is_withheld(stale_guide, jellyfin_tool):
    from clanker_on_call.tools.dispatcher import dispatch

    name = jellyfin_tool.spec.name
    result = asyncio.run(dispatch(ToolCall("one", name, {}), incident=stale_guide,
                                  registry={name: jellyfin_tool}, policy=GuideReads(),
                                  limits=Limits(max_result_bytes=3)))
    assert result.truncated and result.data is None and result.error

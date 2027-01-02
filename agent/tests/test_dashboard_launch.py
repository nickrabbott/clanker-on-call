import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx2
import jwt
import pytest

from clanker_on_call.agent.models import Outcome, Report, StopReason, Turn
from clanker_on_call.config import Limits
from clanker_on_call.history import History
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.notifications import DeliveryError
from clanker_on_call.runtime import Runtime
from clanker_on_call.tools.registry import ToolCall, ToolSpec
from clanker_on_call.web import dashboard
from tests.fakes.model import ScriptedModel


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("CLANKER_SLACK_ALERTS", "false")
    monkeypatch.delenv("CLANKER_SLACK_ALERTS_FILE", raising=False)
    for name in ("CLANKER_ACCESS_TEAM", "CLANKER_ACCESS_AUD", "CLANKER_DASHBOARD_URL"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name + "_FILE", raising=False)
    runtime = Runtime.__new__(Runtime)
    runtime.history = History(tmp_path)
    runtime.daily = 1
    runtime.limits = Limits()
    runtime.provider = "anthropic"
    runtime.credentials = lambda: ("scripted", "private-key")
    runtime.service_secrets = ()
    runtime.tools = {"get_export_status": SimpleNamespace(
        spec=ToolSpec("get_export_status", "read export status"),
        execute=AsyncMock(return_value={"timer_active": False}),
    )}
    for _ in range(2):
        runtime.history.record([{"name": "export", "status": "failing", "detail": "timer inactive"}],
                               "export", policies={"export": resolve_policy("high")})
    identifier = runtime.history.incidents()[0]["id"]
    return runtime, "/api/incidents/" + identifier


@pytest.mark.parametrize("delivery", ["accepted", "unconfirmed", "muted", "disabled"])
def test_dashboard_manual_run(server, tmp_path, monkeypatch, delivery):
    runtime, path = server
    provider = AsyncMock()
    monkeypatch.setenv("CLANKER_DASHBOARD_URL", "https://ops.example.org")
    if delivery != "disabled":
        monkeypatch.setenv("CLANKER_SLACK_ALERTS", "true")
    monkeypatch.delenv("SLACK_WEBHOOK_URL_FILE", raising=False)
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "mock")
    runtime.suppress_notifications = delivery == "muted"
    if delivery == "unconfirmed":
        provider.send.side_effect = DeliveryError("unavailable")
    model = ScriptedModel(
        Turn((ToolCall("a", "get_export_status", {}),), 2, 3),
        Turn(Outcome(StopReason.COMPLETED, Report(conclusion="Timer inactive", confidence="high", narrative="Timer inactive", remediation="Review the incident.", evidence_ids=["a"])), 4, 5),
    )
    origin = "http://127.0.0.1:8080"
    payload = {"request_id": str(uuid4()), "guidance": "Check the timer"}

    async def run():
        url = path + "/investigations"
        transport = httpx2.ASGITransport(app=dashboard(runtime, local=True))
        async with httpx2.AsyncClient(transport=transport, base_url=origin) as client:
            assert (await client.get(path)).json()["can_launch"]
            assert (await client.get(url)).status_code == 405
            for headers in ({}, {"origin": "https://other.invalid"}):
                assert (await client.post(url, json=payload, headers=headers)).status_code == 403
            client.headers["origin"] = origin
            assert (await client.post(url, json={**payload, "tool": "write"})).status_code == 400
            assert runtime.history.snapshot()["runs"] == []
            first, second = await asyncio.gather(client.post(url, json=payload), client.post(url, json=payload))
            assert sorted([first.status_code, second.status_code]) == [202, 409]
            result = first if first.status_code == 202 else second
            report = "/investigations/" + result.json()["id"]
            runtime.history = History(tmp_path)
            assert (await client.get(report)).status_code == 200
            saved = (await client.get("/api" + report)).json()
            assert saved["report"]["conclusion"] == "Timer inactive"
            assert saved["incident_id"] == path.split("/")[-1]
            assert saved["incident_check"] == "export"
            assert runtime.history.snapshot()["runs"][0]["incident_check"] == "export"
            assert (await client.get(path)).json()["runs"][0]["id"] == saved["id"]
            assert (await client.post(url, json={"request_id": str(uuid4())})).status_code == 429
            assert len(model.requests) == 2
            context = model.requests[0][0]
            assert "Check the timer" in context.instructions
            assert json.loads(context.problem)["checks"] == {"export": "failing"}
            assert "timer inactive" in context.problem and "timer inactive" not in context.instructions
    with patch("clanker_on_call.runtime.SlackWebhook", return_value=provider), patch(
        "clanker_on_call.runtime.AsyncAnthropic"
    ), patch(
        "clanker_on_call.runtime.AnthropicModel", return_value=model
    ):
        asyncio.run(run())
    if delivery in ("muted", "disabled"):
        provider.send.assert_not_awaited()
    else:
        provider.send.assert_awaited_once()
        notice = provider.send.await_args.args[0]
        saved = runtime.history.snapshot()["runs"][0]
        assert notice.url == "https://ops.example.org/investigations/" + saved["id"]
        assert notice.link_label == "View investigation"
        assert saved["incident_id"][:8] in notice.body
        assert "Timer inactive" in notice.body and "Check the timer" not in notice.body


def test_remote_requires_access_and_origin(server, monkeypatch):
    runtime, path = server
    origin = "https://ops.example.org"
    url = path + "/investigations"
    def unavailable():
        raise ValueError("unavailable")

    runtime.credentials = unavailable

    async def post(headers):
        transport = httpx2.ASGITransport(app=dashboard(runtime))
        async with httpx2.AsyncClient(transport=transport, base_url=origin) as client:
            return await client.post(url, headers=headers, json={"request_id": str(uuid4())})

    headers = {"origin": origin, "cf-access-jwt-assertion": "test"}
    assert asyncio.run(post(headers)).status_code == 403
    monkeypatch.setenv("CLANKER_DASHBOARD_URL", origin)
    monkeypatch.setenv("CLANKER_ACCESS_TEAM", "example")
    monkeypatch.setenv("CLANKER_ACCESS_AUD", "application")
    assert asyncio.run(post({"origin": origin})).status_code == 403
    assert asyncio.run(post(headers)).status_code == 403
    with patch.object(jwt, "get_unverified_header", return_value={"alg": "RS256"}), patch.object(
        jwt.PyJWKClient, "get_signing_key_from_jwt"
    ), patch.object(jwt, "decode") as validate:
        validate.side_effect = jwt.InvalidAudienceError()
        assert asyncio.run(post(headers)).status_code == 403
        assert runtime.history.snapshot()["runs"] == []
        validate.side_effect = None
        assert asyncio.run(post(headers)).status_code == 202
        assert validate.call_args.kwargs["issuer"] == "https://example.cloudflareaccess.com"
        assert validate.call_args.kwargs["audience"] == "application"
        assert runtime.history.snapshot()["runs"][0]["state"] == "error"


def test_no_notify_suppresses_configured_slack(server, monkeypatch):
    runtime, _ = server
    runtime.checks = [SimpleNamespace(name="export", check=lambda: (False, "timer inactive"))]
    runtime.auto = False
    runtime.interval = 0.01
    runtime.suppress_notifications = True
    monkeypatch.setenv("CLANKER_SLACK_ALERTS", "true")
    monkeypatch.setenv("SLACK_WEBHOOK_URL_FILE", "/does/not/exist")

    async def poll():
        async with asyncio.TaskGroup() as tasks:
            task = tasks.create_task(runtime.poll())
            async with asyncio.timeout(2):
                while len(runtime.history.snapshot()["samples"]) < 3:
                    await asyncio.sleep(0.01)
            task.cancel()

    with patch("clanker_on_call.runtime.SlackWebhook") as webhook:
        asyncio.run(poll())
        webhook.assert_not_called()


def test_free_form_investigations_from_the_dashboard(server, monkeypatch):
    runtime, _ = server
    runtime.daily, runtime.interval, runtime.auto = 1, 3600, False
    model = ScriptedModel(
        Turn((ToolCall("a", "get_export_status", {}),), 2, 3),
        Turn(Outcome(StopReason.COMPLETED, Report(conclusion="Nothing is slow", confidence="low",
                                                  narrative="DNS answers quickly.", remediation="- Capture a slow page.",
                                                  evidence_ids=["a"])), 4, 5),
    )
    origin = "http://127.0.0.1:8080"
    question = "Web pages feel slow to load on the LAN"

    async def run():
        transport = httpx2.ASGITransport(app=dashboard(runtime, local=True))
        async with httpx2.AsyncClient(transport=transport, base_url=origin) as client:
            assert (await client.get("/api/status")).json()["can_ask"] is True
            payload = {"request_id": str(uuid4()), "question": question}
            for headers in ({}, {"origin": "https://other.invalid"}):
                assert (await client.post("/api/investigations", json=payload, headers=headers)).status_code == 403
            client.headers["origin"] = origin
            for bad in ({"request_id": str(uuid4()), "question": "?"}, {**payload, "guidance": "x"},
                        {"request_id": str(uuid4()), "question": "x" * 1001}):
                assert (await client.post("/api/investigations", json=bad)).status_code == 400
            started = await client.post("/api/investigations", json=payload)
            assert started.status_code == 202
            saved = (await client.get("/api/investigations/" + started.json()["id"])).json()
            assert saved["source"] == "manual" and saved["report"]["conclusion"] == "Nothing is slow"
            assert saved["incident_id"] is None
            context = model.requests[0][0]
            assert json.loads(context.problem)["resource"] == "homelab"
            assert question in context.problem and "coverage as unknown" not in context.instructions
            over = await client.post("/api/investigations", json={"request_id": str(uuid4()), "question": question})
            assert over.status_code == 429 and "daily" in over.json()["error"]

    with patch("clanker_on_call.runtime.AsyncAnthropic"), patch(
            "clanker_on_call.runtime.AnthropicModel", return_value=model):
        asyncio.run(run())


def test_remote_dashboards_cannot_ask_without_access(server):
    runtime, _ = server
    runtime.interval, runtime.auto = 3600, False

    async def run():
        transport = httpx2.ASGITransport(app=dashboard(runtime, local=False))
        async with httpx2.AsyncClient(transport=transport, base_url="https://ops.example.org") as client:
            assert (await client.get("/api/status")).json()["can_ask"] is False
            response = await client.post("/api/investigations", json={"request_id": str(uuid4()), "question": "Check DNS"},
                                         headers={"origin": "https://ops.example.org"})
            assert response.status_code == 403
    asyncio.run(run())


def test_manual_investigations_stay_read_only(server, monkeypatch):
    """Every remediation switch on: a manual investigation still gets only read tools and the read policy."""
    runtime, path = server
    runtime.daily, runtime.interval, runtime.auto = 5, 3600, True
    runtime.allow_refresh = runtime.allow_redeploy = True
    runtime.vm_starts = ("ubuntu",)
    model = ScriptedModel(
        Turn((ToolCall("a", "get_export_status", {}),), 2, 3),
        Turn(Outcome(StopReason.COMPLETED, Report(conclusion="Read only", confidence="high", narrative="Read.",
                                                  remediation="- Nothing.", evidence_ids=["a"])), 4, 5),
    ) 
    origin = "http://127.0.0.1:8080"

    async def run():
        transport = httpx2.ASGITransport(app=dashboard(runtime, local=True))
        async with httpx2.AsyncClient(transport=transport, base_url=origin, headers={"origin": origin}) as client:
            started = await client.post("/api/investigations", json={"request_id": str(uuid4()),
                                                                     "question": "Restart Jellyfin and refresh the guide"})
            assert started.status_code == 202

    with patch("clanker_on_call.runtime.AsyncAnthropic"), patch(
            "clanker_on_call.runtime.AnthropicModel", return_value=model):
        asyncio.run(run())
    offered = {spec.name for spec in model.requests[0][1]}
    assert offered == {"get_export_status"}
    assert not offered & {"refresh_jellyfin_guide", "redeploy_jellyfin", "start_truenas_vm"}

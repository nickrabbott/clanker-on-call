import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx2
import pytest

from clanker_on_call.config import Limits, SettingError, dashboard_url
from clanker_on_call.history import History
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.notifications.incidents import deliver_pending
from clanker_on_call.notifications.slack import SlackWebhook
from clanker_on_call.web import dashboard


def record(history, *statuses):
    for status in statuses:
        check = {"name": "export", "status": status,
                 "detail": "private" if status == "unknown" else "Timer checked"}
        history.record([check], "", policies={"export": resolve_policy("high")}, notify=True)


@pytest.mark.parametrize("value", [
    "http://ops.example.org", "https://user:password@example.org", "https://ops.example.org/?key=x",
    "https://ops.example.org#fragment", "https://ops.example.org:99999", "https://bad|link>",
])
def test_reject_unsafe_origin(monkeypatch, value):
    monkeypatch.delenv("CLANKER_DASHBOARD_URL_FILE", raising=False)
    monkeypatch.setenv("CLANKER_DASHBOARD_URL", value)
    with pytest.raises(SettingError) as error:
        dashboard_url()
    assert value not in str(error.value)


def test_incident_links_across_restart(tmp_path, monkeypatch):
    origin = "https://ops.example.org"
    monkeypatch.delenv("CLANKER_DASHBOARD_URL_FILE", raising=False)
    monkeypatch.setenv("CLANKER_DASHBOARD_URL", origin + "/")
    history = History(tmp_path)
    record(history, "unknown", "unknown", "unknown")
    provider = SlackWebhook("https://hooks.slack.com/services/test/channel/token")
    payloads = []

    def accept(request):
        payloads.append(json.loads(request.content))
        return httpx2.Response(200, text="ok")

    client = httpx2.AsyncClient
    with patch.object(httpx2, "AsyncClient", lambda **kw: client(transport=httpx2.MockTransport(accept), **kw)):
        asyncio.run(deliver_pending(history, provider, {"export"}, dashboard_url()))
        history = History(tmp_path)
        record(history, "ok", "ok")
        asyncio.run(deliver_pending(history, provider, {"export"}, dashboard_url()))

    identifier = history.incidents()[0]["id"]
    path = "/incidents/" + identifier
    assert len(payloads) == 2
    for payload in payloads:
        assert payload["blocks"][-1]["text"]["text"] == f"<{origin}{path}|View incident>"
        assert payload["unfurl_links"] is False
        assert "private" not in str(payload)

    async def visit():
        runtime = SimpleNamespace(history=history, auto=False, interval=60, limits=Limits(), run=AsyncMock())
        async with client(transport=httpx2.ASGITransport(app=dashboard(runtime)), base_url=origin) as browser:
            assert (await browser.get("/api/status")).json()["incidents"][0]["state"] == "resolved"
            assert (await browser.get(path)).status_code == 200
            response = await browser.get("/api" + path)
            assert response.headers["cache-control"] == "no-store"
            assert "private" not in response.text
            events = response.json()["events"]
            assert events[0]["priority"] == "high"
            assert [e["event"] for e in events] == [
                "pending · unknown", "open · unknown", "open notification · accepted",
                "recovering · ok", "resolved · ok", "resolved notification · accepted",
            ]
            assert (await browser.post(path)).status_code == 405
            assert (await browser.get("/incidents/" + "0" * 32)).status_code == 404
            runtime.run.assert_not_awaited()
    asyncio.run(visit())


def test_retention_and_upgrade(tmp_path):
    history = History(tmp_path, days=1)
    record(history, "failing", "failing")
    identifier = history.incidents()[0]["id"]
    with history.connect() as db:
        db.execute("DROP TABLE incident_events")
        db.execute("UPDATE snapshots SET at=0")
    history = History(tmp_path, days=1)
    assert history.incident(identifier)["events"] == []
    record(history, "ok", "ok")
    with history.connect() as db:
        assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 2
        db.execute("UPDATE check_incidents SET resolved=0")
    history.record([], "")
    assert history.incident(identifier) is None
    with history.connect() as db:
        assert db.execute("SELECT count(*) FROM incident_events").fetchone()[0] == 0


def test_active_card_links_only_current_incident_latest_run(tmp_path):
    from clanker_on_call.incidents.models import Incident

    history = History(tmp_path)
    record(history, "failing")
    pending = history.incidents()[0]
    assert pending["latest_run_id"] is None
    record(history, "failing")

    def start(identifier):
        run = Incident("manual", "export", "test")
        assert history.reserve(run, "", 30, 60, incident_id=identifier) is None
        return run

    for _ in range(2):
        run = start(pending["id"])
        assert history.incidents()[0]["latest_run_id"] == str(run.id)
        history.update(run, [], "completed")
    for _ in range(21):
        other = start(None)
        history.update(other, [], "completed")
    assert history.incidents()[0]["latest_run_id"] == str(run.id)
    record(history, "ok")
    assert history.incidents()[0]["latest_run_id"] == str(run.id)
    record(history, "ok", "failing")
    current, resolved = history.incidents()
    assert current["id"] != resolved["id"]
    assert current["latest_run_id"] is None
    assert "latest_run_id" not in resolved


def test_configuration_only_exposes_public_settings(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL_FILE", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "example-model")
    monkeypatch.setenv("CLANKER_SLACK_ALERTS", "true")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "private-webhook")
    runtime = SimpleNamespace(provider="openai", daily=11, history=SimpleNamespace(days=20),
                              limits=Limits(), tools={"get_export_status": object()},
                              suppress_notifications=True, service_secrets=("private-token",))

    async def check():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=dashboard(runtime)),
                                      base_url="http://localhost") as browser:
            response = await browser.get("/api/configuration")
            assert response.headers["cache-control"] == "no-store"
            assert response.json() == {
                "provider": "openai", "model": "example-model", "daily": 11, "history_days": 20,
                "slack": False, "slack_approval": "disabled", "tools": ["get_export_status"], "deadline": 600,
                "tool_timeout": 30, "calls": 60, "turns": 20, "settings_file": False,
            }
            assert (await browser.post("/api/configuration", json={"daily": 99})).status_code == 405

    asyncio.run(check())

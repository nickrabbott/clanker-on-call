import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest

from clanker_on_call.approvals import Approvals
from clanker_on_call.history import History
from clanker_on_call.notifications.slack_approvals import SlackApprovals, configured, review_blocks
from clanker_on_call.web import dashboard


@pytest.fixture
def gate(tmp_path):
    guest = AsyncMock()
    guest.preview.return_value = dict(scope="security", reboot_required=True, packages=[
        dict(name="nvidia-driver-535", current="1", target="2", security=True),
        dict(name="driver-580", current=None, target="3", security=False)])
    vm = Mock()
    vm.export_status.return_value = dict(timer_active=True, share_mounted=True, active_state="inactive", result="success")
    actions = Approvals(History(tmp_path), {"security"}, guest=guest, vm=vm)
    gate = SlackApprovals(actions, "Beta", "T1", "A1", "C1", "U1", "bot", "app")
    gate.online = True
    gate.api = AsyncMock(return_value=dict(channel="C1", ts="1.2"))
    return gate


def interaction(key, op="approve"):
    return dict(type="block_actions", api_app_id="A1", team={"id":"T1"}, channel={"id":"C1"},
                user={"id":"U1"}, message={"ts":"1.2"}, trigger_id="trigger",
                actions=[dict(value=key, action_id="maintenance_" + op)])


async def share(gate):
    key = (await gate.actions.preview("owner", "security"))["id"]
    await gate.send("owner", key)
    return key


def test_request_from_dashboard_and_verify(gate):
    async def exercise():
        runtime = SimpleNamespace(approvals=gate.actions, slack_gate=gate)
        path = "/api/maintenance/decision"
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=dashboard(runtime, local=True)),
                                      base_url="http://localhost") as client:
            assert (await client.get("/api/maintenance")).json()["slack_approval"] == "connected"
            assert (await client.post(path, json={"op":"slack"})).status_code == 403
            client.headers["origin"] = "http://localhost"
            key = (await client.post(path, json={"op":"preview", "scope":"security"})).json()["id"]
            body = {"op":"slack", "id":key}
            assert (await client.post(path, json={**body, "scope":"all"})).status_code == 409
            assert (await client.post(path, json=body)).status_code == 200
            assert (await client.post(path, json=body)).status_code == 409
            card = gate.api.call_args.kwargs["blocks"]
            assert "High impact" in card[1]["text"]["text"]
            assert "Reboot already pending" in card[1]["text"]["text"]
            assert "confirm" in card[-1]["elements"][1]
            await gate.handle(interaction(key, "review"))
            assert gate.api.call_args.args == ("views.open",)
            assert "driver-580" in json.dumps(gate.api.call_args.kwargs)
            gate.actions.guest.submit.assert_not_called()
            await asyncio.gather(gate.dispatch(interaction(key)), gate.dispatch(interaction(key)))
            gate.actions.guest.submit.assert_awaited_once()
            assert (await client.post(path, json={"op":"approve", "id":key})).status_code == 409
            await gate.sync()
            assert "verifying" in gate.api.call_args.kwargs["text"]
            gate.actions.guest.status.return_value = "complete"
            await gate.actions.tick()
            await gate.sync()
            assert gate.api.call_args.args == ("chat.update",)
            assert "verified · reboot required" in gate.api.call_args.kwargs["text"]
            assert '"actions"' not in json.dumps(gate.api.call_args.kwargs)
            with gate.actions.history.connect() as db:
                assert db.execute("SELECT decided_by FROM slack_decisions").fetchone()[0] == "U1"
    asyncio.run(exercise())


@pytest.mark.parametrize("field,value", [
    ("team", {"id":"T2"}), ("user", {"id":"U2"}), ("channel", {"id":"C2"}),
    ("message", {"ts":"0.0"}), ("api_app_id", "A2"), ("type", "event_callback"),
])
def test_mismatched_interaction(gate, field, value):
    key = asyncio.run(share(gate))
    asyncio.run(gate.handle({**interaction(key), field:value}))
    gate.actions.guest.submit.assert_not_called()
    assert not gate.actions.activity()


def test_shared_slack_plan_outlives_dashboard_and_cleanup(gate):
    key = asyncio.run(gate.actions.preview("owner", "security"))["id"]
    with pytest.raises(ValueError):
        asyncio.run(gate.send("other", key))
    asyncio.run(gate.send("owner", key))
    with gate.actions.history.connect() as db:
        db.execute("UPDATE maintenance_actions SET created=0")
    asyncio.run(gate.actions.preview("owner", "security"))
    with pytest.raises(ValueError):
        asyncio.run(gate.actions.decide("owner", key, True))
    asyncio.run(gate.sync())
    gate.api.assert_awaited_once()
    asyncio.run(gate.handle(interaction(key, "review")))
    assert gate.api.call_args.args == ("views.open",)
    asyncio.run(gate.handle(interaction(key)))
    asyncio.run(gate.handle(interaction(key)))
    gate.actions.guest.submit.assert_awaited_once()


def test_changed_plan_and_reject(gate):
    key = asyncio.run(share(gate))
    gate.actions.guest.preview.return_value["packages"][0]["target"] = "5"
    asyncio.run(gate.handle(interaction(key)))
    assert gate.actions.activity()[0]["state"] == "blocked"
    key = asyncio.run(share(gate))
    asyncio.run(gate.handle(interaction(key, "reject")))
    asyncio.run(gate.handle(interaction(key)))
    assert gate.actions.activity()[0]["state"] == "rejected"
    gate.actions.guest.submit.assert_not_called()


def test_large_plan_never_truncated(gate):
    plan = gate.actions.guest.preview.return_value
    plan["packages"] = [dict(name="a"*150, current="1", target="2", security=True)] * 500
    with pytest.raises(ValueError):
        review_blocks(plan)


def test_beta_isolation_and_muting(monkeypatch, gate):
    monkeypatch.setenv("CLANKER_SLACK_APPROVALS", "true")
    assert configured(gate.actions, beta=True, muted=False) is None
    assert configured(gate.actions, beta=False, muted=True) is None


def test_socket_ack_before_execution(gate):
    async def exercise():
        key = await share(gate)
        socket = AsyncMock()
        socket.__aiter__.return_value = [
            json.dumps({"type":"hello", "connection_info":{"app_id":"A1"}}),
            json.dumps(dict(type="interactive", envelope_id="event", payload=interaction(key))),
        ]
        async def submit(plan):
            assert json.loads(socket.send.await_args.args[0]) == {"envelope_id":"event"}
        gate.actions.guest.submit.side_effect = submit
        gate.api.return_value = {"bot_id":"B1", "team_id":"T1", "url":"wss://wss.slack.com/link/"}
        with patch("clanker_on_call.notifications.slack_approvals.connect") as connection:
            connection.return_value.__aenter__.return_value = socket
            task = asyncio.create_task(gate.run())
            try:
                async with asyncio.timeout(3):
                    while not gate.actions.guest.submit.await_count:
                        await asyncio.sleep(.01)
                assert gate.actions.activity()[0]["state"] == "verifying"
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
    asyncio.run(exercise())


def test_connection_without_maintenance_grants(monkeypatch):
    monkeypatch.setenv("BETA_CLANKER_SLACK_APPROVALS", "true")
    for key, value in dict(TEAM_ID="T1", APP_ID="A1", CHANNEL_ID="C1", USER_ID="U1",
                           BOT_TOKEN="xoxb-test", APP_TOKEN="xapp-test").items():
        monkeypatch.setenv("BETA_SLACK_APPROVAL_" + key, value)
    gate = configured(None, beta=True, muted=False)
    gate.online = True
    gate.api = AsyncMock()

    async def exercise():
        runtime = SimpleNamespace(approvals=None, slack_gate=gate)
        app = dashboard(runtime, local=True)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as client:
            result = (await client.get("/api/maintenance")).json()
            assert result["actions"] == [] and result["slack_approval"] == "connected"
            assert (await client.post("/api/maintenance/decision", headers={"origin":"http://localhost"},
                                      json={"op":"preview", "scope":"all"})).status_code == 403
        await gate.handle(interaction("ignored"))
        with pytest.raises(ValueError):
            await gate.send("owner", "ignored")
        gate.api.assert_not_called()
    asyncio.run(exercise())


def reboot_plan(gate):
    gate.actions.scopes = {"reboot"}
    gate.actions.guest.preview.return_value = dict(scope="reboot", packages=[], boot="one", reboot_required=True)


def test_scan_posts_reboot_only_when_enabled_and_required(gate):
    reboot_plan(gate)
    plan = gate.actions.guest.preview.return_value
    plan["preview_only"] = True
    asyncio.run(gate.watch.scan())
    plan.update(reboot_required=False, preview_only=False)
    asyncio.run(gate.watch.scan())
    gate.api.assert_not_called()
    plan["reboot_required"] = True
    asyncio.run(gate.watch.scan())
    assert gate.api.call_args.args == ("chat.postMessage",)
    assert "Ubuntu reboot" in gate.api.call_args.kwargs["text"]
    key = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    asyncio.run(gate.handle(interaction(key, "reject")))
    asyncio.run(gate.watch.scan())
    gate.api.assert_awaited_once()
    assert gate.actions.activity()[0]["state"] == "rejected"
    gate.actions.guest.submit.assert_not_called()


def test_persist_across_restart_and_new_boot(gate):
    reboot_plan(gate)
    asyncio.run(gate.watch.scan())
    restarted = SlackApprovals(gate.actions, "Beta", "T1", "A1", "C1", "U1", "bot", "app")
    restarted.online = True
    restarted.api = gate.api
    asyncio.run(restarted.watch.scan())
    gate.api.assert_awaited_once()
    gate.actions.guest.preview.return_value["boot"] = "two"
    asyncio.run(restarted.watch.scan())
    assert gate.api.await_count == 2


def test_legacy_expired_slack_notice_restored_after_restart(gate):
    reboot_plan(gate)
    asyncio.run(gate.watch.scan())
    original = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    with gate.actions.history.connect() as db:
        db.execute("UPDATE maintenance_actions SET created=0")
        db.execute("UPDATE slack_decisions SET displayed='expired'")
    restarted = SlackApprovals(gate.actions, "Beta", "T1", "A1", "C1", "U1", "bot", "app")
    restarted.api = gate.api
    asyncio.run(restarted.sync())
    assert gate.api.call_args.args == ("chat.update",)
    assert "expir" not in json.dumps(gate.api.call_args.kwargs).lower()
    buttons = gate.api.call_args.kwargs["blocks"][-1]["elements"]
    assert buttons[1]["action_id"] == "maintenance_approve"
    assert buttons[1]["value"] == original
    asyncio.run(restarted.sync())
    assert gate.api.await_count == 2
    asyncio.run(restarted.handle(interaction(original, "reject")))
    assert gate.actions.activity()[0]["state"] == "rejected"
    gate.actions.guest.submit.assert_not_called()


def test_scan_continues_after_unavailable_scope_and_recovers(gate):
    gate.actions.scopes = {"reboot", "security"}
    patch = gate.actions.guest.preview.return_value
    gate.actions.guest.preview.side_effect = [TimeoutError(), patch, TimeoutError(), patch]
    gate.api.side_effect = [TimeoutError(), {"channel":"C1", "ts":"1.2"}]
    asyncio.run(gate.watch.scan())
    with gate.actions.history.connect() as db:
        db.execute("UPDATE maintenance_notices SET next_attempt=0")
    asyncio.run(gate.watch.scan())
    assert gate.api.await_count == 2
    assert "Ubuntu security updates" in gate.api.call_args.kwargs["text"]
    gate.actions.guest.submit.assert_not_called()


def test_scan_jellyfin_respects_occupied_playback(gate):
    gate.actions.scopes = {"jellyfin"}
    gate.actions.nas = Mock()
    gate.actions.nas.update_details.return_value = dict(name="jellyfin", state="RUNNING",
        custom_app=False, upgrade_available=True, version="1", upgrade_version="2",
        human_version="11", upgrade_human_version="12")
    gate.actions.jellyfin = Mock()
    gate.actions.jellyfin.probe_health.return_value = {"healthy":True}
    gate.actions.jellyfin.playback = AsyncMock(side_effect=[{"occupied":1},{"occupied":0}])
    gate.actions.jellyfin.recordings = AsyncMock(return_value={"recording": 0, "upcoming": 0})
    asyncio.run(gate.watch.scan())
    gate.api.assert_not_called()
    asyncio.run(gate.watch.scan())
    gate.api.assert_awaited_once()
    assert "Jellyfin upgrade" in gate.api.call_args.kwargs["text"]
    gate.actions.nas.upgrade_jellyfin.assert_not_called()


def test_connection_announces_pending_reboot_without_dashboard(gate):
    reboot_plan(gate)
    gate.online = False

    async def exercise():
        posted = asyncio.Event()

        async def events():
            yield json.dumps({"type": "hello", "connection_info": {"app_id": "A1"}})
            await asyncio.Event().wait()

        async def api(method, **payload):
            if method == "chat.postMessage":
                assert "Ubuntu reboot" in payload["text"]
                posted.set()
                return {"channel": "C1", "ts": "1.2"}
            return {"bot_id": "B1", "team_id": "T1", "url": "wss://wss.slack.com/link/"}

        gate.api.side_effect = api
        with patch("clanker_on_call.notifications.slack_approvals.connect") as connection:
            socket = connection.return_value.__aenter__.return_value
            socket.__aiter__.side_effect = events
            task = asyncio.create_task(gate.run())
            try:
                await asyncio.wait_for(posted.wait(), timeout=3)
                gate.actions.guest.submit.assert_not_called()
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

    asyncio.run(exercise())


@pytest.fixture
def redeploy_gate(gate):
    actions = gate.actions
    actions.scopes = {"redeploy"}
    actions.nas, actions.jellyfin = Mock(), Mock()
    actions.nas.app_status.return_value = dict(name="jellyfin", state="RUNNING", custom_app=False,
                                               version="1", human_version="12_1")
    actions.nas.redeploy_jellyfin.return_value = {"job_id": 123}
    actions.jellyfin.probe_health.return_value = {"healthy": False}
    actions.jellyfin.playback = AsyncMock(return_value={"occupied": 0})
    actions.jellyfin.recordings = AsyncMock(return_value={"recording": 0, "upcoming": 0})
    actions.history.incidents = Mock(return_value=[
        dict(id="incident-1", check="jellyfin", state="open", last_status="failing")])
    return gate


def test_supervised_redeploy(redeploy_gate):
    gate = redeploy_gate
    actions = gate.actions
    asyncio.run(gate.watch.scan())
    assert "Jellyfin redeploy" in gate.api.call_args.kwargs["text"]
    key = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    actions.nas.redeploy_jellyfin.assert_not_called()
    asyncio.run(gate.handle(interaction(key)))
    actions.nas.redeploy_jellyfin.assert_called_once()
    actions.nas.upgrade_jellyfin.assert_not_called()
    actions.nas.job_status.return_value = dict(method="app.upgrade", state="SUCCESS")
    actions.jellyfin.probe_health.return_value = {"healthy": True}
    asyncio.run(actions.tick())
    assert actions.activity()[0]["state"] == "verifying"
    actions.nas.job_status.return_value["method"] = "app.redeploy"
    asyncio.run(actions.tick())
    assert actions.activity()[0]["state"] == "verified"
    actions.jellyfin.probe_health.return_value = {"healthy": False}
    with pytest.raises(ValueError):
        asyncio.run(actions.preview("operator", "redeploy", "incident-1"))


@pytest.mark.parametrize("change", ["recovered", "unknown", "new", "occupied", "ambiguous", "version"])
def test_redeploy_rechecks_before_submission(redeploy_gate, change):
    actions = redeploy_gate.actions
    key = asyncio.run(actions.preview("operator", "redeploy", "incident-1"))["id"]
    if change in ("recovered", "unknown"):
        actions.jellyfin.probe_health.return_value = {"healthy": True if change == "recovered" else None}
    elif change == "new":
        actions.history.incidents.return_value[0]["id"] = "incident-2"
    elif change == "version":
        actions.nas.app_status.return_value["version"] = "2"
    else:
        actions.jellyfin.playback.return_value = {"occupied": 1 if change == "occupied" else False}
    assert asyncio.run(actions.decide("operator", key, True)) == "blocked"
    actions.nas.redeploy_jellyfin.assert_not_called()


def test_no_redeploy_for_guide_or_unknown(redeploy_gate):
    actions = redeploy_gate.actions
    incident = actions.history.incidents.return_value[0]
    incident["check"] = "jellyfin-guide"
    asyncio.run(redeploy_gate.watch.scan())
    incident.update(check="jellyfin", last_status="unknown")
    asyncio.run(redeploy_gate.watch.scan())
    redeploy_gate.api.assert_not_called()
    actions.nas.app_status.assert_not_called()


def test_both_grants_healthy_jellyfin_only_offers_versioned_upgrade(redeploy_gate):
    gate = redeploy_gate
    actions = gate.actions
    actions.scopes = {"jellyfin", "redeploy"}
    actions.history.incidents.return_value = []
    actions.jellyfin.probe_health.return_value = {"healthy": True}
    actions.nas.update_details.return_value = dict(actions.nas.app_status.return_value,
        upgrade_available=True, upgrade_version="2", upgrade_human_version="13_2")
    actions.nas.upgrade_jellyfin.return_value = {"job_id": 44}
    asyncio.run(gate.watch.scan())
    gate.api.assert_awaited_once()
    assert "Jellyfin upgrade" in gate.api.call_args.kwargs["text"]
    actions.nas.upgrade_jellyfin.assert_not_called()
    key = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    asyncio.run(gate.handle(interaction(key)))
    assert actions.nas.upgrade_jellyfin.call_args.args[0] == "2"
    actions.nas.redeploy_jellyfin.assert_not_called()


def test_dashboard_discovers_without_slack_or_approval_records(gate):
    from clanker_on_call.notifications.maintenance_watch import MaintenanceWatch

    actions = gate.actions
    watcher = MaintenanceWatch(None, actions)
    actions.guest.preview.return_value["preview_only"] = True
    asyncio.run(watcher.scan())
    assert actions.availability == {"security": {"state": "preview", "changes": 2}}
    actions.guest.preview.return_value["preview_only"] = False
    asyncio.run(watcher.scan())
    assert actions.availability == {"security": {"state": "ready", "changes": 2}}
    actions.guest.preview.side_effect = TimeoutError()
    asyncio.run(watcher.scan())
    assert actions.availability == {"security": {"state": "unknown"}}
    with actions.history.connect() as db:
        assert not db.execute("SELECT 1 FROM maintenance_actions").fetchone()
    gate.api.assert_not_called()


def test_redeploy_preview_requires_matching_incident(redeploy_gate):
    actions = redeploy_gate.actions
    for incident in (None, "other"):
        with pytest.raises(ValueError):
            asyncio.run(actions.preview("operator", "redeploy", incident))
    actions.nas.redeploy_jellyfin.assert_not_called()


@pytest.mark.parametrize("changed", [True, False])
def test_delayed_upgrade_requires_same_target_and_fresh_guard(redeploy_gate, changed):
    gate = redeploy_gate
    actions = gate.actions
    actions.scopes = {"jellyfin"}
    actions.jellyfin.probe_health.return_value = {"healthy": True}
    app = dict(actions.nas.app_status.return_value, upgrade_available=True, upgrade_version="2",
               upgrade_human_version="13_2")
    actions.nas.update_details.return_value = app
    asyncio.run(gate.watch.scan())
    key = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    assert "expir" not in json.dumps(gate.api.call_args.kwargs).lower()
    with actions.history.connect() as db:
        db.execute("UPDATE maintenance_actions SET created=0")
    if changed:
        app["upgrade_version"] = "3"
    actions.nas.upgrade_jellyfin.return_value = {"job_id": 42}
    asyncio.run(gate.handle(interaction(key)))
    if changed:
        actions.nas.upgrade_jellyfin.assert_not_called()
        assert actions.activity()[0]["state"] == "blocked"
    else:
        target, ready = actions.nas.upgrade_jellyfin.call_args.args
        assert target == "2" and ready()
        assert actions.activity()[0]["state"] == "verifying"


@pytest.mark.parametrize("approve", [True, False])
def test_independent_dashboard_decision_retires_slack_request(gate, approve):
    asyncio.run(gate.watch.scan())
    slack_key = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    dashboard_key = asyncio.run(gate.actions.preview("operator", "security"))["id"]
    assert dashboard_key != slack_key
    asyncio.run(gate.actions.decide("operator", dashboard_key, approve))
    asyncio.run(gate.sync())
    assert gate.api.call_args.args == ("chat.update",)
    assert "superseded" in gate.api.call_args.kwargs["text"]
    assert '"actions"' not in json.dumps(gate.api.call_args.kwargs["blocks"])
    asyncio.run(gate.handle(interaction(slack_key)))
    assert gate.actions.guest.submit.await_count == int(approve)


def test_new_plan_retires_old_buttons_even_if_version_returns(gate):
    asyncio.run(gate.watch.scan())
    key = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    gate.api.return_value["ts"] = "2.3"
    package = gate.actions.guest.preview.return_value["packages"][0]
    old = package["target"]
    package["target"] = "999"
    asyncio.run(gate.watch.scan())
    package["target"] = old
    asyncio.run(gate.handle(interaction(key)))
    gate.actions.guest.submit.assert_not_called()
    asyncio.run(gate.sync())
    assert gate.api.call_args.kwargs["ts"] == "1.2"
    assert "superseded" in gate.api.call_args.kwargs["text"]


def test_external_upgrade_clears_slack_request(redeploy_gate):
    gate = redeploy_gate
    actions = gate.actions
    actions.scopes = {"jellyfin"}
    actions.jellyfin.probe_health.return_value = {"healthy": True}
    actions.nas.update_details.return_value = dict(actions.nas.app_status.return_value,
        upgrade_available=True, upgrade_version="2", upgrade_human_version="13_2")
    asyncio.run(gate.watch.scan())
    actions.nas.update_details.return_value["upgrade_available"] = False
    asyncio.run(gate.watch.scan())
    asyncio.run(gate.sync())
    assert "superseded" in gate.api.call_args.kwargs["text"]
    actions.nas.upgrade_jellyfin.assert_not_called()


def test_supervised_redeploy_waits_for_recordings(redeploy_gate):
    gate = redeploy_gate
    actions = gate.actions
    asyncio.run(gate.watch.scan())
    key = gate.api.call_args.kwargs["blocks"][-1]["elements"][0]["value"]
    # A recording starts after the Slack offer but before the approval.
    actions.jellyfin.recordings.return_value = {"recording": 1, "upcoming": 0}
    asyncio.run(gate.handle(interaction(key)))
    actions.nas.redeploy_jellyfin.assert_not_called()

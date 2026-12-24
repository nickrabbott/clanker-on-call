import asyncio
import hashlib
import http.client
import io
import json
from unittest.mock import Mock

import pytest

from clanker_on_call.config import Limits, load_truenas, tool_factories
from clanker_on_call.diagnostics import _probe
from clanker_on_call.monitoring.checks.health import TrueNasProbe
from clanker_on_call.monitoring.checks.runner import Status, run_check
from clanker_on_call.services.truenas import TrueNasClient


@pytest.fixture
def peer(monkeypatch):
    sock = Mock()
    sock.getpeercert.return_value = b"cert"
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", lambda conn: setattr(conn, "sock", sock))
    monkeypatch.setenv("TRUENAS_URL", "https://nas.invalid:8443")
    monkeypatch.setenv("TRUENAS_CERT_SHA256", hashlib.sha256(b"cert").digest().hex(":"))
    monkeypatch.setenv("TRUENAS_API_KEY", "fake-key")
    return sock


def reply(peer, data, status=200):
    body = json.dumps(data).encode()
    peer.makefile.return_value = io.BytesIO(
        f"HTTP/1.1 {status} test\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
    )


def test_pin_checked_before_sending_any_bytes(peer):
    peer.getpeercert.return_value = b"rotated"
    check = TrueNasProbe(load_truenas())
    result = run_check(check)
    assert result.status == Status.UNKNOWN
    assert "fingerprint mismatch" in result.summary
    peer.sendall.assert_not_called()
    reply(peer, "READY")
    peer.getpeercert.return_value = b"cert"
    assert run_check(check).status == Status.OK
    sent = peer.sendall.call_args.args[0]
    assert b"GET /api/v2.0/system/state " in sent
    assert b"Authorization: Bearer fake-key" in sent


@pytest.mark.parametrize("status", [302, 401, 403])
def test_http_errors_keep_status_only(peer, status):
    reply(peer, "private", status)
    assert load_truenas().apps() == {"error": f"TrueNAS HTTP {status}", "status_code": status}
    peer.sendall.assert_called_once()


def test_inventory_and_updates(peer):
    row = dict(name="old", state="STOPPED", version="1", human_version="1_custom",
               custom_app=True, upgrade_available=False, config="private")
    for name, count in [("get_truenas_apps", 2), ("get_truenas_app_updates", 1)]:
        reply(peer, [row, dict(row, name="new", upgrade_available=True)])
        factory = next(make for spec, make in tool_factories().items() if spec.name == name)
        result = asyncio.run(_probe(name, factory, {}, Limits()))
        assert result.data["count"] == len(result.data["apps"]) == count
        assert "private" not in str(result)
        assert result.data["apps"][-1]["name"] == "new"
        assert b"GET /api/v2.0/app " in peer.sendall.call_args.args[0]


def test_invalid_app_response_is_not_empty_inventory(peer):
    reply(peer, [{"config": "private"}])
    assert load_truenas().updates() == {"error": "Invalid TrueNAS response"}


@pytest.mark.parametrize("url,pin", [("http://nas.invalid", "ab"*32), ("https://nas.invalid", "short")])
def test_invalid_settings(url, pin):
    with pytest.raises(ValueError):
        TrueNasClient(url, pin, "fake")


def test_pin_mismatch_reaches_notification(tmp_path):
    from unittest.mock import AsyncMock

    from clanker_on_call.history import History
    from clanker_on_call.incidents.policy import resolve_policy
    from clanker_on_call.notifications.incidents import deliver_pending

    history = History(tmp_path)
    provider = AsyncMock()
    for _ in range(3):
        history.record([{"name": "truenas", "status": "unknown",
                         "detail": "TrueNAS certificate fingerprint mismatch"}],
                       "", policies={"truenas": resolve_policy("high")}, notify=True)
    asyncio.run(deliver_pending(history, provider, {"truenas"}))
    assert "fingerprint mismatch" in provider.send.await_args.args[0].body


def test_redeploy_fixed_target_and_expired_preflight(peer):
    nas = load_truenas()
    assert nas.redeploy_jellyfin(lambda: False)["outcome"] == "not started"
    peer.sendall.assert_not_called()
    reply(peer, 123, 202)
    assert nas.redeploy_jellyfin(lambda: True)["job_id"] == 123
    request = b"".join(call.args[0] for call in peer.sendall.call_args_list)
    assert request.startswith(b"POST /api/v2.0/app/redeploy HTTP/")
    assert request.endswith(b'\r\n\r\n"jellyfin"')


def test_redeploy_never_sends_on_pin_mismatch(peer):
    peer.getpeercert.return_value = b"untrusted"
    assert load_truenas().redeploy_jellyfin(lambda: True)["code"] == "pin_mismatch"
    peer.sendall.assert_not_called()


def read_tool(name, **args):
    factory = next(make for spec, make in tool_factories().items() if spec.name == name)
    return asyncio.run(_probe(name, factory, args, Limits()))


APP = dict(name="media", state="RUNNING", version="1", human_version="1_1",
           custom_app=False, upgrade_available=True, latest_version="2")


def test_app_status_filters_workloads(peer):
    container = dict(service_name="server", state="running", mounts=["private"])
    reply(peer, [dict(APP, name="private"), dict(APP, active_workloads=dict(
        containers=1, container_details=[container], networks=["private"]))])
    result = read_tool("get_truenas_app_status", app="media")
    assert "private" not in str(result)
    assert result.data["active_workloads"]["container_details"] == [
        {"service_name": "server", "state": "running"}]


def test_preview_only_and_bounded_notes(peer):
    reply(peer, [APP])
    first = peer.makefile.return_value
    reply(peer, dict(latest_version="2", latest_human_version="2_2",
                     upgrade_version="2", upgrade_human_version="2_2",
                     changelog="fake-key " + "x"*3000, config="private"))
    peer.makefile.side_effect = [first, peer.makefile.return_value]
    result = read_tool("get_truenas_app_update_details", app="media")
    assert result.data["changelog_truncated"]
    assert len(result.data["changelog"]) == 2000
    assert "fake-key" not in str(result) and "private" not in str(result)
    sent = b"".join(call.args[0] for call in peer.sendall.call_args_list)
    assert sent.count(b"POST ") == 1
    assert b"POST /api/v2.0/app/upgrade_summary " in sent


def test_image_only_update_no_catalog_preview(peer):
    row = dict(APP, upgrade_available=False, image_updates_available=True,
               state="STOPPED", active_workloads={})
    reply(peer, [row])
    assert load_truenas().updates()["count"] == 1
    reply(peer, [row])
    assert load_truenas().update_details("media")["image_updates_available"]
    assert peer.sendall.call_count == 2


@pytest.mark.parametrize("method,identifier", [("app.redeploy", 7), ("app.stop", 8), ("pool.export", 7)])
def test_job_scope(peer, method, identifier):
    reply(peer, [dict(id=identifier, method=method, state="FAILED", error="private", arguments=["private"])])
    result = read_tool("get_truenas_job_status", job_id=7)
    assert b"GET /api/v2.0/core/get_jobs?id=7&limit=1 " in peer.sendall.call_args.args[0]
    if method == "app.redeploy":
        assert result.data == dict(job_id=7, method=method, state="FAILED")
    else:
        assert "App job unavailable" in str(result)
    assert "private" not in str(result)


@pytest.mark.parametrize("name,args", [
    ("get_truenas_app_status", {"app": "../config"}),
    ("get_truenas_app_update_details", {"app": "media", "options": {}}),
    ("get_truenas_job_status", {"job_id": True}),
])
def test_invalid_read_parameters(peer, name, args):
    assert read_tool(name, **args).error
    peer.sendall.assert_not_called()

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


def read_tool(name, /, **args):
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


def vm_row(name, state, vm_id=1):
    return {"id": vm_id, "name": name, "autostart": False, "status": {"state": state}, "devices": ["private"]}


@pytest.mark.parametrize("selection, names", [
    ("", ["build", "media", "other"]), ("*", ["build", "media", "other"]),
    ("build, media", ["build", "media"]), ("media", ["media"]),
])
def test_vm_inventory_scope(peer, monkeypatch, selection, names):
    monkeypatch.setenv("TRUENAS_VM_NAMES", selection)
    monkeypatch.setenv("TRUENAS_VM_EXPECT_RUNNING", "media")
    reply(peer, [vm_row("build", "RUNNING"), vm_row("media", "STOPPED", 2), vm_row("other", "SUSPENDED", 3)])
    data = read_tool("get_truenas_vms").data
    assert [vm["name"] for vm in data["vms"]] == names
    assert [vm["name"] for vm in data["vms"] if vm["expected_running"]] == ["media"]
    assert data["count"] == len(names) and data["missing"] == []
    assert "private" not in str(data)
    assert peer.sendall.call_args.args[0].startswith(b"GET /api/v2.0/vm ")
    assert read_tool("get_truenas_vms", name="other").error
    peer.sendall.assert_called_once()


@pytest.mark.parametrize("selection, expected, state, verdict", [
    ("*", "", "STOPPED", Status.OK),
    ("*", "build", "STOPPED", Status.FAILING),
    ("build", "build", "SUSPENDED", Status.FAILING),
    ("build", "build", "RUNNING", Status.OK),
    ("*", "missing", "RUNNING", Status.UNKNOWN),
    ("missing", "", "RUNNING", Status.UNKNOWN),
    ("*", "", "unexpected", Status.UNKNOWN),
])
def test_vm_monitoring(peer, monkeypatch, selection, expected, state, verdict):
    from clanker_on_call.config import vm_scope
    from clanker_on_call.monitoring.checks.health import TrueNasVmsProbe

    monkeypatch.setenv("TRUENAS_VM_NAMES", selection)
    monkeypatch.setenv("TRUENAS_VM_EXPECT_RUNNING", expected)
    reply(peer, [vm_row("build", state)])
    assert run_check(TrueNasVmsProbe(load_truenas(), *vm_scope())).status == verdict


@pytest.mark.parametrize("selection, expected", [("build,", ""), ("*,build", ""), ("build", "other"), ("*", "*")])
def test_invalid_vm_scope(peer, monkeypatch, selection, expected):
    from clanker_on_call.config import SettingError

    monkeypatch.setenv("TRUENAS_VM_NAMES", selection)
    monkeypatch.setenv("TRUENAS_VM_EXPECT_RUNNING", expected)
    with pytest.raises(SettingError):
        tool_factories()
    peer.sendall.assert_not_called()


@pytest.mark.parametrize("override, expected", [
    (None, ["build"]), ("", ["build"]), ("media", ["media"]), ("@none", []),
])
def test_vm_autostart_default_and_overrides(peer, monkeypatch, override, expected):
    from clanker_on_call.config import vm_scope
    from clanker_on_call.monitoring.checks.health import TrueNasVmsProbe

    for key in ("TRUENAS_VM_NAMES", "TRUENAS_VM_EXPECT_RUNNING"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key + "_FILE", raising=False)
    if override is not None:
        monkeypatch.setenv("TRUENAS_VM_EXPECT_RUNNING", override)
    rows = [dict(vm_row("build", "STOPPED"), autostart=True), vm_row("media", "RUNNING", 2)]
    reply(peer, rows)
    data = read_tool("get_truenas_vms").data
    assert [vm["name"] for vm in data["vms"] if vm["expected_running"]] == expected
    probe = TrueNasVmsProbe(load_truenas(), *vm_scope())
    reply(peer, rows)
    assert run_check(probe).status == (Status.FAILING if "build" in expected else Status.OK)
    rows[0]["autostart"] = False
    reply(peer, rows)
    assert run_check(probe).status == Status.OK


@pytest.mark.parametrize("value", [None, "false", 1])
def test_invalid_autostart_is_unknown(peer, value):
    from clanker_on_call.monitoring.checks.health import TrueNasVmsProbe

    reply(peer, [dict(vm_row("build", "STOPPED"), autostart=value)])
    assert run_check(TrueNasVmsProbe(load_truenas(), None, None)).status == Status.UNKNOWN


def test_start_vm_pinned_request(peer):
    client = load_truenas()
    assert client.start_vm(7, lambda: False)["outcome"] == "not started"
    peer.sendall.assert_not_called()
    reply(peer, None)
    assert client.start_vm(7, lambda: True)["outcome"] == "accepted"
    assert b"POST /api/v2.0/vm/id/7/start " in peer.sendall.call_args_list[0].args[0]
    assert peer.sendall.call_args.args[0] == b"{}"


def test_upgrade_pins_catalog_and_target(peer):
    nas = load_truenas()
    assert nas.upgrade_jellyfin("1.2.3", lambda: False)["outcome"] == "not started"
    peer.sendall.assert_not_called()
    reply(peer, 99, 202)
    assert nas.upgrade_jellyfin("1.2.3", lambda: True)["job_id"] == 99
    request = b"".join(call.args[0] for call in peer.sendall.call_args_list)
    assert request.startswith(b"POST /api/v2.0/app/upgrade HTTP/")
    assert json.loads(request.split(b"\r\n\r\n")[1]) == {"app_name": "jellyfin", "options": {"app_version": "1.2.3"}}


def pool_row(name, status="ONLINE", healthy=True, size=1000, allocated=500, scan=None):
    return {"id": 1, "name": name, "guid": "private-guid", "path": "/mnt/private", "status": status,
            "healthy": healthy, "size": size, "allocated": allocated, "free": None if size is None else size - allocated,
            "topology": {"data": [{"disk": "private-serial"}]},
            "scan": scan or {"function": "SCRUB", "state": "FINISHED", "errors": 0, "end_time": "private"}}


def pool_probe(monkeypatch, names="*", ceiling="90"):
    from clanker_on_call.config import pool_scope
    from clanker_on_call.monitoring.checks.health import TrueNasPoolsProbe

    monkeypatch.setenv("TRUENAS_POOL_NAMES", names)
    monkeypatch.setenv("TRUENAS_POOL_MAX_USED_PERCENT", ceiling)
    return TrueNasPoolsProbe(load_truenas(), *pool_scope())


@pytest.mark.parametrize("rows, names, status, condition, summary", [
    ([pool_row("tank"), pool_row("backup", allocated=612)], "*", Status.OK, "Healthy",
     "tank · 50% used · last scrub clean; backup · 61.2% used · last scrub clean · limit 90%"),
    ([pool_row("tank", "DEGRADED", healthy=False)], "*", Status.FAILING, "Degraded",
     "tank DEGRADED · 50% used · last scrub clean · limit 90%"),
    ([pool_row("tank", healthy=False)], "*", Status.FAILING, "Degraded",
     "tank unhealthy · 50% used · last scrub clean · limit 90%"),
    ([pool_row("tank", "FAULTED", healthy=False), pool_row("backup", "DEGRADED", healthy=False)], "*",
     Status.FAILING, "Unhealthy",
     "tank FAULTED · 50% used · last scrub clean; backup DEGRADED · 50% used · last scrub clean · limit 90%"),
    ([pool_row("tank", allocated=950)], "*", Status.FAILING, "Healthy",
     "tank over limit · 95% used · last scrub clean · limit 90%"),
    ([pool_row("tank", "OFFLINE", healthy=False, size=None, allocated=None)], "*", Status.FAILING, "Unhealthy",
     "tank OFFLINE · last scrub clean · limit 90%"),
    ([pool_row("tank"), pool_row("scratch", "FAULTED", healthy=False)], "tank", Status.OK, "Healthy",
     "tank · 50% used · last scrub clean · limit 90%"),
    ([pool_row("tank")], "tank,missing", Status.UNKNOWN, None, None),
    ([], "*", Status.UNKNOWN, None, None),
    ([pool_row("tank", "SUSPENDED")], "*", Status.UNKNOWN, None, None),
    ([pool_row("tank", healthy="yes")], "*", Status.UNKNOWN, None, None),
    ([pool_row("tank"), pool_row("tank")], "*", Status.UNKNOWN, None, None),
])
def test_pool_monitoring(peer, monkeypatch, rows, names, status, condition, summary):
    probe = pool_probe(monkeypatch, names)
    reply(peer, rows)
    result = run_check(probe)
    assert result.status is status
    assert result.condition == condition
    if summary:
        assert result.summary == summary
    assert peer.sendall.call_args.args[0].startswith(b"GET /api/v2.0/pool ")
    assert "private" not in repr(result)


def test_pool_usage_measurement_and_ceiling(peer, monkeypatch):
    reply(peer, [pool_row("tank", allocated=850), pool_row("backup", allocated=200)])
    result = run_check(pool_probe(monkeypatch, ceiling="80"))
    assert result.status is Status.FAILING and result.summary == "tank over limit · 85% used · last scrub clean · limit 80%"
    (used,) = result.measurements
    assert (used.key, used.value, used.unit, used.target, used.direction) == ("pool_used", 85, "%", 80, "max")
    assert used.meets_target() is False
    reply(peer, [pool_row("tank", size=None, allocated=None)])
    unsized = run_check(pool_probe(monkeypatch))
    assert unsized.status is Status.OK and unsized.measurements == ()
    assert unsized.summary == "tank · last scrub clean · limit 90%"


def test_pool_tool_returns_only_selected_fields(peer, monkeypatch):
    monkeypatch.setenv("TRUENAS_POOL_NAMES", "tank")
    reply(peer, [pool_row("tank", scan={"function": "RESILVER", "state": "SCANNING", "errors": 2}),
                 pool_row("scratch")])
    data = read_tool("get_truenas_pools").data
    assert data == {"pools": [{"name": "tank", "status": "ONLINE", "healthy": True, "used_percent": 50.0,
                               "scan": {"function": "RESILVER", "state": "SCANNING", "errors": 2}}],
                    "count": 1, "missing": []}


@pytest.mark.parametrize("names, ceiling", [("tank,", "90"), ("*,tank", "90"), ("tank", "0"),
                                            ("tank", "101"), ("tank", "nan"), ("tank", "full")])
def test_invalid_pool_scope(peer, monkeypatch, names, ceiling):
    from clanker_on_call.config import SettingError, pool_scope

    monkeypatch.setenv("TRUENAS_POOL_NAMES", names)
    monkeypatch.setenv("TRUENAS_POOL_MAX_USED_PERCENT", ceiling)
    with pytest.raises(SettingError):
        pool_scope()
    peer.sendall.assert_not_called()


@pytest.mark.parametrize("scan, phrase", [
    ({"function": "SCRUB", "state": "FINISHED", "errors": 0}, "last scrub clean"),
    ({"function": "SCRUB", "state": "FINISHED", "errors": 3}, "last scrub found 3 errors"),
    ({"function": "SCRUB", "state": "SCANNING", "errors": 0}, "scrub running"),
    ({"function": "RESILVER", "state": "SCANNING", "errors": 0}, "resilvering"),
    ({"function": "SCRUB", "state": "CANCELED", "errors": 0}, "last scrub canceled"),
    ({"function": "TRIM", "state": "FINISHED", "errors": 0}, None),
])
def test_pool_scan_wording(peer, monkeypatch, scan, phrase):
    reply(peer, [pool_row("tank", scan=scan)])
    summary = run_check(pool_probe(monkeypatch)).summary
    expected = "tank · 50% used" + (f" · {phrase}" if phrase else "") + " · limit 90%"
    assert summary == expected


def test_many_pools_are_summarized(peer, monkeypatch):
    reply(peer, [pool_row(name, allocated=100 * i) for i, name in enumerate("abcd", 1)])
    assert run_check(pool_probe(monkeypatch)).summary == "4 pools ONLINE · fullest 40% used · limit 90%"

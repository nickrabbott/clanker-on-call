import asyncio
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest

from clanker_on_call.services.errors import ServiceError

from clanker_on_call.approvals import Approvals, configured
from clanker_on_call.history import History
from clanker_on_call.web import dashboard


@pytest.fixture
def actions(tmp_path):
    nas, jf, guest, vm = Mock(), Mock(), AsyncMock(), Mock()
    nas.update_details.return_value = dict(name="jellyfin", state="RUNNING", custom_app=False,
        upgrade_available=True, version="1", upgrade_version="2.0", human_version="11", upgrade_human_version="12")
    jf.probe_health.return_value = {"healthy": True}
    jf.playback = AsyncMock(return_value={"occupied": 0})
    jf.recordings = AsyncMock(return_value={"recording": 0, "upcoming": 0})
    nas.upgrade_jellyfin.return_value = {"job_id": 42}
    vm.export_status.return_value = dict(timer_active=True, share_mounted=True, active_state="inactive", result="success")
    guest.preview.return_value = dict(scope="security", packages=[{"target": "2"}], boot="old", reboot_required=False)
    return Approvals(History(tmp_path), {"security", "jellyfin", "reboot"}, nas, jf, guest, vm)


def test_single_use(actions):
    key = asyncio.run(actions.preview("one", "jellyfin"))["id"]
    with pytest.raises(ValueError):
        asyncio.run(actions.decide("two", key, True))
    assert asyncio.run(actions.decide("one", key, True)) == "verifying"
    with pytest.raises(ValueError):
        asyncio.run(actions.decide("one", key, True))
    actions.nas.upgrade_jellyfin.assert_called_once()
    actions.nas.job_status.return_value = dict(method="app.upgrade", state="SUCCESS")
    actions.nas.app_status.return_value = dict(state="RUNNING", version="1")
    asyncio.run(actions.tick())
    assert actions.activity()[0]["state"] == "verifying"
    actions.nas.app_status.return_value["version"] = "2.0"
    asyncio.run(actions.tick())
    assert actions.activity()[0]["state"] == "verified"


def test_changed_plan_and_playback(actions):
    key = asyncio.run(actions.preview("one", "security"))["id"]
    actions.guest.preview.return_value["packages"][0]["target"] = "3"
    assert asyncio.run(actions.decide("one", key, True)) == "blocked"
    actions.guest.submit.assert_not_called()
    key = asyncio.run(actions.preview("one", "jellyfin"))["id"]
    actions.jellyfin.playback.return_value["occupied"] = 1
    assert asyncio.run(actions.decide("one", key, True)) == "blocked"
    actions.nas.upgrade_jellyfin.assert_not_called()


def test_reboot_separate(actions):
    key = asyncio.run(actions.preview("one", "security"))["id"]
    assert asyncio.run(actions.decide("one", key, True)) == "verifying"
    actions.guest.status.return_value = "complete"
    actions.guest.preview.return_value = dict(scope="reboot", packages=[], boot="old", reboot_required=True)
    asyncio.run(actions.tick())
    assert actions.activity()[0]["state"] == "verified · reboot required"
    actions.guest.submit.assert_awaited_once()
    key = asyncio.run(actions.preview("one", "reboot"))["id"]
    assert asyncio.run(actions.decide("one", key, True)) == "verifying"
    asyncio.run(actions.tick())
    assert actions.activity()[0]["state"] == "verifying"
    actions.guest.preview.return_value.update(boot="new", reboot_required=False)
    asyncio.run(actions.tick())
    assert actions.activity()[0]["state"] == "verified"


def test_policy_and_expiry(actions, monkeypatch):
    monkeypatch.setenv("CLANKER_MAINTENANCE_ACTIONS", "")
    assert configured(actions.history) is None
    for scope in ("all", "radarr"):
        with pytest.raises(ValueError):
            asyncio.run(actions.preview("one", scope))
    key = asyncio.run(actions.preview("one", "security"))["id"]
    with actions.history.connect() as db:
        db.execute("UPDATE maintenance_actions SET created=0")
    with pytest.raises(ValueError):
        asyncio.run(actions.decide("one", key, True))
    actions.guest.submit.assert_not_called()


def test_endpoint(actions):
    async def exercise():
        app = dashboard(Mock(approvals=actions), local=True)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as client:
            path = "/api/maintenance/decision"
            body = {"op": "preview", "scope": "security"}
            assert (await client.post(path, json=body)).status_code == 403
            client.headers["origin"] = "http://localhost"
            key = (await client.post(path, json=body)).json()["id"]
            assert (await client.post(path, json={"op":"approve","id":key,"scope":"all"})).status_code == 409
            assert (await client.post(path, json={"op":"reject","id":key})).json()["state"] == "rejected"
            actions.guest.submit.assert_not_called()
    asyncio.run(exercise())


def test_preview_bound_to_host(actions):
    key = asyncio.run(actions.preview("one", "jellyfin"))["id"]
    other = Approvals(actions.history, actions.scopes, endpoints={"jellyfin": "another-host"})
    with pytest.raises(ValueError):
        asyncio.run(other.decide("one", key, True))
    actions.nas.upgrade_jellyfin.assert_not_called()


def test_guest_preview_only_never_issues_decision(actions):
    actions.guest.preview.return_value["preview_only"] = True
    result = asyncio.run(actions.preview("one", "security"))
    assert "id" not in result
    assert result["plan"]["preview_only"]
    actions.guest.submit.assert_not_called()



@pytest.mark.parametrize("dvr", [{"recording": 1, "upcoming": 0}, {"recording": 0, "upcoming": 1},
                                 ServiceError("private")])
def test_recordings_block_jellyfin_upgrade(actions, dvr):
    key = asyncio.run(actions.preview("one", "jellyfin"))["id"]
    # A recording starts, is about to start, or DVR state becomes unreadable before approval.
    if isinstance(dvr, Exception):
        actions.jellyfin.recordings.side_effect = dvr
    else:
        actions.jellyfin.recordings.return_value = dvr
    assert asyncio.run(actions.decide("one", key, True)) == "blocked"
    actions.nas.upgrade_jellyfin.assert_not_called()

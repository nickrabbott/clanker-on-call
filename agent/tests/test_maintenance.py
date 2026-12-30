import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest

from clanker_on_call.history import History
from clanker_on_call.maintenance import Maintenance
from clanker_on_call.web import dashboard


@pytest.fixture
def service(tmp_path):
    nas = Mock(host="nas.invalid", port=443)
    nas.updates.return_value = {"apps": [
        dict(name="reader", version="1", latest_version="1", image_updates_available=True),
        dict(name="metrics", version="1", latest_version="2", upgrade_available=True, private="secret"),
    ]}
    nas.upgrade_preview.return_value = {"upgrade_version": "2", "changelog": "Fixes"}
    return Maintenance(History(tmp_path), nas)


def test_inventory_and_failure(service):
    assert service.snapshot()["scanned"] is None
    assert asyncio.run(service.scan())
    service.nas.upgrade_preview.assert_called_once_with("metrics")
    apps = service.snapshot()["apps"]
    assert "secret" not in str(apps)
    assert apps[0]["changelog"] == "Fixes"
    service.nas.updates.return_value = {"error": "private"}
    assert not asyncio.run(service.scan())
    assert service.snapshot()["failed"] and service.snapshot()["apps"] == apps
    assert not service.history.incidents()


def test_preview_failure_preserves_inventory(service):
    service.nas.upgrade_preview.side_effect = TimeoutError()
    assert asyncio.run(service.scan())
    assert len(service.snapshot()["apps"]) == 2
    assert "changelog" not in service.snapshot()["apps"][0]


def test_digest_once_per_change_and_channel(service):
    provider = AsyncMock()
    def cycle(beta=False):
        restarted = Maintenance(service.history, service.nas)
        asyncio.run(restarted.scan())
        asyncio.run(restarted.notify(provider, "https://example.org", beta))
    cycle()
    cycle()
    provider.send.assert_awaited_once()
    notice = provider.send.await_args.args[0]
    assert notice.url == "https://example.org/maintenance"
    assert "reader" in notice.body and "metrics" in notice.body
    cycle(True)
    assert provider.send.await_count == 2
    service.nas.updates.return_value["apps"][1]["latest_version"] = "3"
    cycle()
    assert provider.send.await_count == 3
    assert "reader" not in provider.send.await_args.args[0].body
    assert "changelog" not in service.snapshot()["apps"][0]
    service.nas.updates.return_value = {"apps": []}
    cycle()
    assert provider.send.await_count == 3 and service.snapshot()["apps"] == []


def test_dashboard_never_queries_nas(service):
    async def read():
        app = dashboard(SimpleNamespace(maintenance=service), local=True)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as client:
            result = await client.get("/api/maintenance")
            assert result.json() == service.snapshot()
            assert (await client.post("/api/maintenance")).status_code == 405
    asyncio.run(read())
    service.nas.updates.assert_not_called()


def test_review_failure_keeps_inventory(service):
    service.reviews = AsyncMock()
    service.reviews.enrich.side_effect = TimeoutError()
    assert asyncio.run(service.scan())
    assert len(service.snapshot()["apps"]) == 2
    assert not service.snapshot()["failed"]


def test_review_digest_contains_urgency_and_summary(service):
    async def enrich(apps):
        apps[0]["release"] = {"prerelease": True, "truncated": True}
        apps[0]["assessment"] = {"urgency": "medium", "deployment_risk": "high", "summary": "Parser updated"}

    service.reviews = SimpleNamespace(enrich=enrich)
    asyncio.run(service.scan())
    provider = AsyncMock()
    asyncio.run(service.notify(provider, "", True))
    assert "Pre-release · Partial notes · Urgency medium · Risk high — Parser updated" in provider.send.await_args.args[0].body

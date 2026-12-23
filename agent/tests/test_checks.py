from datetime import datetime, timedelta, timezone

import pytest

from clanker_on_call.monitoring.checks.export import ExportCheck
from clanker_on_call.monitoring.checks.guide import GuideCheck
from clanker_on_call.monitoring.checks.health import JellyfinProbe
from clanker_on_call.monitoring.checks.runner import Status, run_check


class FakeService:
    def __init__(self, healthy=True, days=None):
        self.healthy = healthy
        self.days = days or {}

    def probe_health(self):
        if self.healthy is None:
            return {"healthy": None, "error": "Request timed out"}
        return {"healthy": self.healthy, "body": "Healthy" if self.healthy else "Degraded",
                "duration_ms": 12}

    def guide_ends(self, channels):
        now = datetime.now(timezone.utc)
        return {
            channel: None if self.days[channel] is None else now + timedelta(days=self.days[channel])
            for channel in channels
        }


@pytest.mark.parametrize("healthy, status", [(True, Status.OK), (False, Status.FAILING), (None, Status.UNKNOWN)])
def test_jellyfin_probe(healthy, status):
    assert run_check(JellyfinProbe(FakeService(healthy))).status is status


@pytest.mark.parametrize(
    "days, status",
    [
        ({"24.1": 2, "36.1": 3}, Status.OK),
        ({"24.1": 2, "36.1": 0.5}, Status.FAILING),
        ({"24.1": 2, "36.1": -1}, Status.FAILING),
        ({"24.1": 2, "36.1": None}, Status.FAILING),
    ],
)
def test_guide_check(days, status):
    check = GuideCheck("x", FakeService(days=days), list(days), min_days=1)
    assert run_check(check).status is status


def test_errors_become_unknown():
    result = run_check(GuideCheck("x", FakeService(), ["24.1"], min_days=1))
    assert result.status is Status.UNKNOWN
    assert "24.1" in result.summary


@pytest.mark.parametrize(
    "change, status",
    [
        ({}, Status.OK),
        ({"active_state": "activating"}, Status.OK),
        ({"active_state": "failed", "result": "exit-code", "exit_code": 1}, Status.FAILING),
        ({"timer_active": False}, Status.FAILING),
        ({"share_mounted": False}, Status.FAILING),
    ],
)
def test_export_check(change, status):
    class FakeVM:
        def export_status(self):
            healthy = {
                "active_state": "inactive",
                "result": "success",
                "exit_code": 0,
                "last_finished": "today",
                "timer_active": True,
                "share_mounted": True,
            }
            return healthy | change

    assert run_check(ExportCheck("x", FakeVM())).status is status

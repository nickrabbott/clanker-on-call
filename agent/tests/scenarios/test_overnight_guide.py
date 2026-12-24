"""Replay rounded overnight readings. The post-refresh samples are simulated."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

from clanker_on_call.incidents.lifecycle import transition
from clanker_on_call.incidents.models import IncidentState
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.monitoring.checks.guide import GuideCheck
from clanker_on_call.monitoring.checks.runner import Status, run_check


def test_source_can_be_current_while_jellyfin_is_below_target():
    morning = datetime(2026, 12, 23, 12, 33, tzinfo=UTC)
    channels = ["24.1", "36.1", "42.1"]
    xmltv, jellyfin = Mock(), Mock()
    ends = {number: morning + timedelta(hours=hours)
            for number, hours in zip(channels, (41.5, 42, 42.5))}
    xmltv.guide_ends.return_value = ends
    jellyfin.guide_ends.return_value = {
        number: end - timedelta(days=1) for number, end in ends.items()
    }
    source = GuideCheck("xmltv-file", xmltv, channels, min_days=1)
    imported = GuideCheck("jellyfin-guide", jellyfin, channels, min_days=1)
    policy = resolve_policy()
    identifier = uuid4()
    incident = None

    with patch("clanker_on_call.monitoring.checks.guide.datetime") as clock:
        for minute in range(3):
            now = morning + timedelta(minutes=minute)
            clock.now.return_value = now
            assert run_check(source).status is Status.OK
            reading = run_check(imported)
            assert reading.status is Status.FAILING
            incident = transition(incident, reading, policy, now, new_id=identifier)
        assert incident.state is IncidentState.OPEN

        # A successful import is a hypothesis until fresh readings confirm it.
        jellyfin.guide_ends.return_value = ends
        for minute, expected in enumerate((IncidentState.RECOVERING, IncidentState.RESOLVED)):
            now = morning + timedelta(hours=3, minutes=minute)
            clock.now.return_value = now
            incident = transition(incident, run_check(imported), policy, now)
            assert incident.id == identifier
            assert incident.state is expected

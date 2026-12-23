from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from clanker_on_call.incidents.lifecycle import transition
from clanker_on_call.incidents.models import IncidentState as State, OpeningReason
from clanker_on_call.incidents.policy import Criticality, resolve_policy
from clanker_on_call.monitoring.checks.runner import Result, Status

START = datetime(2026, 12, 22, tzinfo=UTC)
ID = UUID(int=1)
POLICY = resolve_policy(Criticality.HIGH)
OK, FAIL, UNKNOWN = Status.OK, Status.FAILING, Status.UNKNOWN


def replay(*statuses, policy=POLICY):
    history = []
    current = None
    for i, status in enumerate(statuses):
        current = transition(current, Result("service", status, ""), policy,
                             START + timedelta(minutes=5*i), new_id=ID)
        history.append(current)
    return history


def test_transient_does_not_open():
    assert replay(OK) == [None]
    pending, cleared = replay(FAIL, OK)
    assert pending.state == State.PENDING and pending.opened_at is None
    assert cleared is None


@pytest.mark.parametrize("statuses,reason", [
    ([FAIL, FAIL], OpeningReason.FAILURE),
    ([UNKNOWN, UNKNOWN, UNKNOWN], OpeningReason.UNKNOWN),
    ([FAIL, UNKNOWN, FAIL, UNKNOWN], OpeningReason.NO_HEALTHY_SAMPLE),
])
def test_opening_reason(statuses, reason):
    *pending, opened = replay(*statuses)
    assert all(i.state == State.PENDING for i in pending)
    assert opened.state == State.OPEN and opened.opening_reason == reason
    assert opened.opened_at == opened.last_observed_at
    assert opened.first_detected_at == START


def test_unknown_breaks_recovery_and_flapping_preserves_identity():
    _, opened, recovering, lost, again, resolved = replay(FAIL, FAIL, OK, UNKNOWN, OK, OK)
    assert [i.state for i in (recovering, lost, again, resolved)] == [
        State.RECOVERING, State.OPEN, State.RECOVERING, State.RESOLVED,
    ]
    assert resolved.id == opened.id
    assert resolved.opened_at == opened.opened_at
    assert resolved.resolved_at == START + timedelta(minutes=25)
    assert lost.last_status == UNKNOWN and lost.opening_reason == OpeningReason.FAILURE
    assert resolved.unsuccessful == 0


def test_single_sample_thresholds():
    policy = resolve_policy(failure_threshold=1, recovery_threshold=1)
    opened, closed = replay(FAIL, OK, policy=policy)
    assert opened.state == State.OPEN and closed.state == State.RESOLVED


def test_replays_do_not_advance_and_check_keys_cannot_mix():
    pending, = replay(FAIL)
    for at in (START, START - timedelta(minutes=1)):
        assert transition(pending, Result("service", FAIL, ""), POLICY, at) == pending
    with pytest.raises(ValueError):
        transition(pending, Result("other", FAIL, ""), POLICY, START)


def test_recurring_failure_needs_new_identity():
    resolved = replay(FAIL, FAIL, OK, OK)[-1]
    next_at = START + timedelta(hours=1)
    result = Result("service", FAIL, "")
    with pytest.raises(ValueError):
        transition(resolved, result, POLICY, next_at)
    assert transition(None, result, POLICY, next_at, new_id=UUID(int=2)).id != resolved.id

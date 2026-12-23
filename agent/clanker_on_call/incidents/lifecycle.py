"""Pure transitions for one check. Callers own identity, time and side effects."""

from dataclasses import replace
from datetime import datetime
from uuid import UUID

from clanker_on_call.incidents.models import CheckIncident, IncidentState, OpeningReason
from clanker_on_call.incidents.policy import IncidentPolicy
from clanker_on_call.monitoring.checks.runner import Result, Status


def transition(
    current: CheckIncident | None,
    result: Result,
    policy: IncidentPolicy,
    observed_at: datetime,
    *,
    new_id: UUID | None = None,
) -> CheckIncident | None:
    """Apply a fresh sample. Return None when healthy or a pending problem clears.

    Supply new_id for a first unsuccessful sample. Persist a resolved record
    as history and pass None on the next poll. Replays cannot advance counters.
    """
    if observed_at.utcoffset() is None:
        raise ValueError("Expected a timezone-aware observation")
    status = result.status
    if current is None:
        if status == Status.OK:
            return None
        if new_id is None:
            raise ValueError("A new check incident requires an ID")
        updated = CheckIncident(
            id=new_id, check=result.check, state=IncidentState.PENDING,
            first_detected_at=observed_at, last_observed_at=observed_at,
            last_status=status, streak=1, unsuccessful=1,
        )
    else:
        if current.check != result.check or current.state == IncidentState.RESOLVED:
            raise ValueError("Expected an active incident for this check")
        if observed_at <= current.last_observed_at:
            return current
        updated = replace(
            current, last_observed_at=observed_at, last_status=status,
            streak=current.streak + 1 if current.last_status == status else 1,
            unsuccessful=0 if status == Status.OK else current.unsuccessful + 1,
        )

    if status == Status.OK:
        if updated.state == IncidentState.PENDING:
            return None
        if updated.streak >= policy.recovery_threshold:
            return replace(updated, state=IncidentState.RESOLVED, resolved_at=observed_at)
        return replace(updated, state=IncidentState.RECOVERING)

    if updated.state != IncidentState.PENDING:
        return replace(updated, state=IncidentState.OPEN)

    if status == Status.FAILING and updated.streak >= policy.failure_threshold:
        reason = OpeningReason.FAILURE
    elif status == Status.UNKNOWN and updated.streak >= policy.unknown_threshold:
        reason = OpeningReason.UNKNOWN
    elif updated.unsuccessful >= policy.unsuccessful_threshold:
        reason = OpeningReason.NO_HEALTHY_SAMPLE
    else:
        return updated
    return replace(updated, state=IncidentState.OPEN, opened_at=observed_at, opening_reason=reason)

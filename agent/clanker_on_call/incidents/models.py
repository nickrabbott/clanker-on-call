"""Application-owned lifecycle. A model report cannot change this state."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from clanker_on_call.monitoring.checks.runner import Result, Status


class IncidentState(StrEnum):
    PENDING = "pending"
    OPEN = "open"
    RECOVERING = "recovering"
    RESOLVED = "resolved"


class OpeningReason(StrEnum):
    FAILURE = "failure"
    UNKNOWN = "unknown"
    NO_HEALTHY_SAMPLE = "no_healthy_sample"


@dataclass(frozen=True)
class CheckIncident:
    """Lifecycle of one check across polls, independent of investigation runs."""

    id: UUID
    check: str
    state: IncidentState
    first_detected_at: datetime
    last_observed_at: datetime
    last_status: Status
    streak: int
    unsuccessful: int
    opened_at: datetime | None = None
    opening_reason: OpeningReason | None = None
    resolved_at: datetime | None = None


@dataclass(frozen=True)
class Incident:
    """Existing input to one investigation, including manual requests."""

    source: str
    resource: str
    summary: str
    evidence: tuple[Result, ...] = ()
    id: UUID = field(default_factory=uuid4)
    opened_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    state: IncidentState = IncidentState.OPEN

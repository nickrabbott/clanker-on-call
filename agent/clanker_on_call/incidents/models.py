"""Application-owned lifecycle. A model report cannot change this state."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from clanker_on_call.monitoring.checks.runner import Result


class IncidentState(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    ESCALATED = "escalated"
    RESOLVED = "resolved"


@dataclass(frozen=True)
class Incident:
    source: str
    resource: str
    summary: str
    evidence: tuple[Result, ...] = ()
    id: UUID = field(default_factory=uuid4)
    opened_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    state: IncidentState = IncidentState.OPEN

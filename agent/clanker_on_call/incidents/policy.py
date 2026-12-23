"""Service criticality supplies defaults. Check overrides take precedence."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, PositiveInt, model_validator


class Criticality(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class IncidentPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    priority: Criticality = Criticality.MEDIUM

    failure_threshold: PositiveInt
    unknown_threshold: PositiveInt
    unsuccessful_threshold: PositiveInt
    recovery_threshold: PositiveInt = 2

    @model_validator(mode="after")
    def check_fallback(self):
        if self.unsuccessful_threshold < max(self.failure_threshold, self.unknown_threshold):
            raise ValueError("The fallback must allow both specific thresholds to be reached")
        return self


_DEFAULTS = {
    Criticality.LOW: IncidentPolicy(failure_threshold=4, unknown_threshold=6, unsuccessful_threshold=8),
    Criticality.MEDIUM: IncidentPolicy(failure_threshold=3, unknown_threshold=4, unsuccessful_threshold=6),
    Criticality.HIGH: IncidentPolicy(failure_threshold=2, unknown_threshold=3, unsuccessful_threshold=4),
}


def resolve_policy(criticality: Criticality = Criticality.MEDIUM, **overrides: int) -> IncidentPolicy:
    """Validate the effective thresholds without mutating shared service defaults."""
    defaults = _DEFAULTS[Criticality(criticality)]
    return IncidentPolicy.model_validate(defaults.model_dump() | overrides | {"priority": Criticality(criticality)})

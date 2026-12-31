"""Run checks. A check is any object with a name and a check() method.

check() returns a Reading, or the older (healthy, summary) tuple, or raises
if it can't tell.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from clanker_on_call.monitoring.measurements import CONDITIONS, Measurement


class Status(Enum):
    OK = "ok"
    FAILING = "failing"
    UNKNOWN = "unknown"  # the check itself could not complete


@dataclass(frozen=True)
class Reading:
    """What a check observed. The summary is for people; measurements are for comparison."""

    healthy: bool
    summary: str
    measurements: tuple[Measurement, ...] = ()
    # The service's own classification, such as Jellyfin reporting "Degraded".
    condition: str | None = None

    def __post_init__(self):
        if self.condition is not None and self.condition not in CONDITIONS:
            raise ValueError("Unrecognized condition")


@dataclass(frozen=True)
class Result:
    check: str
    status: Status
    summary: str
    measurements: tuple[Measurement, ...] = ()
    condition: str | None = None


class Check(Protocol):
    name: str

    def check(self) -> Reading | tuple[bool, str]:
        """Return health and evidence. Raise if health cannot be established."""
        ...


def run_check(check: Check) -> Result:
    """Run one check and return a Result. Never raises."""
    try:
        outcome = check.check()
    # Deliberately broad: one broken check must not stop the others.
    # This includes an invalid Measurement, which leaves health UNKNOWN.
    except Exception as error:
        return Result(check.name, Status.UNKNOWN, repr(error))
    if isinstance(outcome, Reading):
        healthy = outcome.healthy
        summary = outcome.summary
        measurements = outcome.measurements
        condition = outcome.condition
    else:
        healthy, summary = outcome
        measurements = ()
        condition = None
    status = Status.OK if healthy else Status.FAILING
    return Result(check.name, status, summary, measurements, condition)

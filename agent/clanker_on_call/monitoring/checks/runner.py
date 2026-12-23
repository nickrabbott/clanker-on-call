"""Run checks. A check is any object with a name and a check() method.

check() returns (healthy, summary), or raises if it can't tell.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class Status(Enum):
    OK = "ok"
    FAILING = "failing"
    UNKNOWN = "unknown"  # the check itself could not complete


@dataclass(frozen=True)
class Result:
    check: str
    status: Status
    summary: str


class Check(Protocol):
    name: str

    def check(self) -> tuple[bool, str]:
        """Return health and evidence. Raise if health cannot be established."""
        ...


def run_check(check: Check) -> Result:
    """Run one check and return a Result. Never raises."""
    try:
        healthy, summary = check.check()
    # Deliberately broad: one broken check must not stop the others.
    except Exception as error:
        return Result(check.name, Status.UNKNOWN, repr(error))
    return Result(check.name, Status.OK if healthy else Status.FAILING, summary)

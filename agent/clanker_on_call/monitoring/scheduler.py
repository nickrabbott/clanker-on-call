"""Independent check clocks, coordinated on one event loop."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from clanker_on_call.incidents.verification import INTERVAL_SECONDS
from clanker_on_call.incidents.models import IncidentState
from clanker_on_call.monitoring.checks.runner import Check, Result, run_check


@dataclass(frozen=True)
class Schedule:
    normal: float
    confirmation: float

    def delay(self, state: IncidentState | None) -> float:
        if state in (IncidentState.PENDING, IncidentState.RECOVERING):
            return min(self.normal, self.confirmation)
        return self.normal


class Scheduler:
    """One task per check, with no overlapping runs or missed-tick backlog."""

    def __init__(self, checks: list[Check], schedules: dict[str, Schedule]):
        if len({check.name for check in checks}) != len(checks):
            raise ValueError("Each check needs a unique name")
        self.checks = checks
        self.schedules = schedules
        self.verifying: set[str] = set()

    def delay(self, name, state):
        normal = self.schedules[name].delay(state)
        return min(normal, INTERVAL_SECONDS) if name in self.verifying else normal

    async def run(self, record: Callable[[Result], IncidentState | None]):
        async def worker(check):
            while True:
                result = await asyncio.to_thread(run_check, check)
                # Serialize state transitions on the event loop. Sleep uses monotonic time.
                state = record(result)
                await asyncio.sleep(self.delay(check.name, state))

        async with asyncio.TaskGroup() as group:
            for check in self.checks:
                group.create_task(worker(check), name=f"check:{check.name}")

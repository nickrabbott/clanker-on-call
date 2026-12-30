"""One fixed, independently rechecked guest per automatic investigation."""

import asyncio
import threading
import time
from dataclasses import dataclass

from clanker_on_call.history import History
from clanker_on_call.monitoring.checks.health import stopped_vm_summary
from clanker_on_call.services.truenas import TrueNasClient
from clanker_on_call.tools.registry import Arguments, ToolSpec


@dataclass(frozen=True)
class StartVm:
    nas: TrueNasClient
    history: History
    incident_id: str
    run_id: str
    baseline: str
    grants: frozenset[str]
    names: frozenset[str] | None
    expected: frozenset[str] | None

    spec = ToolSpec(
        "start_truenas_vm",
        "Start the sole authorized, expected, stopped VM from this incident. "
        "Abstain during planned maintenance. Never restarts or resumes. "
        "The scheduler checks power state only. Verify guest services separately.",
    )

    async def execute(self, arguments: Arguments) -> dict:
        blocked = {"outcome": "not started", "error": "VM startup requires human review"}
        if not self.grants or self.history.verification_for("truenas-vms"):
            return blocked
        if (await asyncio.to_thread(self.nas.probe_health)).get("healthy") is not True:
            return blocked
        inventory = await asyncio.to_thread(self.nas.vms, self.names, self.expected)
        if "error" in inventory or inventory.get("missing") != []:
            return blocked
        guests = inventory["vms"]
        down = [g for g in guests if g["expected_running"] and g["state"] != "RUNNING"]
        if len(down) != 1:
            return blocked
        guest = down[0]
        if (guest["state"] != "STOPPED" or guest["name"] not in self.grants
                or guest["id"] <= 0 or sum(g["id"] == guest["id"] for g in guests) != 1
                or len(self.baseline) > 512 or self.baseline != stopped_vm_summary(guest)):
            return blocked

        expires = time.monotonic() + 5
        reason = self.history.claim_action(self.incident_id, self.run_id, self.spec.name)
        if reason:
            return {"outcome": "not started", "error": reason}
        cancelled = threading.Event()
        outcome = "unconfirmed"
        try:
            result = await asyncio.to_thread(
                self.nas.start_vm, guest["id"],
                lambda: not cancelled.is_set() and time.monotonic() < expires,
            )
            outcome = result.get("outcome", "unconfirmed")
            if 400 <= result.get("status_code", 0) < 500 or outcome == "not started":
                outcome = "rejected"
            return {**result, "outcome": outcome}
        finally:
            cancelled.set()
            self.history.record_action(self.incident_id, self.run_id, outcome)

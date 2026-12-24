"""One run-scoped capability. No target, task ID or retry count from the model."""

import logging
from dataclasses import dataclass

from clanker_on_call.history import History
from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.jellyfin import JellyfinClient
from clanker_on_call.tools.registry import Arguments, ToolSpec


@dataclass(frozen=True)
class RefreshGuide:
    client: JellyfinClient
    history: History
    incident_id: str
    run_id: str

    spec = ToolSpec(
        "refresh_jellyfin_guide",
        "Authorized remediation. Start Jellyfin's asynchronous TV guide import once. A refresh can take minutes. "
        "Acceptance does not establish completion. Inspect task status and guide coverage afterward.",
    )

    async def execute(self, arguments: Arguments) -> dict:
        try:
            task = await self.client.idle_guide_task()
        except ServiceError as error:
            return {"error": str(error), "outcome": "not started", **error.details}
        blocked = self.history.claim_refresh(self.incident_id, self.run_id)
        if blocked:
            return {"outcome": "not started", "error": blocked}

        outcome = "unconfirmed"
        logging.info("Guide refresh reserved for incident %s, run %s", self.incident_id, self.run_id)
        try:
            status = await self.client.start_guide_task(task)
            if status == 204:
                outcome = "accepted"
                return {"outcome": outcome, "status_code": status, "verification": "pending"}
            if 400 <= status < 500:
                outcome = "rejected"
            return {"outcome": outcome, "error": "Refresh not confirmed", "status_code": status}
        except ServiceError:
            return {"outcome": outcome, "error": "Refresh delivery unknown. Do not retry."}
        finally:
            self.history.record_refresh(self.incident_id, self.run_id, outcome)
            logging.info("Guide refresh %s for incident %s", outcome, self.incident_id)

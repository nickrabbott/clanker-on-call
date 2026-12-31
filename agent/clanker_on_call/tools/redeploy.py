"""Run-scoped redeployment for the single configured Jellyfin app."""

import asyncio
import threading
import time
from dataclasses import dataclass

from clanker_on_call.history import History
from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.jellyfin import JellyfinClient
from clanker_on_call.services.truenas import TrueNasClient
from clanker_on_call.tools.registry import Arguments, ToolSpec


@dataclass(frozen=True)
class RedeployJellyfin:
    client: JellyfinClient
    nas: TrueNasClient
    history: History
    incident_id: str
    run_id: str

    spec = ToolSpec(
        "redeploy_jellyfin",
        "Authorized remediation for Jellyfin availability. Recreates the TrueNAS Jellyfin app containers "
        "and temporarily interrupts service. Requires a running app, confirmed failure and no playback. "
        "Escalate any approval requirement. Acceptance is not recovery.",
    )

    def blocked(self, reason: str) -> dict:
        self.history.require_approval(self.incident_id, self.run_id, reason)
        return {"outcome": "approval required", "error": reason}

    async def execute(self, arguments: Arguments) -> dict:
        verification = self.history.verification_for("jellyfin")
        if verification:
            return {"outcome": "not started", "error": "Action already attempted"}
        if not self.client.api_key or self.client.host != self.nas.host:
            return self.blocked("Cannot confirm the configured Jellyfin host matches TrueNAS")
        try:
            # Room for the app, health, playback and two DVR reads.
            async with asyncio.timeout(16):
                apps = await asyncio.to_thread(self.nas.apps)
                matches = [app for app in apps.get("apps", []) if app["name"] == "jellyfin"]
                if len(matches) != 1 or matches[0]["state"] != "RUNNING" or matches[0]["custom_app"]:
                    return self.blocked("Cannot confirm a running Jellyfin catalog app")
                health = await asyncio.to_thread(self.client.probe_health)
                if health.get("healthy") is True:
                    return {"outcome": "not started", "error": "Jellyfin is healthy again"}
                if health.get("healthy") is not False:
                    return self.blocked("Jellyfin health unavailable")
                # Never rely on the model's earlier observations.
                playback = await self.client.playback()
                if type(playback.get("occupied")) is not int or playback["occupied"] != 0:
                    return self.blocked("Playback active, paused or uncertain")
                # A redeploy interrupts recordings. An unreadable DVR state raises and blocks.
                dvr = await self.client.recordings()
                if dvr["recording"] != 0 or dvr["upcoming"] != 0:
                    return self.blocked("Recording in progress or starting soon")
        except (ServiceError, TimeoutError):
            return self.blocked("Preflight inconclusive")
        expires = time.monotonic() + 5
        blocked = self.history.claim_action(self.incident_id, self.run_id, self.spec.name)
        if blocked and "approval" in blocked:
            return self.blocked(blocked)
        if blocked:
            return {"outcome": "not started", "error": blocked}
        cancelled = threading.Event()
        outcome = "unconfirmed"
        try:
            result = await asyncio.to_thread(
                self.nas.redeploy_jellyfin, lambda: not cancelled.is_set() and time.monotonic() < expires
            )
            outcome = result.get("outcome", "unconfirmed")
            if 400 <= result.get("status_code", 0) < 500 or outcome == "not started":
                outcome = "rejected"
            return {**result, "outcome": outcome}
        finally:
            cancelled.set()
            self.history.record_action(self.incident_id, self.run_id, outcome)

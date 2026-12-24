"""Replay a remediation with synthetic observations and no infrastructure clients."""

from dataclasses import replace
from tempfile import TemporaryDirectory
from time import time

from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.incidents.store import observe
from clanker_on_call.notifications import Notification, NotificationProvider
from clanker_on_call.notifications.operations import deliver_remediations


class _Capture:
    def __init__(self):
        self.messages = []

    async def send(self, message: Notification):
        self.messages.append(message)


async def rehearse_redeploy(provider: NotificationProvider):
    capture = _Capture()
    with TemporaryDirectory() as folder:
        history = History(folder)
        policy = resolve_policy("high")
        now = time()
        with history.connect() as db:
            for at in (now - 60, now - 30):
                observe(db, {"name": "jellyfin", "status": "failing"}, policy, at, notify=False)
        run = Incident("monitor", "jellyfin", "Simulated availability failure")
        identifier = history.reserve_open(run, 1, 120)
        if not identifier or history.claim_action(identifier, str(run.id), "redeploy_jellyfin"):
            raise RuntimeError("Could not reserve simulated action")
        history.record_action(identifier, str(run.id), "accepted")
        started = history.verification_for("jellyfin").started
        with history.connect() as db:
            for seconds, status in [(10, "unknown"), (30, "ok"), (60, "ok")]:
                observe(db, {"name": "jellyfin", "status": status}, policy, started + seconds, notify=True)
        await deliver_remediations(history, capture, {"jellyfin"}, "")
    message, = capture.messages
    await provider.send(replace(message, title=f"[SIMULATION] {message.title}",
                                body=f"No live action taken. Times and incident are simulated.\n{message.body}"))

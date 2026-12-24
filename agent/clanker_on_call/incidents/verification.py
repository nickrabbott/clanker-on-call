"""Persist verification independently of the model session and incident lifecycle."""

from dataclasses import dataclass
from datetime import UTC, datetime

from .models import IncidentState

WINDOW_SECONDS = 600
INTERVAL_SECONDS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS verification (
    incident TEXT PRIMARY KEY REFERENCES check_incidents(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL,
    started REAL NOT NULL, deadline REAL NOT NULL, baseline TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS remediation_notices (
    incident TEXT PRIMARY KEY REFERENCES verification(incident) ON DELETE CASCADE,
    state TEXT NOT NULL, observed REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True)
class Verification:
    incident: str
    action: str
    outcome: str
    baseline: str
    state: str
    started: float
    deadline: float

    def summary(self, status: str, detail: str) -> str:
        reason = "request rejected" if self.outcome == "rejected" else "verification deadline elapsed"
        at = datetime.fromtimestamp(self.started, UTC).isoformat()
        return (f"Recovery unverified ({reason}). Before action: {self.baseline}. "
                f"Action: {self.action} requested at {at}, outcome: {self.outcome}. Latest check: {status} · {detail}.")


def observe_verification(db, identifier, state, now, sample, notify):
    """Advance only on a new sample of the affected service, in the sample transaction."""
    if state not in (IncidentState.OPEN, IncidentState.RESOLVED):
        return
    row = db.execute("SELECT * FROM verification WHERE incident=?", (identifier,)).fetchone()
    detail = "Check unavailable" if sample["status"] == "unknown" else sample.get("detail", "")[:512]
    if not row:
        return
    if state == IncidentState.RESOLVED:
        next_state = "recovered"
    elif row["state"] == "pending" and (now >= row["deadline"] or row["outcome"] == "rejected"):
        next_state = "unverified"
    else:
        return
    db.execute("DELETE FROM remediation_notices WHERE incident=?", (identifier,))
    if notify:
        db.execute("INSERT INTO remediation_notices(incident,state,observed) VALUES(?,?,?)",
                   (identifier, next_state, now))
    db.execute("UPDATE verification SET state=? WHERE incident=?", (next_state, row["incident"]))
    db.execute("INSERT INTO incident_events(incident,at,event,detail) VALUES(?,?,?,?)",
               (row["incident"], now, "verification " + next_state, detail))

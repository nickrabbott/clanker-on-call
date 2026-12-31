"""One active lifecycle per check. Write transitions with the polling snapshot."""

import json
import logging
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import TypeAdapter

from clanker_on_call.incidents.verification import observe_verification
from clanker_on_call.incidents.lifecycle import transition
from clanker_on_call.incidents.models import CheckIncident, IncidentState
from clanker_on_call.incidents.policy import IncidentPolicy
from clanker_on_call.monitoring.checks.runner import Result, Status
from clanker_on_call.monitoring.measurements import condition_from, encode, from_sample


SCHEMA = """
CREATE TABLE IF NOT EXISTS check_incidents (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, payload BLOB NOT NULL,
    resolved REAL, pending TEXT, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_incident
    ON check_incidents(name) WHERE resolved IS NULL;
CREATE INDEX IF NOT EXISTS incident_resolution ON check_incidents(resolved);
CREATE TABLE IF NOT EXISTS incident_events (
    id INTEGER PRIMARY KEY, incident TEXT NOT NULL REFERENCES check_incidents(id) ON DELETE CASCADE,
    at REAL NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL, priority TEXT,
    measurements TEXT, condition TEXT
);
CREATE INDEX IF NOT EXISTS incident_timeline ON incident_events(incident,id);
"""
codec = TypeAdapter(CheckIncident)


def observe(db, sample: dict, policy: IncidentPolicy, now: float, notify: bool):
    name = sample["name"]
    row = db.execute(
        "SELECT * FROM check_incidents WHERE name=? AND resolved IS NULL", (name,)
    ).fetchone()
    previous = codec.validate_json(row["payload"]) if row else None
    result = Result(name, Status(sample["status"]), "")
    current = transition(previous, result, policy, datetime.fromtimestamp(now, UTC), new_id=uuid4())
    if current is previous:
        return current.state if current else None
    if current is None:
        db.execute("DELETE FROM check_incidents WHERE id=?", (row["id"],))
        return

    pending = row["pending"] if row else None
    attempts = row["attempts"] if row else 0
    resolved = current.state == IncidentState.RESOLVED
    if resolved:
        # Avoid a recovery message for an opening we never tried to deliver.
        pending = "resolved" if notify and attempts else None
        attempts = 0
    elif current.opened_at and (not previous or not previous.opened_at):
        # A delayed recovery for a previous outage would now be misleading.
        db.execute("UPDATE check_incidents SET pending=NULL WHERE name=? AND pending='resolved'", (name,))
        pending = "open" if notify else None
    if not previous or previous.state != current.state:
        logging.info("Incident %s %s %s", current.id, name, current.state)
    db.execute("""
        INSERT INTO check_incidents(id,name,payload,resolved,pending,attempts)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, resolved=excluded.resolved,
            pending=excluded.pending, attempts=excluded.attempts
    """, (str(current.id), name, codec.dump_json(current), now if resolved else None,
          pending, attempts))
    if not previous or previous.state != current.state or previous.last_status != current.last_status:
        detail = "Check unavailable" if result.status == Status.UNKNOWN else sample.get("detail", "")[:512]
        if name == "truenas" and sample.get("detail") == "TrueNAS certificate fingerprint mismatch":
            detail = sample["detail"]
        typed = from_sample(sample) if "measurements" in sample else ()
        db.execute("""INSERT INTO incident_events(incident,at,event,detail,priority,measurements,condition)
                      VALUES(?,?,?,?,?,?,?)""", (str(current.id), now,
                      f"{current.state.value} · {result.status.value}", detail, policy.priority.value,
                      json.dumps(encode(typed)) if typed else None, condition_from(sample)))
    observe_verification(db, str(current.id), current.state, now, sample, notify)
    return current.state


def migrate(db):
    """Add columns introduced after a table was first created. Safe to repeat."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(incident_events)")}
    for column in ("measurements", "condition"):
        if column not in columns:
            db.execute(f"ALTER TABLE incident_events ADD COLUMN {column} TEXT")


def incident_summary(row):
    record = codec.validate_json(row["payload"])
    return codec.dump_python(record, mode="json")

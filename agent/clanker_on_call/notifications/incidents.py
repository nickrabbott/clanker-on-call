"""Drain incident alerts once per polling round from a single server process."""

import logging

from clanker_on_call.history import History
from clanker_on_call.incidents.models import OpeningReason
from clanker_on_call.incidents.store import codec
from clanker_on_call.notifications import DeliveryError, Notification, NotificationProvider


REASONS = {
    OpeningReason.FAILURE: "Repeated failed checks.",
    OpeningReason.UNKNOWN: "Repeated inconclusive checks. Service health is unknown.",
    OpeningReason.NO_HEALTHY_SAMPLE: "No healthy sample across repeated checks.",
}


async def deliver_pending(history: History, provider: NotificationProvider, names: set[str]):
    """Reserve attempts before network I/O. Never hold SQLite locks across an await."""
    with history.connect() as db:
        rows = db.execute("""
            SELECT * FROM check_incidents WHERE pending IS NOT NULL AND attempts < 3
            ORDER BY rowid
        """).fetchall()
    for row in rows:
        if row["name"] not in names:
            continue
        incident = codec.validate_json(row["payload"])
        event = row["pending"]
        key = (row["id"], event)
        with history.connect() as db:
            claimed = db.execute("""
                UPDATE check_incidents SET attempts=attempts+1
                WHERE id=? AND pending=? AND attempts=?
            """, (*key, row["attempts"]))
            if not claimed.rowcount:
                continue
        if event == "open":
            detail = REASONS[incident.opening_reason] + " Check the Clanker dashboard."
            when = incident.opened_at
        else:
            detail = "Recovery confirmed by healthy checks."
            when = incident.resolved_at
        message = Notification(
            title=f"Clanker · {incident.check} · {event.upper()}",
            body=f"{detail}\n{when.isoformat()} · Incident {str(incident.id)[:8]}",
        )
        try:
            await provider.send(message)
        except DeliveryError:
            logging.warning("Incident %s %s delivery unconfirmed (attempt %d/3)",
                            incident.id, event, row["attempts"] + 1)
            continue
        with history.connect() as db:
            db.execute("UPDATE check_incidents SET pending=NULL WHERE id=? AND pending=?", key)
        logging.info("Incident %s %s notification accepted", incident.id, event)

"""Drain incident alerts once per polling round from a single server process."""

import logging
import time

from clanker_on_call.history import History
from clanker_on_call.incidents.store import codec
from clanker_on_call.notifications import DeliveryError, NotificationProvider
from clanker_on_call.notifications.messages import incident_notice


async def deliver_pending(history: History, provider: NotificationProvider, names: set[str], origin: str = ""):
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
            opening = db.execute("""SELECT priority,detail,measurements,condition FROM incident_events
                WHERE incident=? AND event LIKE 'open · %' ORDER BY id LIMIT 1""", (row["id"],)).fetchone()
            recovery = db.execute("""SELECT detail,measurements,condition FROM incident_events
                WHERE incident=? AND event='resolved · ok'""", (row["id"],)).fetchone()
        message = incident_notice(incident, event, opening, recovery, origin)
        accepted = False
        try:
            await provider.send(message)
            accepted = True
        except DeliveryError:
            logging.warning("Incident %s %s delivery unconfirmed (attempt %d/3)",
                            incident.id, event, row["attempts"] + 1)
        with history.connect() as db:
            outcome = "accepted" if accepted else "unconfirmed"
            db.execute("""INSERT INTO incident_events(incident,at,event,detail) VALUES(?,?,?,?)""",
                       (row["id"], time.time(), f"{event} notification · {outcome}",
                        f"Attempt {row['attempts'] + 1} of 3"))
            if accepted:
                db.execute("UPDATE check_incidents SET pending=NULL WHERE id=? AND pending=?", key)
                logging.info("Incident %s %s notification accepted", incident.id, event)

"""Local check snapshots and an atomic reservation for each paid investigation."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from clanker_on_call.incidents.store import SCHEMA, observe


class History:
    def __init__(self, directory: str, days: int = 30):
        self.days = days
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        self.path = path / "clanker.sqlite3"
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY, at REAL, checks TEXT, fingerprint TEXT);
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, at REAL, source TEXT, fingerprint TEXT,
                    summary TEXT, state TEXT, events TEXT DEFAULT '[]', report TEXT);
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def record(self, checks: list[dict], fingerprint: str, *, policies=None, notify=False):
        now = time.time()
        with self.connect() as db:
            db.execute("INSERT INTO snapshots(at, checks, fingerprint) VALUES(?,?,?)",
                       (now, json.dumps(checks), fingerprint))
            if policies is not None:
                if not notify:
                    db.execute("""UPDATE check_incidents SET pending=NULL, attempts=0
                                  WHERE pending IS NOT NULL OR (resolved IS NULL AND attempts>0)""")
                for sample in checks:
                    observe(db, sample, policies[sample["name"]], now, notify)
            db.execute("DELETE FROM check_incidents WHERE resolved < ?", (now - self.days * 86400,))
            db.execute("DELETE FROM snapshots WHERE id <= (SELECT max(id)-168 FROM snapshots)")
            db.execute("DELETE FROM runs WHERE at < ?", (time.time() - self.days * 86400,))

    def reserve(self, incident, fingerprint: str, daily_limit: int, deadline: int) -> str | None:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM runs WHERE at < ?", (now - self.days * 86400,))
            db.execute("UPDATE runs SET state='interrupted' WHERE state='running' AND at < ?",
                       (now - deadline - 60,))
            if db.execute("SELECT 1 FROM runs WHERE state='running'").fetchone():
                return "busy"
            if incident.source == "monitor":
                previous = db.execute(
                    "SELECT * FROM runs WHERE source='monitor' ORDER BY at DESC LIMIT 1"
                ).fetchone()
                if previous and previous["fingerprint"] == fingerprint:
                    changed = db.execute(
                        "SELECT 1 FROM snapshots WHERE at > ? AND fingerprint != ?",
                        (previous["at"], fingerprint),
                    ).fetchone()
                    if not changed and (previous["state"] == "completed" or now - previous["at"] < 3600):
                        return "already investigated"
            count = db.execute("SELECT count(*) FROM runs WHERE at >= ?", (now - 86400,)).fetchone()[0]
            if count >= daily_limit:
                return "daily limit"
            db.execute("INSERT INTO runs(id,at,source,fingerprint,summary,state) VALUES(?,?,?,?,?,'running')",
                       (str(incident.id), now, incident.source, fingerprint, incident.summary))

    def update(self, incident, events, state="running", report=None):
        with self.connect() as db:
            db.execute("UPDATE runs SET events=?, state=?, report=? WHERE id=?",
                       (json.dumps(events), state, json.dumps(report), str(incident.id)))

    def snapshot(self) -> dict:
        with self.connect() as db:
            samples = [{"at": r["at"], "checks": json.loads(r["checks"])}
                       for r in db.execute("SELECT * FROM snapshots ORDER BY id DESC LIMIT 24")]
            runs = [dict(r) for r in db.execute(
                "SELECT id,at,source,summary,state,events,report FROM runs ORDER BY at DESC LIMIT 20"
            )]
        for run in runs:
            run["events"] = json.loads(run["events"])
            run["report"] = json.loads(run["report"] or "null")
        return {"samples": samples, "runs": runs}

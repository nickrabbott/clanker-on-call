"""Local check snapshots and an atomic reservation for each paid investigation."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from clanker_on_call.incidents import verification
from clanker_on_call.incidents.recurrence import recurrence
from clanker_on_call.incidents.store import SCHEMA, incident_summary, migrate, observe


class History:
    def __init__(self, directory: str, days: int = 30):
        self.days = days
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        self.path = path / "clanker.sqlite3"
        with self.connect() as db:
            db.executescript(SCHEMA + verification.SCHEMA)
            migrate(db)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS deployments (
                    environment TEXT PRIMARY KEY, version TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY, at REAL, checks TEXT, fingerprint TEXT);
                CREATE INDEX IF NOT EXISTS snapshot_time ON snapshots(at);
                CREATE TABLE IF NOT EXISTS check_samples (
                    name TEXT NOT NULL, snapshot INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
                    PRIMARY KEY(name, snapshot)
                );
                CREATE INDEX IF NOT EXISTS by_snapshot ON check_samples(snapshot);
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, at REAL, source TEXT, fingerprint TEXT,
                    summary TEXT, state TEXT, events TEXT DEFAULT '[]', report TEXT);
                CREATE TABLE IF NOT EXISTS incident_runs (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
                    incident_id TEXT NOT NULL REFERENCES check_incidents(id) ON DELETE CASCADE,
                    request_id TEXT UNIQUE
                );
                CREATE INDEX IF NOT EXISTS linked_runs ON incident_runs(incident_id);
            """)
            # Older versions recorded full rounds without the per-check index.
            if not db.execute("SELECT 1 FROM check_samples LIMIT 1").fetchone():
                for row in db.execute("SELECT id,checks FROM snapshots ORDER BY id DESC LIMIT 24"):
                    db.executemany("INSERT OR IGNORE INTO check_samples(name,snapshot) VALUES(?,?)",
                                   [(sample["name"], row["id"]) for sample in json.loads(row["checks"])])

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def record(self, checks: list[dict], fingerprint: str | None, *, policies=None, notify=False):
        now = time.time()
        states = {}
        with self.connect() as db:
            snapshot = db.execute("INSERT INTO snapshots(at, checks, fingerprint) VALUES(?,?,?)",
                                  (now, json.dumps(checks), fingerprint)).lastrowid
            db.executemany("INSERT INTO check_samples(name,snapshot) VALUES(?,?)",
                           [(sample["name"], snapshot) for sample in checks])
            if policies is not None:
                if not notify:
                    db.execute("""UPDATE check_incidents SET pending=NULL, attempts=0
                                  WHERE pending IS NOT NULL OR (resolved IS NULL AND attempts>0)""")
                for sample in checks:
                    name = sample["name"]
                    states[name] = observe(db, sample, policies[name], now, notify)
            db.execute("DELETE FROM check_incidents WHERE resolved < ?", (now - self.days * 86400,))
            db.execute("DELETE FROM snapshots WHERE at < ?", (now - self.days * 86400,))
            db.execute("DELETE FROM runs WHERE at < ?", (time.time() - self.days * 86400,))
        return states

    def check_series(self, names):
        """Read the latest 24 actual observations independently for each active check."""
        with self.connect() as db:
            series = {}
            for name in names:
                rows = db.execute("""
                    SELECT at,checks FROM check_samples JOIN snapshots ON snapshot=id
                    WHERE name=? ORDER BY snapshot DESC LIMIT 24
                """, (name,))
                series[name] = [{"at": row["at"], **sample} for row in rows
                                for sample in json.loads(row["checks"]) if sample["name"] == name]
            return series

    def incidents(self):
        """List all active checks and the twenty most recent recoveries."""
        with self.connect() as db:
            active = db.execute("""
                SELECT c.payload, (
                    SELECT r.id FROM incident_runs link JOIN runs r ON r.id=link.run_id
                    WHERE link.incident_id=c.id ORDER BY r.at DESC, r.rowid DESC LIMIT 1
                ) AS latest_run_id
                FROM check_incidents c WHERE c.resolved IS NULL ORDER BY c.rowid DESC
            """)
            recent = db.execute("SELECT payload FROM check_incidents WHERE resolved IS NOT NULL ORDER BY resolved DESC LIMIT 20")
            current = [{**incident_summary(row), "latest_run_id": row["latest_run_id"]} for row in active]
            return current + [incident_summary(row) for row in recent]

    def recurrence(self, identifier):
        with self.connect() as db:
            db.execute("BEGIN")
            return recurrence(db, identifier)

    def incident(self, identifier):
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT payload FROM check_incidents WHERE id=?", (identifier,)).fetchone()
            if not row:
                return None
            events = db.execute("""SELECT at,event,detail,priority FROM incident_events
                                   WHERE incident=? ORDER BY id""", (identifier,))
            runs = db.execute("""SELECT id,at,state FROM runs JOIN incident_runs ON runs.id=run_id
                                 WHERE incident_id=? ORDER BY at DESC, runs.rowid DESC""", (identifier,))
            return {**incident_summary(row), "recurrence": recurrence(db, identifier),
                    "events": [dict(event) for event in events],
                    "runs": [dict(run) for run in runs]}

    def verification_for(self, check: str) -> verification.Verification | None:
        with self.connect() as db:
            row = db.execute("""
                SELECT v.incident,v.action,v.outcome,v.baseline,v.state,v.started,v.deadline FROM verification v
                JOIN check_incidents c ON c.id=v.incident WHERE c.name=? AND c.resolved IS NULL
            """, (check,)).fetchone()
            return verification.Verification(**dict(row)) if row else None

    def claim_refresh(self, identifier: str, run_id: str) -> str | None:
        return self.claim_action(identifier, run_id, "refresh_jellyfin_guide")

    def claim_action(self, identifier: str, run_id: str, action: str) -> str | None:
        """Commit before POST. An interrupted request consumes the attempt."""
        check, label = {
            "refresh_jellyfin_guide": ("jellyfin-guide", "guide refresh"),
            "redeploy_jellyfin": ("jellyfin", "Jellyfin redeploy"),
            "start_truenas_vm": ("truenas-vms", "TrueNAS VM start"),
        }[action]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT c.payload,r.summary FROM check_incidents c JOIN incident_runs l ON l.incident_id=c.id
                JOIN runs r ON r.id=l.run_id WHERE c.id=? AND c.name=?
                AND r.id=? AND r.source='monitor' AND r.state='running'
                AND l.request_id='monitor:' || c.id
            """, (identifier, check, run_id)).fetchone()
            if not row or incident_summary(row)["state"] != "open":
                return "No active authorized incident"
            now = time.time()
            if db.execute("SELECT 1 FROM incident_events WHERE incident=? AND event='Jellyfin redeploy requires approval'",
                          (identifier,)).fetchone():
                return "Human approval required"
            if action in ("redeploy_jellyfin", "start_truenas_vm") and incident_summary(row)["last_status"] != "failing":
                return "Human approval required for unknown health"
            if db.execute("""SELECT 1 FROM verification WHERE incident=? OR (started>? AND (action='start_truenas_vm')=?)""",
                          (identifier, now - 900, action == "start_truenas_vm")).fetchone():
                return "Remediation action already attempted or cooling down"
            db.execute("""INSERT INTO verification(incident,run_id,action,outcome,started,deadline,baseline)
                          VALUES(?,?,?,'unconfirmed',?,?,?)""",
                       (identifier, run_id, action, now, now + verification.WINDOW_SECONDS, row["summary"][:512]))
            db.execute("""INSERT INTO incident_events(incident,at,event,detail) VALUES(?,?,?,?)""",
                       (identifier, now, f"{label} reserved", f"Run {run_id}"))

    def record_refresh(self, identifier: str, run_id: str, outcome: str):
        self.record_action(identifier, run_id, outcome)

    def record_action(self, identifier: str, run_id: str, outcome: str):
        with self.connect() as db:
            row = db.execute("""UPDATE verification SET outcome=? WHERE incident=? AND run_id=?
                              RETURNING action""", (outcome, identifier, run_id)).fetchone()
            if row:
                label = {"refresh_jellyfin_guide": "guide refresh", "redeploy_jellyfin": "Jellyfin redeploy",
                         "start_truenas_vm": "TrueNAS VM start"}[row["action"]]
                db.execute("""INSERT INTO incident_events(incident,at,event,detail) VALUES(?,?,?,?)""",
                           (identifier, time.time(), f"{label} {outcome}", f"Run {run_id}"))

    def require_approval(self, identifier, run_id, reason):
        with self.connect() as db:
            db.execute("""INSERT INTO incident_events(incident,at,event,detail)
                          SELECT ?,?,'Jellyfin redeploy requires approval',? WHERE NOT EXISTS
                          (SELECT 1 FROM incident_events WHERE incident=? AND event='Jellyfin redeploy requires approval')""",
                       (identifier, time.time(), f"Run {run_id} · {reason}", identifier))

    def reserve_open(self, incident, daily_limit, deadline) -> str | None:
        """Claim at most one automatic attempt per confirmed incident."""
        with self.connect() as db:
            row = db.execute("SELECT id FROM check_incidents WHERE name=? AND resolved IS NULL",
                             (incident.resource,)).fetchone()
        if row:
            identifier = row["id"]
            blocked = self.reserve(incident, identifier, daily_limit, deadline,
                                   incident_id=identifier, request_id=f"monitor:{identifier}")
            if not blocked:
                return identifier
        return None

    def reserve(self, incident, fingerprint: str, daily_limit: int, deadline: int, *,
                incident_id=None, request_id=None) -> str | None:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM runs WHERE at < ?", (now - self.days * 86400,))
            if incident_id:
                row = db.execute("SELECT payload FROM check_incidents WHERE id=?", (incident_id,)).fetchone()
                if not row or not incident_summary(row)["opened_at"]:
                    return "incident unavailable"
                if incident.source in ("monitor", "verification") and incident_summary(row)["state"] != "open":
                    return "incident unavailable"
                if db.execute("SELECT 1 FROM incident_runs WHERE request_id=?", (request_id,)).fetchone():
                    return "duplicate"
            db.execute("UPDATE runs SET state='interrupted' WHERE state='running' AND at < ?",
                       (now - deadline - 60,))
            if db.execute("SELECT 1 FROM runs WHERE state='running'").fetchone():
                return "busy"
            if incident.source == "monitor" and not incident_id:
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
            if incident.source == "verification":
                claimed = db.execute("""UPDATE verification SET state='followed_up'
                    WHERE incident=? AND state='unverified'""", (incident_id,))
                if not claimed.rowcount:
                    return "follow-up unavailable"
            db.execute("INSERT INTO runs(id,at,source,fingerprint,summary,state) VALUES(?,?,?,?,?,'running')",
                       (str(incident.id), now, incident.source, fingerprint, incident.summary))
            if incident.source == "verification":
                db.execute("INSERT INTO incident_events(incident,at,event,detail) VALUES(?,?,?,?)",
                           (incident_id, now, "verification follow-up", f"Run {incident.id}"))
            if incident_id:
                db.execute("INSERT INTO incident_runs(run_id,incident_id,request_id) VALUES(?,?,?)",
                           (str(incident.id), incident_id, request_id))

    def update(self, incident, events, state="running", report=None):
        with self.connect() as db:
            db.execute("UPDATE runs SET events=?, state=?, report=? WHERE id=?",
                       (json.dumps(events), state, json.dumps(report), str(incident.id)))

    def investigations(self, identifier=None):
        query = """SELECT runs.id,at,source,summary,state,events,report,incident_id,
                          check_incidents.name AS incident_check
                   FROM runs LEFT JOIN incident_runs ON runs.id=run_id
                   LEFT JOIN check_incidents ON check_incidents.id=incident_id"""
        with self.connect() as db:
            if identifier:
                rows = db.execute(query + " WHERE runs.id=?", (identifier,))
            else:
                rows = db.execute(query + " ORDER BY at DESC LIMIT 20")
            runs = [dict(row) for row in rows]
        for run in runs:
            run["events"] = json.loads(run["events"])
            run["report"] = json.loads(run["report"] or "null")
        return runs

    def snapshot(self) -> dict:
        with self.connect() as db:
            samples = [{"at": r["at"], "checks": json.loads(r["checks"])}
                       for r in db.execute("SELECT * FROM snapshots ORDER BY id DESC LIMIT 24")]
        return {"samples": samples, "runs": self.investigations()}

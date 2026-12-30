"""Discover actionable plans independently of dashboard requests."""

import asyncio
import hashlib
import json
import logging
import time
from uuid import uuid4

from clanker_on_call.approvals import NoUpgrade, NotEligible

INTERVAL = 15 * 60


def fingerprint(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


class MaintenanceWatch:
    def __init__(self, gate, actions=None):
        self.gate = gate
        self.actions = gate.actions if gate else actions
        self.lock = asyncio.Lock()
        self.recheck = self.actions.rescan
        if not gate:
            return
        with self.actions.history.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS maintenance_notices (
                destination TEXT, scope TEXT, fingerprint TEXT, notice TEXT, ts TEXT,
                next_attempt REAL, PRIMARY KEY(destination, scope))""")

    async def scan(self, scopes=None):
        for scope in sorted(self.actions.scopes if scopes is None else scopes, key=lambda s: (s != "reboot", s)):
            try:
                async with self.lock, asyncio.timeout(75):
                    await self.check(scope)
            except NotEligible:
                self.actions.availability[scope] = {"state": "blocked"}
            except Exception as error:
                if self.actions.availability.get(scope, {}).get("state") == "checking":
                    self.actions.availability[scope] = {"state": "unknown"}
                logging.warning("Maintenance availability check skipped for %s (%s)", scope, type(error).__name__)

    async def check(self, scope):
        started = time.time()
        availability = self.actions.availability
        with self.actions.history.connect() as db:
            if db.execute("""SELECT 1 FROM maintenance_actions
                    WHERE state IN ('checking','submitting','verifying')""").fetchone():
                availability[scope] = {"state": "busy"}
                return
        availability[scope] = {"state": "checking"}
        try:
            plan = await self.actions.current(scope)
        except NoUpgrade:
            plan = None
        except NotEligible:
            if scope != "redeploy" or self.actions.failing_jellyfin():
                raise
            plan = None
        if plan is None:
            availability[scope] = {"state": "clear"}
            with self.actions.history.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                self.actions.retire_previews(db, scope, None, matching=False, before=started)
                if self.gate:
                    db.execute("DELETE FROM maintenance_notices WHERE destination=? AND scope=?",
                               (self.gate.destination, scope))
            return
        if plan["scope"] != scope:
            raise ValueError("Unexpected scope")
        ready = self.actions.actionable(plan)
        state = "ready" if ready else "clear"
        if plan.get("preview_only") and (plan.get("packages") or (scope == "reboot" and plan.get("reboot_required"))):
            state = "preview"
        summary = {"state": state}
        if scope in ("all", "security"):
            summary["changes"] = len(plan["packages"])
        elif scope == "jellyfin":
            summary.update(installed=plan["installed"], available=plan["available"],
                           version=plan["current"], target=plan["target"])
        elif scope == "redeploy":
            summary["incident"] = plan["incident"]
        with self.actions.history.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.actions.retire_previews(db, scope, plan if ready else None, matching=False, before=started)
        availability[scope] = summary
        if not self.gate or not self.gate.online:
            return
        destination = self.gate.destination
        if not ready:
            with self.actions.history.connect() as db:
                db.execute("DELETE FROM maintenance_notices WHERE destination=? AND scope=?", (destination, scope))
            return
        digest = fingerprint(plan)
        notice = str(uuid4())
        with self.actions.history.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT * FROM maintenance_notices WHERE destination=? AND scope=?",
                               (destination, scope)).fetchone()
            if prior and prior["fingerprint"] == digest and (prior["ts"] or prior["next_attempt"] > time.time()):
                return
            db.execute("INSERT OR REPLACE INTO maintenance_notices VALUES(?,?,?,?,NULL,?)",
                       (destination, scope, digest, notice, time.time() + INTERVAL))
        await self.publish(plan, notice)

    async def publish(self, plan, notice):
        gate = self.gate
        message, key = gate.prepare_notice(plan, notice)
        result = await gate.api("chat.postMessage", **message)
        ts = gate.message_ts(result)
        with self.actions.history.connect() as db:
            if not db.execute("UPDATE maintenance_notices SET ts=?, fingerprint=? WHERE destination=? AND notice=?",
                              (ts, fingerprint(plan), gate.destination, notice)).rowcount:
                return
            if key:
                db.execute("""INSERT INTO slack_decisions(id,destination,ts,displayed)
                              VALUES(?,?,?,'pending')""", (key, gate.destination, ts))
        logging.info("Slack maintenance request delivered · %s · %s", gate.environment, plan["scope"])

    async def run(self):
        while True:
            self.actions.full_scan = False
            self.recheck.clear()
            await self.scan()
            deadline = time.monotonic() + INTERVAL
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    await asyncio.wait_for(self.recheck.wait(), remaining)
                except TimeoutError:
                    break
                self.recheck.clear()
                if self.actions.full_scan:
                    break
                await self.scan(["redeploy"])

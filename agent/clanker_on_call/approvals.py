"""Operator-only, single-use maintenance previews and durable verification."""

import asyncio
import ssl
import hashlib
import json
import logging
import time
from urllib.parse import urlsplit
from uuid import uuid4

from clanker_on_call.config import SettingError, get_setting, load_jellyfin, load_truenas, load_vm
from clanker_on_call.settings_file import file_reason
from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.ubuntu_maintenance import UbuntuMaintenance

JELLYFIN = {"jellyfin", "redeploy"}
SCOPES = JELLYFIN | {"security", "all", "reboot"}


class NotEligible(ValueError):
    """A known maintenance precondition is unsatisfied."""


class NoUpgrade(NotEligible):
    """TrueNAS confirmed there is no catalog upgrade."""


def configured(history):
    scopes = frozenset(s.strip() for s in get_setting("CLANKER_MAINTENANCE_ACTIONS", "").split(",") if s.strip())
    if not scopes:
        return None
    if not scopes <= SCOPES:
        raise SettingError("Unknown maintenance action")
    nas = jellyfin = guest = vm = None
    if scopes & JELLYFIN:
        nas, jellyfin = load_truenas(), load_jellyfin()
        if jellyfin.host != nas.host:
            raise SettingError("Jellyfin maintenance requires a direct TrueNAS host match")
    if scopes - JELLYFIN:
        token = get_setting("UBUNTU_MAINTENANCE_TOKEN")
        vm = load_vm()
        ca_path = get_setting("UBUNTU_MAINTENANCE_CA_PATH", "") or None
        try:
            guest = UbuntuMaintenance(get_setting("UBUNTU_MAINTENANCE_URL"), token, ca_path)
        except OSError as error:
            # ssl reports a missing CA file without its name.
            raise SettingError(f"Cannot load UBUNTU_MAINTENANCE_CA_PATH at {ca_path}: {file_reason(error)}") from None
        except ssl.SSLError:
            raise SettingError(f"UBUNTU_MAINTENANCE_CA_PATH at {ca_path} is not a valid PEM certificate") from None
        if (token == get_setting("VM_MCP_TOKEN") or
                urlsplit(guest.url).hostname != urlsplit(get_setting("VM_MCP_URL")).hostname):
            raise SettingError("Use a dedicated token and the monitored Ubuntu host")
    endpoints = {}
    if nas:
        endpoints["jellyfin"] = f"{nas.host}:{nas.port}/{nas.pin.hex()}/{jellyfin.jellyfin_url}"
    if guest:
        endpoints["ubuntu"] = guest.url
    return Approvals(history, scopes, nas, jellyfin, guest, vm, endpoints)


class Approvals:
    def __init__(self, history, scopes, nas=None, jellyfin=None, guest=None, vm=None, endpoints=None):
        self.history, self.scopes = history, scopes
        self.availability = {}
        self.rescan = asyncio.Event()
        self.full_scan = False

        # Persist decisions, but rebuild availability from fresh probes on startup.
        self.binding = hashlib.sha256(json.dumps(endpoints, sort_keys=True).encode()).hexdigest()
        self.nas, self.jellyfin, self.guest, self.vm = nas, jellyfin, guest, vm
        with history.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS maintenance_actions(
                id TEXT PRIMARY KEY, binding TEXT, actor TEXT, scope TEXT, plan TEXT, created REAL,
                state TEXT, started REAL, job INTEGER)""")

            db.execute("""CREATE TABLE IF NOT EXISTS slack_decisions(
                id TEXT PRIMARY KEY REFERENCES maintenance_actions(id) ON DELETE CASCADE,
                destination TEXT NOT NULL, ts TEXT, decided_by TEXT, displayed TEXT, next_attempt REAL DEFAULT 0)""")

    def activity(self):
        with self.history.connect() as db:
            return [dict(row) for row in db.execute("""SELECT substr(id,1,8) AS reference,scope,created,state FROM maintenance_actions
                WHERE state != 'preview' ORDER BY created DESC LIMIT 8""")]

    async def export_ready(self):
        status = await asyncio.to_thread(self.vm.export_status)
        return (status.get("timer_active") is True and status.get("share_mounted") is True
                and status.get("result") == "success" and status.get("active_state") == "inactive")

    async def dvr_idle(self) -> bool:
        """Jellyfin disruption waits for recordings in progress or starting soon. Uncertainty blocks."""
        try:
            dvr = await self.jellyfin.recordings()
        except ServiceError:
            return False
        return dvr.get("recording") == 0 and dvr.get("upcoming") == 0

    def failing_jellyfin(self):
        return next((item["id"] for item in self.history.incidents()
                     if item["check"] == "jellyfin" and item["state"] == "open"
                     and item["last_status"] == "failing"), None)

    async def current(self, scope):
        if scope not in self.scopes or scope not in SCOPES:
            raise ValueError
        if scope == "redeploy":
            incident = self.failing_jellyfin()
            if not incident or self.history.verification_for("jellyfin"):
                raise NotEligible
            with self.history.connect() as db:
                if db.execute("""SELECT 1 FROM maintenance_actions WHERE scope='redeploy'
                        AND binding=? AND state IN ('submitting','verifying','verified','unconfirmed','failed')
                        AND json_extract(plan,'$.incident')=?""", (self.binding, incident)).fetchone():
                    raise NotEligible
            async with asyncio.timeout(16):
                app = await asyncio.to_thread(self.nas.app_status, "jellyfin")
                if (app["name"] != "jellyfin" or app["state"] != "RUNNING" or app["custom_app"] is not False
                        or (await asyncio.to_thread(self.jellyfin.probe_health)).get("healthy") is not False):
                    raise NotEligible
                occupied = (await self.jellyfin.playback()).get("occupied")
                if type(occupied) is not int or occupied != 0 or self.failing_jellyfin() != incident:
                    raise NotEligible
                if not await self.dvr_idle():
                    raise NotEligible
            return dict(scope=scope, incident=incident, target=app["version"], installed=app["human_version"])
        if scope != "jellyfin":
            if not await self.export_ready():
                raise ValueError
            return await self.guest.preview(scope)
        app = await asyncio.to_thread(self.nas.update_details, "jellyfin")
        if app.get("name") == "jellyfin" and app.get("upgrade_available") is False:
            raise NoUpgrade
        if (app["name"] != "jellyfin" or app["state"] != "RUNNING" or app["custom_app"] is not False
                or app["upgrade_available"] is not True or app["version"] == app["upgrade_version"]
                or (await asyncio.to_thread(self.jellyfin.probe_health)).get("healthy") is not True
                or type(occupied := (await self.jellyfin.playback()).get("occupied")) is not int
                or occupied != 0 or not await self.dvr_idle()):
            raise NotEligible
        return dict(scope=scope, current=app["version"], target=app["upgrade_version"],
                    installed=app["human_version"], available=app["upgrade_human_version"])

    async def preview(self, actor, scope, incident=None):
        plan = await self.current(scope)
        if scope == "redeploy" and incident != plan["incident"]:
            raise ValueError
        return self.store_preview(actor, plan)

    def actionable(self, plan):
        scope = plan["scope"]
        if scope not in self.scopes or plan.get("preview_only"):
            return False
        return scope in JELLYFIN or (plan["reboot_required"] if scope == "reboot" else bool(plan["packages"]))

    def store_preview(self, actor, plan):
        scope = plan["scope"]
        if not self.actionable(plan):
            return {"plan": plan}
        key, now = str(uuid4()), time.time()
        with self.history.connect() as db:
            db.execute("""DELETE FROM maintenance_actions WHERE state='preview' AND created<?
                AND NOT EXISTS (SELECT 1 FROM slack_decisions s
                    WHERE s.id=maintenance_actions.id AND s.ts IS NOT NULL)""", (now - 86400,))
            db.execute("INSERT INTO maintenance_actions VALUES(?,?,?,?,?,?,'preview',NULL,NULL)",
                       (key, self.binding, actor, scope, json.dumps(plan), now))
        return {"id": key, "plan": plan, "expires": now + 300}

    def retire_previews(self, db, scope, plan, *, matching, before):
        # Dashboard and Slack may independently preview the same operation.
        # Compare decoded plans so JSON key order cannot create a second grant.
        rows = db.execute("""SELECT id,plan FROM maintenance_actions
            WHERE binding=? AND scope=? AND state='preview' AND created<=?""",
            (self.binding, scope, before)).fetchall()
        db.executemany("UPDATE maintenance_actions SET state='superseded' WHERE id=?",
                       [(r["id"],) for r in rows if (json.loads(r["plan"]) == plan) == matching])

    async def decide(self, actor, key, approve, *, slack_user=None, slack_destination=None, slack_ts=None):
        with self.history.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM maintenance_actions WHERE id=? AND actor=? AND state='preview'",
                             (key, actor)).fetchone()
            if not row or row["binding"] != self.binding or row["scope"] not in self.scopes:
                raise ValueError
            # A delivered Slack request can be decided later. A dashboard ID alone
            # still expires five minutes after preview creation.
            if slack_user and not db.execute("""SELECT 1 FROM slack_decisions
                    WHERE id=? AND destination=? AND ts=? AND displayed IN ('pending','preview')""",
                    (key, slack_destination, slack_ts)).fetchone():
                raise ValueError
            expires = float("inf") if slack_user else row["created"] + 300
            if time.time() >= expires:
                raise ValueError
            if approve and db.execute("""SELECT 1 FROM maintenance_actions
                    WHERE state IN ('checking','submitting','verifying')""").fetchone():
                raise ValueError
            if slack_user:
                db.execute("UPDATE slack_decisions SET decided_by=? WHERE id=?", (slack_user, key))
            db.execute("UPDATE maintenance_actions SET state=?,started=? WHERE id=?",
                       ("checking" if approve else "rejected", time.time(), key))
            self.retire_previews(db, row["scope"], json.loads(row["plan"]), matching=True, before=time.time())
        if not approve:
            return "rejected"
        self.availability = {scope: {"state": "busy"} for scope in self.scopes}
        plan = json.loads(row["plan"])
        state, job = "blocked", None
        try:
            if await self.current(row["scope"]) == plan and time.time() < expires:
                with self.history.connect() as db:
                    if not db.execute("""UPDATE maintenance_actions SET state='submitting'
                            WHERE id=? AND state='checking'""", (key,)).rowcount:
                        raise ValueError
                state = "unconfirmed"
                if row["scope"] == "redeploy":
                    deadline = min(time.time() + 5, expires)
                    result = await asyncio.to_thread(self.nas.redeploy_jellyfin,
                                                     lambda: time.time() < deadline)
                    job = result["job_id"]
                elif row["scope"] == "jellyfin":
                    deadline = min(time.time() + 5, expires)
                    result = await asyncio.to_thread(self.nas.upgrade_jellyfin, plan["target"],
                                                     lambda: time.time() < deadline)
                    job = result["job_id"]
                else:
                    await self.guest.submit(plan)
                state = "verifying"
        except Exception:
            logging.warning("Maintenance %s %s", key, state)
        with self.history.connect() as db:
            db.execute("UPDATE maintenance_actions SET state=?,job=? WHERE id=?", (state, job, key))
        if state != "verifying":
            self.request_scan()
        return state

    def request_scan(self):
        self.full_scan = True
        self.rescan.set()

    async def verify(self, row):
        plan = json.loads(row["plan"])
        if row["scope"] in JELLYFIN:
            job = await asyncio.to_thread(self.nas.job_status, row["job"])
            expected = "app.redeploy" if row["scope"] == "redeploy" else "app.upgrade"
            if job.get("method") != expected:
                return
            if job["state"] in ("FAILED", "ABORTED"):
                return "failed"
            if job["state"] == "SUCCESS":
                app = await asyncio.to_thread(self.nas.app_status, "jellyfin")
                if (app.get("state") == "RUNNING" and app.get("version") == plan["target"]
                        and (await asyncio.to_thread(self.jellyfin.probe_health)).get("healthy") is True
                        and "occupied" in await self.jellyfin.playback()):
                    return "verified"
            return
        status = await self.guest.status(plan)
        if status == "failed":
            return "failed"
        if status == "complete" and await self.export_ready():
            fresh = await self.guest.preview("reboot")
            if row["scope"] == "reboot" and fresh["boot"] == plan["boot"]:
                return
            return "verified · reboot required" if fresh["reboot_required"] else "verified"

    async def tick(self):
        with self.history.connect() as db:
            expired = db.execute("""UPDATE maintenance_actions SET state='unconfirmed'
                WHERE state IN ('checking','submitting','verifying') AND started<?""", (time.time() - 900,)).rowcount
            row = db.execute("SELECT * FROM maintenance_actions WHERE state='verifying'").fetchone()
        if expired:
            self.request_scan()
        if row and row["binding"] == self.binding and row["scope"] in self.scopes:
            state = await self.verify(row)
            if state:
                with self.history.connect() as db:
                    db.execute("UPDATE maintenance_actions SET state=? WHERE id=?", (state, row["id"]))

                self.request_scan()

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception:
                logging.warning("Maintenance verification unavailable")
            await asyncio.sleep(15)

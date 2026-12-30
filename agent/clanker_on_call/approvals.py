"""Operator-only, single-use maintenance previews and durable verification."""

import asyncio
import hashlib
import json
import logging
import time
from urllib.parse import urlsplit
from uuid import uuid4

from clanker_on_call.config import SettingError, get_setting, load_jellyfin, load_truenas, load_vm
from clanker_on_call.services.ubuntu_maintenance import UbuntuMaintenance

SCOPES = {"jellyfin", "security", "all", "reboot"}


def configured(history):
    scopes = frozenset(s.strip() for s in get_setting("CLANKER_MAINTENANCE_ACTIONS", "").split(",") if s.strip())
    if not scopes:
        return None
    if not scopes <= SCOPES:
        raise SettingError("Unknown maintenance action")
    nas = jellyfin = guest = vm = None
    if "jellyfin" in scopes:
        nas, jellyfin = load_truenas(), load_jellyfin()
        if jellyfin.host != nas.host:
            raise SettingError("Jellyfin maintenance requires a direct TrueNAS host match")
    if scopes - {"jellyfin"}:
        token = get_setting("UBUNTU_MAINTENANCE_TOKEN")
        vm = load_vm()
        guest = UbuntuMaintenance(get_setting("UBUNTU_MAINTENANCE_URL"), token,
                                  get_setting("UBUNTU_MAINTENANCE_CA_PATH", "") or None)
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
        self.binding = hashlib.sha256(json.dumps(endpoints, sort_keys=True).encode()).hexdigest()
        self.nas, self.jellyfin, self.guest, self.vm = nas, jellyfin, guest, vm
        with history.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS maintenance_actions(
                id TEXT PRIMARY KEY, binding TEXT, actor TEXT, scope TEXT, plan TEXT, created REAL,
                state TEXT, started REAL, job INTEGER)""")

    def activity(self):
        with self.history.connect() as db:
            return [dict(row) for row in db.execute("""SELECT scope,created,state FROM maintenance_actions
                WHERE state != 'preview' ORDER BY created DESC LIMIT 8""")]

    async def export_ready(self):
        status = await asyncio.to_thread(self.vm.export_status)
        return (status.get("timer_active") is True and status.get("share_mounted") is True
                and status.get("result") == "success" and status.get("active_state") == "inactive")

    async def current(self, scope):
        if scope not in self.scopes or scope not in SCOPES:
            raise ValueError
        if scope != "jellyfin":
            if not await self.export_ready():
                raise ValueError
            return await self.guest.preview(scope)
        app = await asyncio.to_thread(self.nas.update_details, "jellyfin")
        if (app["name"] != "jellyfin" or app["state"] != "RUNNING" or app["custom_app"] is not False
                or app["upgrade_available"] is not True or app["version"] == app["upgrade_version"]
                or (await asyncio.to_thread(self.jellyfin.probe_health)).get("healthy") is not True
                or (await self.jellyfin.playback()).get("occupied") != 0):
            raise ValueError
        return dict(scope=scope, current=app["version"], target=app["upgrade_version"],
                    installed=app["human_version"], available=app["upgrade_human_version"])

    async def preview(self, actor, scope):
        plan = await self.current(scope)
        actionable = scope == "jellyfin" or (plan["reboot_required"] if scope == "reboot" else bool(plan["packages"]))
        if not actionable or plan.get("preview_only"):
            return {"plan": plan}
        key, now = str(uuid4()), time.time()
        with self.history.connect() as db:
            db.execute("DELETE FROM maintenance_actions WHERE state='preview' AND created<?", (now - 300,))
            db.execute("INSERT INTO maintenance_actions VALUES(?,?,?,?,?,?,'preview',NULL,NULL)",
                       (key, self.binding, actor, scope, json.dumps(plan), now))
        return {"id": key, "plan": plan, "expires": now + 300}

    async def decide(self, actor, key, approve):
        with self.history.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM maintenance_actions WHERE id=? AND actor=? AND state='preview'",
                             (key, actor)).fetchone()
            if not row or row["binding"] != self.binding or row["scope"] not in self.scopes or time.time() >= row["created"] + 300:
                raise ValueError
            if approve and db.execute("""SELECT 1 FROM maintenance_actions
                    WHERE state IN ('checking','submitting','verifying')""").fetchone():
                raise ValueError
            db.execute("UPDATE maintenance_actions SET state=?,started=? WHERE id=?",
                       ("checking" if approve else "rejected", time.time(), key))
        if not approve:
            return "rejected"
        plan = json.loads(row["plan"])
        state, job = "blocked", None
        try:
            if await self.current(row["scope"]) == plan and time.time() < row["created"] + 300:
                with self.history.connect() as db:
                    if not db.execute("""UPDATE maintenance_actions SET state='submitting'
                            WHERE id=? AND state='checking'""", (key,)).rowcount:
                        raise ValueError
                state = "unconfirmed"
                if row["scope"] == "jellyfin":
                    deadline = min(time.time() + 5, row["created"] + 300)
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
        return state

    async def verify(self, row):
        plan = json.loads(row["plan"])
        if row["scope"] == "jellyfin":
            job = await asyncio.to_thread(self.nas.job_status, row["job"])
            if job.get("method") != "app.upgrade":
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
            db.execute("""UPDATE maintenance_actions SET state='unconfirmed'
                WHERE state IN ('checking','submitting','verifying') AND started<?""", (time.time() - 900,))
            row = db.execute("SELECT * FROM maintenance_actions WHERE state='verifying'").fetchone()
        if row and row["binding"] == self.binding and row["scope"] in self.scopes:
            state = await self.verify(row)
            if state:
                with self.history.connect() as db:
                    db.execute("UPDATE maintenance_actions SET state=? WHERE id=?", (state, row["id"]))

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception:
                logging.warning("Maintenance verification unavailable")
            await asyncio.sleep(15)

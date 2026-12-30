"""Scheduled, read-only TrueNAS update discovery. Dashboard reads stay local."""

import asyncio
import json
import logging
import time

from clanker_on_call.notifications import Notification

INTERVAL = 6 * 3600
RETRY = 900


class Maintenance:
    def __init__(self, history, nas, reviews=None):
        self.reviews = reviews
        self.history = history
        self.nas = nas
        self.source = f"{nas.host}:{nas.port}"
        with history.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS maintenance (
                source TEXT PRIMARY KEY, attempted REAL, scanned REAL, apps TEXT,
                production TEXT, beta TEXT)""")
            db.execute("INSERT OR IGNORE INTO maintenance(source) VALUES(?)", (self.source,))

    def snapshot(self):
        with self.history.connect() as db:
            row = db.execute("SELECT attempted,scanned,apps FROM maintenance WHERE source=?",
                             (self.source,)).fetchone()
        scanned = row["scanned"]
        failed = row["attempted"] != scanned
        return {"enabled": True, "scanned": scanned, "failed": failed,
                "stale": bool(scanned and time.time() - scanned > INTERVAL + 120),
                "apps": json.loads(row["apps"] or "[]")}

    def discover(self):
        result = self.nas.updates()
        if "error" in result:
            raise RuntimeError("Inventory unavailable")
        apps = []
        for row in sorted(result["apps"], key=lambda item: item["name"]):
            app = {key: row.get(key) for key in (
                "name", "human_version", "version", "latest_version", "upgrade_available",
                "image_updates_available", "custom_app", "state",
            )}
            apps.append(app)
        return apps

    async def scan(self):
        try:
            async with asyncio.timeout(15):
                apps = await asyncio.to_thread(self.discover)
        except Exception as error:
            logging.warning("TrueNAS update discovery failed (%s)", type(error).__name__)
            with self.history.connect() as db:
                db.execute("UPDATE maintenance SET attempted=? WHERE source=?", (time.time(), self.source))
            return False
        previews = [app for app in apps if app["upgrade_available"] and not app["custom_app"]]
        try:
            async with asyncio.timeout(45):
                for app in previews[:20]:
                    preview = await asyncio.to_thread(self.nas.upgrade_preview, app["name"])
                    if "error" not in preview and preview.get("upgrade_version") == app["latest_version"]:
                        for key in ("upgrade_human_version", "changelog", "changelog_truncated"):
                            app[key] = preview.get(key)
        except Exception as error:
            logging.warning("TrueNAS update previews incomplete (%s)", type(error).__name__)
        if self.reviews:
            try:
                async with asyncio.timeout(90):
                    await self.reviews.enrich(apps)
            except Exception as error:
                logging.warning("Release review incomplete (%s)", type(error).__name__)
        now = time.time()
        with self.history.connect() as db:
            db.execute("UPDATE maintenance SET attempted=?,scanned=?,apps=? WHERE source=?",
                       (now, now, json.dumps(apps), self.source))
        logging.info("TrueNAS update discovery found %d applications", len(apps))
        return True

    async def notify(self, provider, origin, beta):
        channel = "beta" if beta else "production"
        with self.history.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"SELECT apps,{channel} FROM maintenance WHERE source=?", (self.source,)).fetchone()
            previous = json.loads(row[channel] or "{}")
            apps = json.loads(row["apps"] or "[]")
            current = {a["name"]: [a["version"], a["latest_version"], a["upgrade_available"],
                                    a["image_updates_available"]] for a in apps}
            changed = [a for a in apps if previous.get(a["name"]) != current[a["name"]]]
            # Reserve before delivery, just like deployment notices.
            db.execute(f"UPDATE maintenance SET {channel}=? WHERE source=?", (json.dumps(current), self.source))
        if not changed:
            return
        lines = []
        for app in changed[:12]:
            target = app.get("upgrade_human_version") or app["latest_version"] or "catalog update"
            kinds = []
            if app["upgrade_available"]:
                kinds.append(f"catalog → {target[:60]}")
            if app["image_updates_available"]:
                kinds.append("image update")
            line = f"{app['name'][:64]} · {', '.join(kinds)}"
            release = app.get("release", {})
            if release.get("prerelease"):
                line += " · Pre-release"
            if release.get("truncated"):
                line += " · Partial notes"
            if review := app.get("assessment"):
                line += f" · Urgency {review['urgency']} · Risk {review['deployment_risk']} — {review['summary'][:100]}"
            lines.append(line[:235])
        if len(changed) > 12:
            lines.append(f"Plus {len(changed) - 12} more")
        await provider.send(Notification(
            "TrueNAS app updates available", "\n".join(lines),
            f"{origin}/maintenance" if origin else None, "Review updates",
        ))

    async def run(self, provider, origin, beta):
        while True:
            delay = RETRY
            try:
                if await self.scan():
                    delay = INTERVAL
                    if provider:
                        await self.notify(provider, origin, beta)
            except Exception as error:
                logging.warning("Maintenance cycle incomplete (%s)", type(error).__name__)
            await asyncio.sleep(delay)

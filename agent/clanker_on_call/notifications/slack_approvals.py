"""Scheduled and manual maintenance requests on a private Slack channel over outbound Socket Mode."""

import asyncio
import json
import logging
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
from websockets.asyncio.client import connect

from clanker_on_call.config import SettingError, get_setting
from clanker_on_call.notifications.maintenance_watch import MaintenanceWatch

LABELS = {
    "security": "Ubuntu security updates",
    "all": "All Ubuntu updates",
    "reboot": "Ubuntu reboot",
    "jellyfin": "Jellyfin upgrade",
    "redeploy": "Jellyfin redeploy",
}


def configured(actions, *, beta, muted):
    if muted:
        return None
    prefix = "BETA_" if beta else ""
    enabled = get_setting(prefix + "CLANKER_SLACK_APPROVALS", "false").lower()
    if enabled == "false":
        return None
    if enabled != "true":
        raise SettingError("Slack approval setting must be true or false")
    settings = [get_setting(prefix + "SLACK_APPROVAL_" + key) for key in
                ("TEAM_ID", "APP_ID", "CHANNEL_ID", "USER_ID", "BOT_TOKEN", "APP_TOKEN")]
    for value, pattern in zip(settings, ("T", "A", "[CG]", "[UW]", "xoxb-", "xapp-")):
        if not re.fullmatch(pattern + r"[A-Za-z0-9_-]+", value):
            raise SettingError("Check Slack approval IDs and token types")
    return SlackApprovals(actions, "Beta" if beta else "Production", *settings)


def plain(text):
    return {"type": "plain_text", "text": text, "emoji": False}


def section(text):
    return {"type": "section", "text": plain(text)}


def summary(plan):
    scope = plan["scope"]
    if scope == "reboot":
        return "High impact · All guest services will be interrupted."
    if scope == "redeploy":
        return (f'Recreate Jellyfin {plan["installed"]} · Incident {plan["incident"]}\n'
                "Service interruption · Check DVR recordings manually. Playback will be rechecked.")
    if scope == "jellyfin":
        return (f'{plan["installed"]} → {plan["available"]}\n'
                "Service interruption · Check DVR recordings manually. Playback will be rechecked.")
    packages = plan["packages"]
    new = sum(pkg["current"] is None for pkg in packages)
    security = sum(pkg["security"] for pkg in packages)
    lines = [f"{len(packages) - new} upgrades · {new} new installations · {security} security packages"]
    if scope == "security" and security < len(packages):
        lines.append(f"{len(packages) - security} dependencies outside security pockets")
    if any(re.search(r"(^linux-image|dkms|nvidia-driver)", pkg["name"]) for pkg in packages):
        lines.append("High impact · Includes kernel or driver changes.")
    else:
        lines.append("Moderate impact · Services may restart.")
    lines.append("Reboot already pending · Separate approval required." if plan["reboot_required"]
                 else "Reboot requires separate approval.")
    return "\n".join(lines)


def review_blocks(plan):
    blocks = [section(summary(plan))]
    chunk = ""
    for pkg in plan.get("packages", []):
        label = "Security" if pkg["security"] else ("Dependency" if plan["scope"] == "security" else "Other")
        line = f'{pkg["name"]} · {pkg["current"] or "New"} → {pkg["target"]} · {label}'
        if len(chunk) + len(line) > 2700:
            blocks.append(section(chunk.rstrip()))
            chunk = ""
        chunk += line + "\n"
    if chunk:
        blocks.append(section(chunk.rstrip()))
    if len(json.dumps(blocks).encode()) > 30000:
        raise ValueError("Review large plans in the dashboard")
    return blocks


class SlackApprovals:
    def __init__(self, actions, environment, team, app, channel, user, bot_token, app_token):
        self.actions = actions
        self.environment, self.team, self.app, self.channel, self.user = environment, team, app, channel, user
        self._bot, self._app = bot_token, app_token
        self.online = False
        if actions is None:
            return
        self.destination = "/".join((environment, team, app, channel, user, actions.binding))
        self.watch = MaintenanceWatch(self)

    async def api(self, method, **payload):
        token = self._app if method == "apps.connections.open" else self._bot
        async with httpx2.AsyncClient(trust_env=False, timeout=5, follow_redirects=False) as client:
            response = await client.post("https://slack.com/api/" + method, json=payload,
                                         headers={"Authorization": "Bearer " + token})
            response.raise_for_status()
            data = response.json()
        if data.get("ok") is not True:
            raise ValueError("Slack API rejected request")
        return data

    def message_ts(self, result):
        if result["channel"] != self.channel or not re.fullmatch(r"[0-9]+\.[0-9]+", result["ts"]):
            raise ValueError
        return result["ts"]

    def prepare_notice(self, plan, notice):
        try:
            review_blocks(plan)
        except ValueError:
            title = f'{self.environment} · {LABELS[plan["scope"]]} available'
            return {"channel": self.channel, "text": title,
                    "blocks": [{"type": "header", "text": plain(title)}, section(summary(plan)),
                               section("This plan is too large for Slack. Review it in Maintenance.")]}, None
        preview = self.actions.store_preview("scheduler/" + notice, plan)
        row = dict(id=preview["id"], scope=plan["scope"], plan=json.dumps(plan))
        return self.message(row, "preview"), row["id"]

    def message(self, row, state):
        plan = json.loads(row["plan"])
        title = f'{self.environment} · {LABELS[row["scope"]]} · {row["id"][:8]}'
        blocks = [{"type": "header", "text": plain(title)}, section(summary(plan))]
        if state == "preview":
            buttons = []
            for action, label in (("review", "Review plan"), ("approve", "Approve"), ("reject", "Reject")):
                button = dict(type="button", text=plain(label), action_id="maintenance_" + action, value=row["id"])
                if action == "approve":
                    button.update(style="primary", confirm={"title": plain("Approve maintenance?"),
                        "text": plain(f"Run {title}? Only approve after reviewing the exact plan."),
                        "confirm": plain("Approve"), "deny": plain("Cancel")})
                elif action == "reject":
                    button["style"] = "danger"
                buttons.append(button)
            blocks.append({"type": "actions", "elements": buttons})
        else:
            blocks.append(section("Status · " + state))
        return {"channel": self.channel, "text": title + " · " + state, "blocks": blocks}

    async def send(self, actor, key):
        if self.actions is None or not self.online:
            raise ValueError
        with self.actions.history.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT * FROM maintenance_actions WHERE id=? AND binding=? AND actor=?
                AND state='preview' AND created>?""", (key, self.actions.binding, actor, time.time()-300)).fetchone()
            if not row or row["scope"] not in self.actions.scopes:
                raise ValueError
            review_blocks(json.loads(row["plan"]))
            db.execute("INSERT INTO slack_decisions(id,destination) VALUES(?,?)", (key, self.destination))
        result = await self.api("chat.postMessage", **self.message(row, "preview"))
        ts = self.message_ts(result)
        with self.actions.history.connect() as db:
            db.execute("UPDATE slack_decisions SET ts=?,displayed='pending' WHERE id=?", (ts, key))

    async def handle(self, payload):
        if (self.actions is None or payload.get("type") != "block_actions" or payload.get("api_app_id") != self.app
                or payload["team"]["id"] != self.team or payload["user"]["id"] != self.user
                or payload["channel"]["id"] != self.channel or len(payload["actions"]) != 1):
            return
        action = payload["actions"][0]
        key = str(UUID(action["value"]))
        with self.actions.history.connect() as db:
            row = db.execute("""SELECT a.* FROM maintenance_actions a JOIN slack_decisions s USING(id)
                WHERE a.id=? AND s.destination=? AND s.ts=? AND a.state='preview' AND s.displayed IN ('pending','preview')""",
                (key, self.destination, payload["message"]["ts"])).fetchone()
        if not row or row["scope"] not in self.actions.scopes:
            return
        if action["action_id"] == "maintenance_review":
            await self.api("views.open", trigger_id=payload["trigger_id"], view={
                "type": "modal", "title": plain("Maintenance plan"), "close": plain("Close"),
                "blocks": [section(f'{self.environment} · {LABELS[row["scope"]]} · {key[:8]}'),
                           *review_blocks(json.loads(row["plan"]))]})
        elif action["action_id"] in ("maintenance_approve", "maintenance_reject"):
            await self.actions.decide(row["actor"], key, action["action_id"] == "maintenance_approve",
                                      slack_user=self.user, slack_destination=self.destination, slack_ts=payload["message"]["ts"])

    async def sync(self):
        now = time.time()
        with self.actions.history.connect() as db:
            rows = db.execute("""SELECT a.*,s.ts,s.displayed FROM maintenance_actions a
                JOIN slack_decisions s USING(id) WHERE destination=? AND s.ts IS NOT NULL
                AND next_attempt<=? AND s.displayed!=CASE WHEN a.state='preview' THEN 'pending' ELSE a.state END
                AND s.rowid=(SELECT max(d.rowid) FROM slack_decisions d
                    WHERE d.destination=s.destination AND d.ts=s.ts)
                LIMIT 5""", (self.destination, now)).fetchall()
        for row in rows:
            state = row["state"]
            with self.actions.history.connect() as db:
                db.execute("UPDATE slack_decisions SET next_attempt=? WHERE id=?", (now+30, row["id"]))
            await self.api("chat.update", ts=row["ts"], **self.message(row, state))
            with self.actions.history.connect() as db:
                db.execute("UPDATE slack_decisions SET displayed=?,next_attempt=? WHERE id=?",
                           ("pending" if state == "preview" else state, 0, row["id"]))

    async def refresh(self):
        while True:
            try:
                await self.sync()
            except Exception:
                logging.warning("Slack maintenance status refresh unavailable")
            await asyncio.sleep(5)

    async def dispatch(self, payload):
        try:
            await self.handle(payload)
        except Exception:
            logging.warning("Slack maintenance interaction unavailable or already decided")

    async def run(self):
        active = set()
        async with asyncio.TaskGroup() as tasks:
            if self.actions is not None:
                tasks.create_task(self.refresh())
                tasks.create_task(self.watch.run())
            mode = "connection only" if self.actions is None else "maintenance configured"
            logging.info("Connecting Slack approvals · %s · %s", self.environment, mode)
            while True:
                try:
                    identity = await self.api("auth.test")
                    if identity.get("team_id") != self.team or not identity.get("bot_id"):
                        raise ValueError
                    result = await self.api("apps.connections.open")
                    origin = urlsplit(result["url"])
                    if origin.scheme != "wss" or not (origin.hostname or "").endswith(".slack.com"):
                        raise ValueError
                    async with connect(result["url"], proxy=None, max_size=256000, open_timeout=10) as socket:
                        async for raw in socket:
                            event = json.loads(raw)
                            if event["type"] == "hello":
                                if event.get("connection_info", {}).get("app_id") != self.app:
                                    raise ValueError
                                self.online = True
                                if self.actions:
                                    self.actions.request_scan()
                                logging.info("Slack approvals connected · %s · %s", self.environment, mode)
                            elif event["type"] == "disconnect":
                                break
                            elif self.online and "envelope_id" in event:
                                await socket.send(json.dumps({"envelope_id": event["envelope_id"]}))
                                if self.actions is not None and event["type"] == "interactive" and len(active) < 8:
                                    task = tasks.create_task(self.dispatch(event["payload"]))
                                    active.add(task)
                                    task.add_done_callback(active.discard)
                except Exception:
                    logging.warning("Slack approval connection unavailable. Retrying.")
                finally:
                    self.online = False
                await asyncio.sleep(10)

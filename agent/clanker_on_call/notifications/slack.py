"""One-way delivery to the channel bound to a Slack incoming webhook."""

import asyncio
import re
from html import escape

import httpx2 as httpx

from clanker_on_call.config import SettingError
from clanker_on_call.notifications import DeliveryError, Notification


class SlackWebhook:
    def __init__(self, url: str):
        if not re.fullmatch(r"https://hooks\.slack\.com/services/[\w-]+/[\w-]+/[\w-]+", url, re.ASCII):
            raise SettingError("Expected a valid Slack incoming webhook URL for the selected channel.")
        self._url = url

    async def send(self, notification: Notification) -> None:
        blocks = [{"type": "header", "text": {"type": "plain_text", "text": notification.title}}]
        parts = re.split(r"(?m)^(Findings|Recommended action|Assessment)$", notification.body)
        for index, part in enumerate(parts):
            if not part.strip():
                continue
            kind = "header" if index % 2 else "section"
            blocks.append({"type": kind, "text": {"type": "plain_text", "text": part.strip()}})
        payload = {
            "text": escape(f"{notification.title}\n{notification.body}", quote=False),
            "mrkdwn": False,
            "unfurl_links": False,
            "unfurl_media": False,
            "blocks": blocks,
        }
        if notification.release_url:
            blocks.append({"type": "section", "text": {
                "type": "mrkdwn", "text": f"<{notification.release_url}|View release notes>"}})
        if notification.url:
            payload["blocks"].append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"<{notification.url}|{notification.link_label}>"},
            })
        try:
            async with asyncio.timeout(10), httpx.AsyncClient(
                timeout=5, follow_redirects=False, trust_env=False
            ) as client:
                response = await client.post(self._url, json=payload)
        except (TimeoutError, httpx.HTTPError):
            raise DeliveryError("Slack delivery unconfirmed. Check the channel before retrying.") from None
        if response.status_code != 200 or response.text.strip() != "ok":
            raise DeliveryError(f"Slack delivery unconfirmed (HTTP {response.status_code}).")

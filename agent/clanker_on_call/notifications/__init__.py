"""Application-owned delivery. Providers receive only the approved message."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Notification:
    title: str
    body: str
    url: str | None = None
    link_label: str = "View incident"
    release_url: str | None = None


class DeliveryError(Exception):
    """Safe delivery failure without secrets or provider response bodies."""


class NotificationProvider(Protocol):
    async def send(self, notification: Notification) -> None:
        """Attempt delivery once. Raise DeliveryError if acceptance is unconfirmed."""
        ...


async def send_test(provider: NotificationProvider) -> None:
    await provider.send(Notification(
        title="Clanker on Call · Test notification",
        body="First Watch is checking notification delivery. No incident or action required.",
    ))

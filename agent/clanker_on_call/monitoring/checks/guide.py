"""Check that TV guide data reaches far enough ahead."""

from datetime import datetime, timezone


class GuideCheck:
    """Works with any source that has guide_ends(channels).

    That maps each channel number to when its listings end, or None if it has none.
    """

    def __init__(self, name, source, channels, min_days):
        self.name = name
        self.source = source
        self.channels = channels
        self.min_days = min_days

    def check(self):
        now = datetime.now(timezone.utc)
        days = {
            channel: max((end - now).total_seconds() / 86400, 0) if end else 0.0
            for channel, end in self.source.guide_ends(self.channels).items()
        }
        healthy = all(left >= self.min_days for left in days.values())
        shortest = min(days.values(), default=0) * 24
        return healthy, f"{shortest:.2f} h minimum · {self.min_days * 24:g} h target · {len(days)} channels"

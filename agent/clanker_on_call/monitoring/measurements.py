"""Typed check measurements with units and optional targets.

Checks produce measurements alongside their display summary. History, recurrence
and notifications compare these values instead of parsing the summary text.
"""

from dataclasses import asdict, dataclass
import math
import re
from typing import Literal

# Service-reported states that classify a reading. A closed vocabulary, never free text.
CONDITIONS = frozenset({"Healthy", "Degraded", "Unhealthy"})

KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
UNIT = re.compile(r"[A-Za-z%/]{1,8}")
MAX_MEASUREMENTS = 8

LABELS = {
    "guide_horizon": "guide horizon",
    "channels": "channels",
    "latency": "response time",
    "tuners": "tuners",
    "cert_days": "certificate validity",
    "pool_used": "fullest pool",
    "edge_connections": "edge connections",
    "percent_blocked": "queries blocked",
    "list_domains": "blocklist domains",
    "gravity_age": "blocklist age",
    "disk_used": "fullest disk",
    "memory_available": "memory available",
    "load_per_cpu": "load per CPU",
    "uptime": "uptime",
}


def _number(value, field: str) -> float:
    """Accept ints and floats, but never bools, strings or non-finite values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Measurement {field} must be a finite number")
    return float(value)


@dataclass(frozen=True)
class Measurement:
    key: str
    value: float
    unit: str
    target: float | None = None
    # "min" means value >= target is healthy. "max" means value <= target is healthy.
    direction: Literal["min", "max"] | None = None

    def __post_init__(self):
        # Frozen dataclasses need object.__setattr__ to normalize fields.
        if not isinstance(self.key, str) or not KEY.fullmatch(self.key):
            raise ValueError("Invalid measurement key")
        if not isinstance(self.unit, str) or not UNIT.fullmatch(self.unit):
            raise ValueError("Invalid measurement unit")
        object.__setattr__(self, "value", _number(self.value, "value"))
        if self.target is not None:
            object.__setattr__(self, "target", _number(self.target, "target"))
        if self.direction not in (None, "min", "max"):
            raise ValueError("Invalid measurement direction")
        if self.direction is not None and self.target is None:
            raise ValueError("A measurement direction needs a target")

    def meets_target(self) -> bool | None:
        """None when the measurement has no target to compare against."""
        if self.target is None or self.direction is None:
            return None
        if self.direction == "min":
            return self.value >= self.target
        return self.value <= self.target

    def comparable(self, other: "Measurement") -> bool:
        """Only compare readings of the same quantity against the same target."""
        return (self.key, self.unit, self.target) == (other.key, other.unit, other.target)

    def label(self) -> str:
        return LABELS.get(self.key, self.key.replace("_", " "))


def encode(measurements: tuple[Measurement, ...]) -> list[dict]:
    """Serialize for the snapshot JSON and incident_events.measurements."""
    return [asdict(m) for m in measurements[:MAX_MEASUREMENTS]]


def decode(raw) -> tuple[Measurement, ...]:
    """Rebuild measurements from stored JSON. Malformed history yields nothing, never an error."""
    if not isinstance(raw, list) or len(raw) > MAX_MEASUREMENTS:
        return ()
    decoded = []
    for item in raw:
        if not isinstance(item, dict):
            return ()
        try:
            decoded.append(Measurement(**item))
        except (TypeError, ValueError):
            return ()
    return tuple(decoded)


def _amount(measurement: Measurement, value: float) -> str:
    number = f"{round(value, 2):g}"
    if measurement.unit == "count":
        return number
    return f"{number} {measurement.unit}"


def describe(measurements: tuple[Measurement, ...]) -> str:
    """Render application-produced numbers. Contains no text from the service."""
    parts = []
    for m in measurements:
        text = f"{m.label().capitalize()} {_amount(m, m.value)}"
        if m.target is not None:
            if m.direction == "min":
                symbol = "≥ "
            elif m.direction == "max":
                symbol = "≤ "
            else:
                symbol = ""
            text += f" (target {symbol}{_amount(m, m.target)})"
        parts.append(text)
    return " · ".join(parts)


# Rows written before v0.7.0 only carry display text. Remove these patterns once
# CLANKER_HISTORY_DAYS has elapsed after deploying typed measurements.
LEGACY_GUIDE = re.compile(
    r"([0-9]{1,6}\.\d{2}) h minimum · ([0-9]{1,6}(?:\.\d{1,6})?) h target · (\d{1,5}) channels")
LEGACY_LATENCY = re.compile(
    r"(?:Healthy|Unhealthy|Degraded|\d+ tuners reported) · (\d{1,8}(?:\.\d{1,6})?) ms")


def from_legacy_detail(detail) -> tuple[Measurement, ...]:
    """Recover measurements from the fixed summaries older versions stored."""
    detail = str(detail)
    if match := LEGACY_GUIDE.fullmatch(detail):
        hours, target, channels = match.groups()
        return (Measurement("guide_horizon", float(hours), "h", float(target), "min"),
                Measurement("channels", int(channels), "count"))
    if match := LEGACY_LATENCY.fullmatch(detail):
        return (Measurement("latency", float(match[1]), "ms"),)
    return ()


def condition_from(sample: dict) -> str | None:
    """Return a stored condition only if it is in the vocabulary. UNKNOWN samples carry none."""
    if sample.get("status") == "unknown":
        return None
    value = sample.get("condition")
    if value in CONDITIONS:
        return value
    return None


def from_sample(sample: dict) -> tuple[Measurement, ...]:
    """Prefer typed measurements and fall back to legacy text. UNKNOWN samples carry none."""
    if sample.get("status") == "unknown":
        return ()
    if "measurements" in sample:
        return decode(sample["measurements"])
    return from_legacy_detail(sample.get("detail"))

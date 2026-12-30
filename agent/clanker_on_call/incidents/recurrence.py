"""Bound historical evidence to lifecycle data and known action names."""

from collections import Counter
from datetime import timedelta
import json
import logging
import re
from statistics import median
import sqlite3

from .store import codec

GUIDE = re.compile(r"([0-9]{1,6}\.\d{2}) h minimum · ([0-9]{1,6}(?:\.\d{1,6})?) h target · (\d{1,5}) channels")
ACTIONS = {
    "refresh_jellyfin_guide": "Jellyfin guide refresh",
    "redeploy_jellyfin": "Jellyfin redeploy",
    "start_truenas_vm": "TrueNAS VM start",
}


def recurrence(db, identifier):
    """Anchor to first detection so reopening a historical page cannot see future events."""
    try:
        row = db.execute("SELECT payload FROM check_incidents WHERE id=?", (identifier,)).fetchone()
        if not row:
            return None
        current = codec.validate_json(row["payload"])
        if not current.opening_reason:
            return None
        anchor = current.first_detected_at
        since = anchor - timedelta(days=14)
        rows = db.execute("""
            SELECT c.payload, v.action, v.outcome
            FROM check_incidents c LEFT JOIN verification v ON v.incident=c.id
            WHERE c.name=? AND c.resolved>=? AND c.resolved<=? AND c.id<>?
            ORDER BY c.resolved DESC LIMIT 100
        """, (current.check, since.timestamp(), anchor.timestamp(), identifier))
        prior = []
        previous = anchor
        daily = 1
        for row in rows:
            item = codec.validate_json(row["payload"])
            if (item.opening_reason != current.opening_reason or not item.resolved_at
                    or not since <= item.first_detected_at < item.resolved_at <= anchor):
                continue
            gap = previous - item.first_detected_at
            if daily == len(prior) + 1 and timedelta(hours=23) <= gap <= timedelta(hours=25):
                daily += 1
            previous = item.first_detected_at
            prior.append({
                "id": str(item.id),
                "detected": previous.isoformat(timespec="seconds"),
                "minutes": round((item.resolved_at - previous).total_seconds() / 60),
                "action": ACTIONS.get(row["action"]),
                "outcome": row["outcome"] if row["outcome"] in ("accepted", "rejected", "unconfirmed") else None,
            })
            if len(prior) == 7:
                break
        baseline = baseline_for(db, current)
        if prior or baseline:
            return {"baseline": baseline, "reason": current.opening_reason.value, "detected": anchor.isoformat(timespec="seconds"),
                    "daily_streak": daily if daily >= 3 else 0, "prior": prior}
    except (ValueError, sqlite3.Error, OverflowError):
        logging.warning("Incident recurrence unavailable")
    return None


def with_history(summary, history):
    if not history:
        return summary
    lines = [f"Prior resolved incidents, same check and opening reason ({history['reason']}), "
             f"last 14 days, newest 7 at most. Current detection {history['detected']}."]
    if history["baseline"]:
        lines.append(history["baseline"])
    if history["daily_streak"]:
        lines.append(f"Possible daily pattern: {history['daily_streak']} detections 23-25 hours apart.")
    for item in history["prior"]:
        action = item["action"]
        change = f"{action} request {item['outcome'] or 'unknown'}" if action else "no recorded action"
        lines.append(f"{item['detected']} resolved after ~{item['minutes']} min, {change}.")
    suffix = "\n" + "\n".join(lines)
    while len(summary) + len(suffix) > 2048 and lines:
        lines.pop()
        suffix = "\n" + "\n".join(lines)
    return summary + suffix if lines else summary


LATENCY = re.compile(r"(?:Healthy|Unhealthy|Degraded|\d+ tuners reported) · (\d{1,8}(?:\.\d{1,6})?) ms")


def measurement(sample):
    """Only compare like measurements. Never forward arbitrary historical text."""
    if sample["status"] == "unknown":
        return None
    detail = str(sample.get("detail"))
    if match := GUIDE.fullmatch(detail):
        hours, target, channels = match.groups()
        return float(hours), "h", f"target {target} h, {channels} channels"
    if match := LATENCY.fullmatch(detail):
        return float(match[1]), "ms", "response time"
    return None


def nearby(db, check, at, window):
    row = db.execute("""
        SELECT s.checks FROM snapshots s INDEXED BY snapshot_time
        CROSS JOIN check_samples c ON c.snapshot=s.id
        WHERE s.at BETWEEN ? AND ? AND c.name=?
        ORDER BY abs(s.at-?), s.id DESC LIMIT 1
    """, (at - window, at + window, check, at)).fetchone()
    if row:
        samples = json.loads(row["checks"])
        if isinstance(samples, list):
            return next((s for s in samples if isinstance(s, dict) and s.get("name") == check
                         and s.get("status") in ("ok", "failing", "unknown")), None)


def baseline_for(db, current):
    """One nearby poll per UTC day, including days without an incident."""
    start = current.first_detected_at.timestamp()
    initial = nearby(db, current.check, start, 0.001)
    if not initial:
        return None
    prior = [sample for day in range(1, 15)
             if (sample := nearby(db, current.check, start - day * 86400, 1800))]
    if len(prior) < 3:
        return None
    counts = Counter(s["status"] for s in prior)
    text = (f"First sample: {initial['status']}. Nearest polls within 30 min of this UTC time "
            f"on {len(prior)} of 14 prior days: {counts['ok']} healthy, "
            f"{counts['failing']} failing, {counts['unknown']} unknown.")
    metric = measurement(initial)
    if metric:
        value, unit, label = metric
        values = [m[0] for sample in prior if (m := measurement(sample)) and m[1:] == metric[1:]]
        if len(values) >= 3:
            low, high = min(values), max(values)
            position = "within" if low <= value <= high else "outside"
            text += (f" First reading {value:g} {unit} ({label}) was {position} the observed "
                     f"range of {low:g}–{high:g} {unit} across {len(values)} comparable days "
                     f"(median {median(values):g} {unit}).")
    return text

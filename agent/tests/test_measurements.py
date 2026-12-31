import asyncio
from collections.abc import Callable
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from clanker_on_call.history import History
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.monitoring.checks.guide import GuideCheck
from clanker_on_call.monitoring.checks.health import HdHomerunProbe, JellyfinProbe
from clanker_on_call.monitoring.checks.runner import Reading, Status, run_check
from clanker_on_call.monitoring.measurements import (
    Measurement, decode, describe, encode, from_legacy_detail, from_sample,
)
from clanker_on_call.notifications.incidents import deliver_pending

DAY = 86400
START = 1700000000


# Contract

@pytest.mark.parametrize("fields", [
    dict(key="latency", value=True, unit="ms"),
    dict(key="latency", value=math.nan, unit="ms"),
    dict(key="latency", value=math.inf, unit="ms"),
    dict(key="latency", value="12", unit="ms"),
    dict(key="Latency", value=1, unit="ms"),
    dict(key="latency; drop", value=1, unit="ms"),
    dict(key="latency", value=1, unit="m s"),
    dict(key="latency", value=1, unit="ms", direction="min"),
    dict(key="latency", value=1, unit="ms", target=5, direction="above"),
    dict(key="latency", value=1, unit="ms", target=False),
])
def test_invalid_measurements_are_rejected(fields):
    with pytest.raises(ValueError):
        Measurement(**fields)


def test_integers_normalize_and_targets_compare():
    tuners = Measurement("tuners", 2, "count", target=1, direction="min")
    assert tuners.value == 2.0 and isinstance(tuners.value, float)
    assert tuners.meets_target() is True
    assert Measurement("latency", 900, "ms", target=500, direction="max").meets_target() is False
    assert Measurement("latency", 900, "ms", target=500).meets_target() is None
    assert Measurement("latency", 900, "ms").meets_target() is None


def test_only_same_quantity_and_target_are_comparable():
    horizon = Measurement("guide_horizon", 20, "h", 24, "min")
    assert horizon.comparable(Measurement("guide_horizon", 30, "h", 24, "min"))
    assert not horizon.comparable(Measurement("guide_horizon", 30, "h", 12, "min"))
    assert not horizon.comparable(Measurement("latency", 20, "ms"))


def test_round_trip_and_malformed_history():
    original = (Measurement("guide_horizon", 3.5, "h", 96, "min"), Measurement("channels", 12, "count"))
    assert decode(json.loads(json.dumps(encode(original)))) == original
    valid = encode(original[:1])[0]
    for raw in (None, "text", {}, [1], [{**valid, "extra": 1}], [{**valid, "value": "1"}],
                [valid] * 9, [valid, {"key": "x"}]):
        assert decode(raw) == ()


def test_describe_uses_only_application_numbers():
    text = describe((Measurement("guide_horizon", 3.204, "h", 96, "min"),
                     Measurement("channels", 12, "count"),
                     Measurement("latency", 41.5, "ms", 500, "max")))
    assert text == "Guide horizon 3.2 h (target ≥ 96 h) · Channels 12 · Response time 41.5 ms (target ≤ 500 ms)"


def test_legacy_details_and_sample_precedence():
    assert from_legacy_detail("3.20 h minimum · 96 h target · 12 channels") == (
        Measurement("guide_horizon", 3.2, "h", 96, "min"), Measurement("channels", 12, "count"))
    assert from_legacy_detail("2 tuners reported · 8.5 ms") == (Measurement("latency", 8.5, "ms"),)
    assert from_legacy_detail("private · 99 ms") == ()
    typed = encode((Measurement("latency", 5, "ms"),))
    # Typed data wins over a matching legacy summary, and malformed typed data never falls back.
    assert from_sample({"status": "ok", "detail": "Healthy · 99 ms", "measurements": typed})[0].value == 5
    assert from_sample({"status": "ok", "detail": "Healthy · 99 ms", "measurements": "bad"}) == ()
    assert from_sample({"status": "unknown", "detail": "Healthy · 99 ms", "measurements": typed}) == ()
    assert from_sample({"status": "failing", "detail": "Degraded · 99 ms"})[0].value == 99


# Checks

class Fixed:
    name = "fixed"

    def __init__(self, outcome: Callable[[], Reading | tuple[bool, str]]):
        self.outcome = outcome

    def check(self) -> Reading | tuple[bool, str]:
        return self.outcome()


def test_run_check_accepts_readings_and_legacy_tuples():
    latency = Measurement("latency", 5, "ms")
    result = run_check(Fixed(lambda: Reading(False, "slow", (latency,))))
    assert (result.status, result.summary, result.measurements) == (Status.FAILING, "slow", (latency,))
    legacy = run_check(Fixed(lambda: (True, "fine")))
    assert (legacy.status, legacy.measurements) == (Status.OK, ())


def test_invalid_measurement_makes_the_check_unknown():
    result = run_check(Fixed(lambda: Reading(True, "ok", (Measurement("latency", math.nan, "ms"),))))
    assert result.status is Status.UNKNOWN and result.measurements == ()


class Service:
    def probe_health(self):
        return {"healthy": True, "body": "Healthy", "duration_ms": 12.5, "tuner_count": 2}

    def guide_ends(self, channels):
        now = datetime.now(timezone.utc)
        return {channel: now + timedelta(hours=hours) for channel, hours in zip(channels, (30, 60.5))}


def test_probes_keep_summaries_and_add_measurements():
    jellyfin = run_check(JellyfinProbe(Service()))
    assert jellyfin.summary == "Healthy · 12.5 ms"
    assert jellyfin.measurements == (Measurement("latency", 12.5, "ms"),)

    tuner = run_check(HdHomerunProbe(Service()))
    assert tuner.summary == "2 tuners reported · 12.5 ms"
    assert tuner.measurements[0] == Measurement("latency", 12.5, "ms")
    assert tuner.measurements[1].meets_target() is True

    guide = run_check(GuideCheck("jellyfin-guide", Service(), ["2.1", "4.1"], 2))
    horizon, channels = guide.measurements
    assert guide.status is Status.FAILING
    assert guide.summary.endswith(" h minimum · 48 h target · 2 channels")
    assert (horizon.key, horizon.unit, horizon.target, horizon.direction) == ("guide_horizon", "h", 48, "min")
    assert 29.9 < horizon.value <= 30 and horizon.meets_target() is False
    assert channels == Measurement("channels", 2, "count")


# Storage, recurrence and notifications

def record(history, at, status, detail, measurements=None, check="jellyfin", condition=None):
    sample = {"name": check, "status": status, "detail": detail}
    if measurements is not None:
        sample["measurements"] = encode(measurements)
    if condition is not None:
        sample["condition"] = condition
    with patch("time.time", return_value=at):
        history.record([sample], "", policies={check: resolve_policy("high")}, notify=True)


def test_existing_database_gains_measurement_column(tmp_path):
    with sqlite3.connect(tmp_path / "clanker.sqlite3") as db:
        db.execute("""CREATE TABLE incident_events (id INTEGER PRIMARY KEY, incident TEXT NOT NULL,
                      at REAL NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL, priority TEXT)""")
        db.execute("INSERT INTO incident_events(incident,at,event,detail) VALUES('x',1,'open · failing','old')")
    History(tmp_path)
    History(tmp_path)  # Repeating the migration is harmless.
    with sqlite3.connect(tmp_path / "clanker.sqlite3") as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(incident_events)")]
        assert columns.count("measurements") == 1 and columns.count("condition") == 1
        assert db.execute("SELECT detail, measurements FROM incident_events").fetchone() == ("old", None)


def test_unknown_samples_store_no_measurements(tmp_path):
    history = History(tmp_path)
    record(history, START, "unknown", "Check unavailable", (Measurement("latency", 1, "ms"),))
    with history.connect() as db:
        stored = db.execute("SELECT measurements FROM incident_events").fetchone()[0]
    assert stored is None


def test_recurrence_compares_typed_with_legacy_history(tmp_path):
    history = History(tmp_path)
    # Three days before the upgrade stored only text. The incident day stores typed values.
    for day, ms in enumerate((10, 20, 30)):
        record(history, START + day * DAY, "ok", f"Healthy · {ms} ms")
    for minute in range(3):
        record(history, START + 3 * DAY + minute * 60, "failing", "Degraded · 80 ms",
               (Measurement("latency", 80, "ms"),))
    baseline = history.recurrence(history.incidents()[0]["id"])["baseline"]
    assert "First reading 80 ms (response time) was outside the observed range of 10–30 ms" in baseline


def test_recurrence_ignores_readings_against_another_target(tmp_path):
    history = History(tmp_path)
    for day, target in enumerate((24, 24, 12, 12)):
        horizon = Measurement("guide_horizon", 30 + day, "h", target, "min")
        record(history, START + day * DAY, "ok", "", (horizon,), check="jellyfin-guide")
    for minute in range(3):
        horizon = Measurement("guide_horizon", 10, "h", 24, "min")
        record(history, START + 4 * DAY + minute * 60, "failing", "", (horizon,), check="jellyfin-guide")
    baseline = history.recurrence(history.incidents()[0]["id"])["baseline"]
    assert "healthy" in baseline and "First reading" not in baseline  # only 2 comparable days


def test_slack_uses_typed_measurements_not_service_text(tmp_path):
    history = History(tmp_path)
    provider = AsyncMock()
    for minute, (status, ms) in enumerate([("failing", 900), ("failing", 950), ("ok", 40), ("ok", 41)]):
        # The detail could carry text from the service. Typed values replace it in Slack.
        record(history, START + minute * 60, status, f"<!channel> {ms}", (Measurement("latency", ms, "ms"),))
        asyncio.run(deliver_pending(history, provider, {"jellyfin"}))
    opened, resolved = [call.args[0] for call in provider.send.await_args_list]
    assert "Response time 950 ms" in opened.body and "<!channel>" not in opened.body
    assert "At opening · Response time 950 ms" in resolved.body
    assert "At recovery · Response time 41 ms" in resolved.body


def test_invalid_condition_makes_the_check_unknown():
    result = run_check(Fixed(lambda: Reading(False, "bad", (), "Melting")))
    assert result.status is Status.UNKNOWN and result.condition is None


class States:
    def __init__(self, body, healthy):
        self.body = body
        self.healthy = healthy

    def probe_health(self):
        return {"healthy": self.healthy, "body": self.body, "duration_ms": 9}


@pytest.mark.parametrize("body, healthy, condition", [
    ("Healthy", True, "Healthy"), ("Degraded", False, "Degraded"),
    ("Unhealthy", False, "Unhealthy"), ("HTTP 503", False, None),
])
def test_jellyfin_reports_its_condition(body, healthy, condition):
    assert run_check(JellyfinProbe(States(body, healthy))).condition == condition


def test_slack_classifies_measurements_with_the_reported_condition(tmp_path):
    history = History(tmp_path)
    provider = AsyncMock()
    steps = [("failing", 900, "Degraded"), ("failing", 950, "Degraded"), ("ok", 40, "Healthy"), ("ok", 41, "Healthy")]
    for minute, (status, ms, condition) in enumerate(steps):
        record(history, START + minute * 60, status, "private", (Measurement("latency", ms, "ms"),),
               condition=condition)
        asyncio.run(deliver_pending(history, provider, {"jellyfin"}))
    opened, resolved = [call.args[0] for call in provider.send.await_args_list]
    assert "Degraded · Response time 950 ms" in opened.body
    assert "At recovery · Healthy · Response time 41 ms" in resolved.body
    assert "private" not in opened.body + resolved.body


def test_conditions_outside_the_vocabulary_are_never_rendered(tmp_path):
    history = History(tmp_path)
    provider = AsyncMock()
    for minute in range(2):
        record(history, START + minute * 60, "failing", "private", (Measurement("latency", 9, "ms"),),
               condition="<!channel>")
        asyncio.run(deliver_pending(history, provider, {"jellyfin"}))
    with history.connect() as db:
        assert db.execute("SELECT count(*) FROM incident_events WHERE condition IS NOT NULL").fetchone()[0] == 0
    body = provider.send.await_args.args[0].body
    assert "Response time 9 ms" in body and "<!channel>" not in body

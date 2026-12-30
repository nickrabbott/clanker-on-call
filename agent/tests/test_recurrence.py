from unittest.mock import patch

from clanker_on_call.history import History
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.incidents.recurrence import with_history

CHECK = "jellyfin-guide"
DAY = 86400
START = 1700000000


def record(history, day, status, seconds=0, hours=21, check=CHECK, target=24):
    detail = f"{hours:.2f} h minimum · {target} h target · 3 channels"
    with patch("time.time", return_value=START + DAY * day + seconds):
        history.record([dict(name=check, status=status, detail=detail)], "",
                       policies={check: resolve_policy("high")})


def episode(history, day, check=CHECK, status="failing"):
    for i, state in enumerate([status] * 3 + ["ok", "ok"]):
        record(history, day, state, i * 60, 30 if state == "ok" else 21, check)
    return next(item["id"] for item in history.incidents() if item["check"] == check)


def test_daily_pattern_and_same_time_healthy_days(tmp_path):
    history = History(tmp_path)
    record(history, 0, "ok", hours=32)
    record(history, 1, "ok", hours=100, target=12)
    record(history, 2, "ok", seconds=1900, hours=70)
    episode(history, 3, "xmltv-file")
    episode(history, 4, status="unknown")
    first = episode(history, 5)
    second = episode(history, 6)
    with history.connect() as db:
        db.execute("INSERT INTO verification VALUES(?,?,?,?,?,?,?,?)",
                   (second, "test", "refresh_jellyfin_guide", "accepted", 1, 2, "private", "recovered"))
    current = episode(history, 7)
    episode(history, 8)
    history = History(tmp_path)
    facts = history.incident(current)["recurrence"]
    assert facts == history.recurrence(current)
    assert [p["id"] for p in facts["prior"]] == [second, first]
    assert facts["daily_streak"] == 3
    assert "5 of 14" in facts["baseline"] and "21–32 h" in facts["baseline"]
    assert "median 21 h" in facts["baseline"]
    summary = with_history("Current", facts)
    assert "Jellyfin guide refresh request accepted" in summary
    assert "private" not in summary and second not in summary
    assert not history.recurrence(first)["prior"]
    assert history.recurrence(second)["daily_streak"] == 0


def test_bounded_irregular_history_and_untrusted_fields(tmp_path):
    history = History(tmp_path)
    episode(history, 0)
    for day in range(8, 18):
        episode(history, day)
    current = episode(history, 19)
    with history.connect() as db:
        db.execute("UPDATE incident_events SET detail='private'")
        db.execute("INSERT INTO verification VALUES(?,?,?,?,?,?,?,?)",
                   (history.incidents()[1]["id"], "test", "private", "private", 1, 2, "private", "recovered"))
    facts = history.recurrence(current)
    assert len(facts["prior"]) == 7 and not facts["daily_streak"]
    assert "private" not in str(facts)
    assert len(with_history("x" * 1800, facts)) <= 2048
    assert with_history("x" * 2048, facts) == "x" * 2048


def test_no_history_outside_window(tmp_path):
    history = History(tmp_path)
    episode(history, 0)
    assert history.recurrence(episode(history, 15)) is None


def test_any_check_includes_healthy_days_and_unknown_separately(tmp_path):
    history = History(tmp_path)
    for day, status in enumerate(["ok", "unknown", "ok"]):
        record(history, day, status, check="new-service")
    current = episode(history, 3, "new-service", "unknown")
    facts = history.recurrence(current)
    assert facts["prior"] == []
    assert "First sample: unknown" in facts["baseline"]
    assert "2 healthy, 0 failing, 1 unknown" in facts["baseline"]
    assert "median" not in facts["baseline"]


def test_response_times_and_untrusted_details(tmp_path):
    history = History(tmp_path)
    for day, detail in enumerate(["Healthy · 10 ms", "Healthy · 20 ms", "Healthy · 30 ms",
                                  "private · 99 ms", "Degraded · 50 ms", "Degraded · 60 ms"]):
        with patch("time.time", return_value=START + DAY * day):
            history.record([dict(name="jellyfin", status="ok" if day < 4 else "failing", detail=detail)],
                           "", policies={"jellyfin": resolve_policy("high")})
    facts = history.recurrence(history.incidents()[0]["id"])
    assert "outside the observed range of 10–30 ms" in facts["baseline"]
    assert "private" not in str(facts)

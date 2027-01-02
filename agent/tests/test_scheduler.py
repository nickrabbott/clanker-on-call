import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx2
import pytest

from clanker_on_call.config import Limits, SettingError, load_schedule
from clanker_on_call.history import History
from clanker_on_call.incidents.models import IncidentState
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.monitoring.scheduler import Schedule, Scheduler
from clanker_on_call.runtime import Runtime
from clanker_on_call.web import dashboard


def test_schedule_settings(monkeypatch):
    key = "CLANKER_INTERVAL_JELLYFIN_GUIDE"
    for setting in (key, "CLANKER_CONFIRMATION_INTERVAL"):
        monkeypatch.delenv(setting, raising=False)
        monkeypatch.delenv(setting + "_FILE", raising=False)
    assert load_schedule("jellyfin-guide", 300) == Schedule(300, 60)
    monkeypatch.setenv(key, "900")
    monkeypatch.setenv("CLANKER_CONFIRMATION_INTERVAL", "20")
    assert load_schedule("jellyfin-guide", 300) == Schedule(900, 20)
    assert Schedule(5, 20).delay(IncidentState.PENDING) == 5
    for bad in ("0", "-1", "15.5", "once"):
        monkeypatch.setenv(key, bad)
        with pytest.raises(SettingError, match="checks.jellyfin-guide.interval"):
            load_schedule("jellyfin-guide", 300)


def test_adaptive_delays_follow_persisted_state(tmp_path):
    history = History(tmp_path)
    readings = iter([False, False, False, True, False, True, True])
    check = SimpleNamespace(name="export", check=lambda: (next(readings), "test"))
    scheduler = Scheduler([check], {"export": Schedule(300, 30)})
    delays = []

    def record(result):
        states = history.record([{"name": result.check, "status": result.status.value}], "",
                                policies={"export": resolve_policy("high")})
        return states["export"]

    async def sleep(seconds):
        delays.append(seconds)
        if len(delays) == 7:
            raise asyncio.CancelledError

    with patch("clanker_on_call.monitoring.scheduler.asyncio.sleep", sleep):
        asyncio.run(scheduler.run(record))
    assert delays == [30, 300, 300, 30, 300, 30, 300]
    assert history.incidents()[0]["state"] == "resolved"


def test_blocked_check_does_not_delay_or_repeat():
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow():
        calls.append("slow")
        started.set()
        release.wait(3)
        return True, "slow"

    checks = [SimpleNamespace(name="slow", check=slow),
              SimpleNamespace(name="fast", check=lambda: (True, "fast"))]
    scheduler = Scheduler(checks, {check.name: Schedule(.01, .01) for check in checks})
    done = asyncio.Event()

    def record(result):
        calls.append(result.check)
        if started.is_set() and calls.count("fast") >= 3:
            done.set()

    async def run():
        async with asyncio.TaskGroup() as tasks:
            worker = tasks.create_task(scheduler.run(record))
            try:
                await asyncio.wait_for(done.wait(), 2)
                assert calls.count("slow") == 1
            finally:
                release.set()
                worker.cancel()

    asyncio.run(run())


def test_faster_polls_never_confirm_slow_incident_or_reset_fingerprint(tmp_path, monkeypatch):
    runtime = Runtime.__new__(Runtime)
    runtime.history = History(tmp_path)
    runtime.interval = 0.01
    runtime.auto = True
    runtime.service_secrets = ()
    runtime.suppress_notifications = True
    runtime.finish_reserved = AsyncMock()
    runtime.checks = [
        SimpleNamespace(name="fast", check=lambda: (True, "healthy")),
        SimpleNamespace(name="slow", check=lambda: (False, "down")),
    ]
    monkeypatch.setenv("CLANKER_INTERVAL_SLOW", "900")
    monkeypatch.setenv("CLANKER_CONFIRMATION_INTERVAL", "20")

    async def run():
        async with asyncio.TaskGroup() as tasks:
            worker = tasks.create_task(runtime.poll())
            async with asyncio.timeout(2):
                while len(runtime.history.snapshot()["samples"]) < 6:
                    await asyncio.sleep(.01)
            worker.cancel()

    asyncio.run(run())
    runtime.finish_reserved.assert_not_awaited()
    assert runtime.history.incidents()[0]["streak"] == 1
    with runtime.history.connect() as db:
        rows = db.execute("SELECT fingerprint FROM snapshots ORDER BY id").fetchall()
        assert all(row[0] == "slow failing" for row in rows[1:])


def test_dashboard_preserves_slow_history_after_restart(tmp_path):
    history = History(tmp_path)
    history.record([{"name": "slow", "status": "unknown"}], "")
    for _ in range(30):
        history.record([{"name": "fast", "status": "ok"}], "")
    runtime = SimpleNamespace(history=History(tmp_path), limits=Limits(), interval=60, auto=False,
                              schedules={"slow": Schedule(900, 60), "fast": Schedule(30, 15)})

    async def read():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=dashboard(runtime)),
                                      base_url="http://test") as client:
            return (await client.get("/api/status")).json()["cards"]

    slow, fast = asyncio.run(read())
    assert len(fast["samples"]) == 24 and len(slow["samples"]) == 1
    assert slow["samples"][0]["status"] == "unknown"
    assert slow["interval"] == 900 and fast["interval"] == 30


def test_previous_rounds_are_indexed_once_and_expire(tmp_path):
    history = History(tmp_path)
    history.record([{"name": "fast", "status": "ok"}, {"name": "slow", "status": "unknown"}], "")
    with history.connect() as db:
        db.execute("DROP TABLE check_samples")
    history = History(tmp_path)
    samples = History(tmp_path).check_series(["fast", "slow"])
    assert [s["status"] for s in samples["slow"]] == ["unknown"]
    assert [s["status"] for s in samples["fast"]] == ["ok"]
    with history.connect() as db:
        db.execute("UPDATE snapshots SET at=0")
    history.record([], "")
    assert history.check_series(["fast", "slow"]) == {"fast": [], "slow": []}


def test_auto_chatgpt_links_once_across_restart_and_rearms_after_recovery(tmp_path, monkeypatch):
    from clanker_on_call.providers import chatgpt

    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_MODEL", "test")
    monkeypatch.setenv("CLANKER_AUTO", "true")
    monkeypatch.setenv("CLANKER_DATA", str(tmp_path))
    monkeypatch.setenv("CLANKER_PRIORITY_TRUENAS", "high")
    monkeypatch.setenv("JELLYFIN_API_KEY", "fake")
    monkeypatch.setenv("VM_MCP_TOKEN", "fake")
    checks = [SimpleNamespace(name="truenas")]
    samples = ["failing", "failing", "failing"]

    async def poll(self, record):
        from clanker_on_call.monitoring.checks.runner import Result, Status
        for status in samples:
            record(Result("truenas", Status(status), "sample"))

    monkeypatch.setattr(Scheduler, "run", poll)
    with patch("clanker_on_call.runtime.load_checks", return_value=checks), \
         patch("clanker_on_call.runtime.investigation_tools", return_value={}), \
         patch.object(chatgpt, "access_token", side_effect=chatgpt.AuthError("private")) as auth:
        for _ in range(2):
            runtime = Runtime()
            runtime.suppress_notifications = True
            asyncio.run(runtime.poll())
        auth.assert_called_once()
        incident = runtime.history.incidents()[0]
        runs = runtime.history.incident(incident["id"])["runs"]
        assert len(runs) == 1 and runs[0]["state"] == "error"
        samples[:] = ["ok", "ok", "failing", "failing"]
        from clanker_on_call.agent.models import Outcome, Report, StopReason, Turn
        from clanker_on_call.tools.registry import ToolCall, ToolSpec

        auth.side_effect = None
        auth.return_value = "fake-token"
        name = "get_truenas_health"
        runtime.tools = {name: SimpleNamespace(spec=ToolSpec(name, "health"),
                                               execute=AsyncMock(return_value={"healthy": False}))}
        report = Report(conclusion="System booting", confidence="high", narrative="System booting", remediation="Review the incident.", evidence_ids=["read"])
        turns = [Turn((ToolCall("read", name, {}),), 10, 10),
                 Turn(Outcome(StopReason.COMPLETED, report), 10, 10)]
        with patch("clanker_on_call.providers.openai.OpenAIModel.generate", side_effect=turns):
            asyncio.run(runtime.poll())
        assert auth.call_count == 2
        reopened = runtime.history.incidents()[0]
        assert reopened["id"] != incident["id"]
        assert runtime.history.incident(reopened["id"])["runs"][0]["state"] == "completed"

import asyncio
from unittest.mock import AsyncMock, patch

from clanker_on_call.history import History
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.notifications import DeliveryError
from clanker_on_call.notifications.incidents import deliver_pending
from clanker_on_call.runtime import Runtime


def sample(history, status, enabled=True):
    history.record([{"name": "export", "status": status}], "",
                   policies={"export": resolve_policy("high")}, notify=enabled)


def drain(history, provider):
    asyncio.run(deliver_pending(history, provider, {"export"}))


def test_guide_notices_preserve_transition_measurements(tmp_path):
    history = History(tmp_path)
    provider = AsyncMock()
    for hours in (18, 17, 30, 31):
        check = {"name": "jellyfin-guide", "status": "failing" if hours < 24 else "ok",
                 "detail": f"{hours} h minimum · 24 h target · 3 channels"}
        history.record([check], "", policies={check["name"]: resolve_policy("high")}, notify=True)
        asyncio.run(deliver_pending(history, provider, {check["name"]}))
    opened, resolved = [call.args[0] for call in provider.send.await_args_list]
    assert "High priority" in opened.body and "17 h minimum" in opened.body
    assert "Compare XMLTV" in opened.body
    assert "17 h minimum" in resolved.body and "31 h minimum" in resolved.body
    assert "2 consecutive healthy checks" in resolved.body


def test_persistent_open_and_recovery(tmp_path):
    provider = AsyncMock()
    history = History(tmp_path)
    sample(history, "failing")
    history = History(tmp_path)
    sample(history, "failing")
    drain(History(tmp_path), provider)
    for status in ("failing", "ok", "unknown", "ok", "ok", "ok"):
        sample(history, status)
        drain(History(tmp_path), provider)
    opened, resolved = [call.args[0] for call in provider.send.await_args_list]
    assert "OPEN" in opened.title and "RESOLVED" in resolved.title
    assert opened.body.split()[-1] == resolved.body.split()[-1]
    with history.connect() as db:
        assert db.execute("SELECT count(*) FROM check_incidents WHERE resolved IS NOT NULL").fetchone()[0] == 1


def test_delivery_failures_are_bounded_across_restarts(tmp_path):
    provider = AsyncMock()
    provider.send.side_effect = DeliveryError("unconfirmed")
    for _ in range(7):
        history = History(tmp_path)
        sample(history, "unknown")
        drain(history, provider)
    assert provider.send.await_count == 3
    assert "health is unknown" in provider.send.await_args.args[0].body


def test_disabled_alerts_and_transient_failure_do_not_page(tmp_path):
    history = History(tmp_path)
    provider = AsyncMock()
    sample(history, "failing")
    sample(history, "ok")
    sample(history, "failing", False)
    sample(history, "failing", False)
    for status in ("failing", "ok", "ok"):
        sample(history, status)
        drain(history, provider)
    provider.send.assert_not_awaited()


def test_new_open_supersedes_stale_recovery(tmp_path):
    history = History(tmp_path)
    provider = AsyncMock()
    for status in ("failing", "failing"):
        sample(history, status)
    drain(history, provider)
    for status in ("ok", "ok", "failing", "failing"):
        sample(history, status)
    drain(history, provider)
    first, second = [call.args[0] for call in provider.send.await_args_list]
    assert first.title == second.title and "OPEN" in second.title
    assert first.body.split()[-1] != second.body.split()[-1]


def test_runtime_alerts_without_inference(tmp_path, monkeypatch):
    class Check:
        name = "jellyfin"

        def check(self):
            return False, "private diagnostic"

    async def run():
        runtime = Runtime.__new__(Runtime)
        runtime.history = History(tmp_path)
        runtime.checks = [Check()]
        runtime.interval = 0.01
        runtime.service_secrets = ()
        runtime.auto = False
        sent = asyncio.Event()
        provider = AsyncMock()
        provider.send.side_effect = lambda message: sent.set()
        with patch("clanker_on_call.runtime.SlackWebhook", return_value=provider):
            async with asyncio.TaskGroup() as tasks:
                task = tasks.create_task(runtime.poll())
                await asyncio.wait_for(sent.wait(), timeout=2)
                task.cancel()
        assert len(runtime.history.snapshot()["samples"]) == 2
        assert "private" not in repr(provider.send.await_args)
        provider.send.assert_awaited_once()

    monkeypatch.setenv("CLANKER_SLACK_ALERTS", "true")
    monkeypatch.setenv("CLANKER_PRIORITY_JELLYFIN", "high")
    monkeypatch.delenv("SLACK_WEBHOOK_URL_FILE", raising=False)
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "unused")
    asyncio.run(run())

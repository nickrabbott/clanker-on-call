import asyncio
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.notifications import DeliveryError
from clanker_on_call.notifications.operations import announce_deployment, deliver_remediations, release_version
from clanker_on_call.runtime import Runtime

ORIGIN = "https://dashboard.invalid"


def test_upgrade_notice_uses_locked_release_version(tmp_path):
    lock = tomllib.loads((Path(__file__).parents[1] / "uv.lock").read_text())
    version = "v" + next(p["version"] for p in lock["package"] if p["name"] == "clanker-on-call")
    provider = AsyncMock()
    # Mission Control v0.5.0 persisted v0.4.0, suppressing its deployment notice.
    for tag in ("v0.4.0", release_version(), release_version()):
        asyncio.run(announce_deployment(History(tmp_path), provider, ORIGIN, "Production", tag,
                                        auto=False, refresh=False, redeploy=False))
    assert provider.send.await_count == 2
    notice = provider.send.await_args.args[0]
    assert f"Production · {version}" in notice.body
    assert "Previous version · v0.4.0" in notice.body
    assert notice.release_url.endswith("/tag/" + version)


def test_deployment_transitions_and_independent_channels(tmp_path):
    provider = AsyncMock()
    for env, version in [("Production", "v1"), ("Production", "v1"), ("Beta", "v1"),
                         ("Production", "v2"), ("Production", "v1")]:
        asyncio.run(announce_deployment(History(tmp_path), provider, ORIGIN, env, version,
                                        auto=False, refresh=True, redeploy=True))
    initial, beta, upgrade, rollback = [call.args[0] for call in provider.send.await_args_list]
    assert initial.url == ORIGIN and initial.release_url.endswith("/tag/v1")
    assert "Previous" not in initial.body and initial.body.count("Disabled") == 4
    assert "VM startup · Disabled" in initial.body
    assert "Beta" in beta.body and "Previous" not in beta.body
    assert "Previous version · v1" in upgrade.body
    assert "Previous version · v2" in rollback.body


def test_beta_deployment_announces_after_first_complete_round(tmp_path, monkeypatch):
    class Check:
        name = "jellyfin"
        count = 0

        def check(self):
            self.count += 1
            return self.count > 1, "private"

    async def run():
        runtime = Runtime.__new__(Runtime)
        runtime.history = History(tmp_path)
        runtime.checks = [Check()]
        runtime.interval = 0.01
        runtime.service_secrets = ()
        runtime.auto = False
        runtime.webhook_setting = "BETA_SLACK_WEBHOOK_URL"
        sent = asyncio.Event()
        provider = AsyncMock()
        provider.send.side_effect = lambda message: sent.set()
        with patch("clanker_on_call.runtime.SlackWebhook", return_value=provider) as webhook:
            async with asyncio.TaskGroup() as tasks:
                task = tasks.create_task(runtime.poll())
                await asyncio.wait_for(sent.wait(), timeout=2)
                task.cancel()
            webhook.assert_called_once_with("beta")
        # The first round failed and the notice still went out, naming the failing check.
        assert runtime.checks[0].count == 1
        provider.send.assert_awaited_once()
        message = provider.send.await_args.args[0]
        assert "Beta" in message.body and "private" not in message.body
        assert "0 of 1 checks healthy" in message.body and "Failing · jellyfin" in message.body

    monkeypatch.setenv("CLANKER_NOTIFY_DEPLOY", "true")
    monkeypatch.setenv("CLANKER_SLACK_ALERTS", "true")
    monkeypatch.setenv("BETA_SLACK_WEBHOOK_URL", "beta")
    asyncio.run(run())


@pytest.mark.parametrize("name,action", [("jellyfin", "redeploy_jellyfin"),
                                         ("jellyfin-guide", "refresh_jellyfin_guide")])
def test_verification_notifications(tmp_path, name, action):
    history = History(tmp_path)
    provider = AsyncMock()

    def record(status):
        history.record([dict(name=name, status=status)], "", policies={name: resolve_policy("high")}, notify=True)

    def drain():
        asyncio.run(deliver_remediations(History(tmp_path), provider, {name}, ORIGIN))

    record("failing")
    record("failing")
    run = Incident("monitor", name, "private")
    identifier = history.reserve_open(run, 20, 120)
    assert history.claim_action(identifier, str(run.id), action) is None
    history.record_action(identifier, str(run.id), "accepted")
    drain()
    provider.send.assert_not_awaited()
    with patch("time.time", return_value=history.verification_for(name).deadline):
        record("failing")
    provider.send.side_effect = DeliveryError()
    for _ in range(5):
        drain()
    assert provider.send.await_count == 3
    assert "Recovery unverified after 600s" in provider.send.await_args.args[0].body
    provider.send.side_effect = None
    for offset in (30, 60):
        with patch("time.time", return_value=history.verification_for(name).deadline + offset):
            record("ok")
    drain()
    drain()
    assert provider.send.await_count == 4
    notice = provider.send.await_args.args[0]
    assert "Recovery verified after 660s" in notice.body and "private" not in notice.body
    assert notice.url == f"{ORIGIN}/incidents/{identifier}"


@pytest.mark.parametrize("statuses, lines", [
    ({"a": "ok", "b": "ok"}, ["All 2 checks healthy."]),
    ({"a": "ok", "ubuntu-host": "failing", "npm-proxy": "unknown"},
     ["1 of 3 checks healthy", "Failing · ubuntu-host", "Unknown · npm-proxy"]),
    (None, ["All configured checks healthy."]),
])
def test_round_summary(statuses, lines):
    from clanker_on_call.notifications.operations import round_summary
    assert round_summary(statuses) == lines

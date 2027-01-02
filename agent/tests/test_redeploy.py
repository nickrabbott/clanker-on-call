import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx2 as httpx
import pytest

from clanker_on_call.config import Limits
from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.policies.permissions import GuideReads, RemediationPolicy
from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.jellyfin import JellyfinClient
from clanker_on_call.tools.dispatcher import dispatch
from clanker_on_call.tools.jellyfin import JellyfinPlaybackTool
from clanker_on_call.tools.redeploy import RedeployJellyfin
from clanker_on_call.tools.registry import Arguments, ToolCall


@pytest.mark.parametrize("extra,occupied", [
    ({}, 0), ({"NowPlayingItem": {"Name": "private"}}, 1), ({"TranscodingInfo": {}}, 1),
    ({"PlayState": {"IsPaused": True}}, 1), ({"PlayState": {"IsPaused": False, "PositionTicks": 123}}, 1),
    ({"PlayState": {}}, None), ({"Id": None}, None),
])
def test_playback_counts_only(extra, occupied):
    def reply(request):
        assert request.url.path == "/Sessions" and not request.url.query
        return httpx.Response(200, json=[{"Id": "private", "PlayState": {"IsPaused": False}, **extra}])
    client = httpx.AsyncClient
    with patch.object(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(reply), **kw)):
        tool = JellyfinPlaybackTool(JellyfinClient("nas.invalid", 8096, "secret"))
        result = asyncio.run(tool.execute(Arguments()))
    if occupied is None:
        assert "error" in result
    else:
        assert result == {"sessions": 1, "occupied": occupied}
    assert "private" not in str(result)


@pytest.fixture
def active(tmp_path):
    history = History(tmp_path)
    for _ in range(2):
        history.record([{"name": "jellyfin", "status": "failing"}], "",
                       policies={"jellyfin": resolve_policy("high")})
    run = Incident("monitor", "jellyfin", "Jellyfin degraded")
    identifier = history.reserve_open(run, 20, 120)
    client = SimpleNamespace(host="nas.invalid", api_key="fake", probe_health=Mock(return_value={"healthy": False}),
                             playback=AsyncMock(return_value={"occupied": 0}),
                             recordings=AsyncMock(return_value={"recording": 0, "upcoming": 0}))
    apps = {"apps": [{"name": "jellyfin", "state": "RUNNING", "custom_app": False}]}
    nas = SimpleNamespace(host=client.host, apps=Mock(return_value=apps),
                          redeploy_jellyfin=Mock(return_value={"outcome": "accepted", "job_id": 42}))
    return run, RedeployJellyfin(client, nas, history, identifier, str(run.id))


def test_only_fixed_target_for_authorized_run(active):
    run, tool = active
    grant = RemediationPolicy(tool.run_id, "jellyfin")
    def invoke(policy, args):
        return asyncio.run(dispatch(ToolCall("a", tool.spec.name, args), incident=run,
                                    registry={tool.spec.name: tool}, policy=policy, limits=Limits()))
    assert invoke(GuideReads(), {}).error
    for app in ("cloudflared", "nginx-proxy-manager-scale-app", "clanker-on-call", "radarr"):
        assert invoke(grant, {"app": app}).error
    tool.nas.redeploy_jellyfin.assert_not_called()
    assert invoke(grant, {}).data["job_id"] == 42
    assert invoke(grant, {}).data["outcome"] == "not started"
    tool.nas.redeploy_jellyfin.assert_called_once()
    assert tool.history.verification_for("jellyfin").action == "redeploy_jellyfin"


@pytest.mark.parametrize("case", ["occupied", "unknown", "timeout", "stopped", "custom", "wrong-host", "no-health",
                                  "recording", "upcoming", "dvr-unknown"])
def test_approval_cannot_be_bypassed_on_retry(active, case):
    _, tool = active
    app = tool.nas.apps.return_value["apps"][0]
    if case == "occupied":
        tool.client.playback.return_value = {"occupied": 1}
    elif case == "unknown":
        tool.client.playback.side_effect = ServiceError("private")
    elif case == "timeout":
        tool.client.playback.side_effect = TimeoutError()
    elif case == "stopped":
        app["state"] = "STOPPED"
    elif case == "custom":
        app["custom_app"] = True
    elif case == "no-health":
        tool.client.probe_health.return_value = {"healthy": None}
    elif case == "recording":
        tool.client.recordings.return_value = {"recording": 1, "upcoming": 0}
    elif case == "upcoming":
        tool.client.recordings.return_value = {"recording": 0, "upcoming": 1}
    elif case == "dvr-unknown":
        tool.client.recordings.side_effect = ServiceError("private")
    else:
        tool.client.host = "wrong.invalid"
    result = asyncio.run(tool.execute(Arguments()))
    assert result["outcome"] == "approval required" and "private" not in str(result)
    tool.client.playback.side_effect = None
    tool.client.playback.return_value = {"occupied": 0}
    tool.client.recordings.side_effect = None
    tool.client.recordings.return_value = {"recording": 0, "upcoming": 0}
    app.update(state="RUNNING", custom_app=False)
    tool.client.probe_health.return_value = {"healthy": False}
    tool.client.host = tool.nas.host
    assert "approval" in asyncio.run(tool.execute(Arguments()))["error"]
    tool.nas.redeploy_jellyfin.assert_not_called()
    assert tool.history.verification_for("jellyfin") is None


@pytest.mark.parametrize("enabled,source,check,allowed", [
    (True, "monitor", "jellyfin", True),
    (False, "monitor", "jellyfin", False),
    (True, "monitor", "export", False),
    (True, "monitor", "jellyfin-external", False),
    (True, "monitor", "jellyfin-guide", False),
    (True, "verification", "jellyfin", False),
    (True, "manual", "jellyfin", False),
])
def test_runtime_isolates_redeploy_grant(active, monkeypatch, enabled, source, check, allowed):
    from dataclasses import replace
    from clanker_on_call.agent.models import Outcome, Report, StopReason, Turn
    from clanker_on_call.runtime import Runtime

    run, tool = active
    runtime = Runtime.__new__(Runtime)
    runtime.history, runtime.tools, runtime.service_secrets = tool.history, {}, ()
    runtime.provider, runtime.limits = "openai", Limits()
    runtime.auto = runtime.suppress_notifications = True
    runtime.allow_redeploy = enabled
    monkeypatch.setenv("OPENAI_MODEL", "test")
    turns = [Turn((ToolCall("attempt", tool.spec.name, {}),), 10, 10),
             Turn(Outcome(StopReason.COMPLETED, Report(conclusion="Pending", confidence="high", narrative="Pending", remediation="Review the incident.", evidence_ids=["attempt"])), 10, 10)]
    model = AsyncMock(side_effect=turns)
    with patch("clanker_on_call.runtime.load_truenas", return_value=tool.nas), \
         patch("clanker_on_call.runtime.load_jellyfin", return_value=tool.client), \
         patch("clanker_on_call.providers.chatgpt.access_token", return_value="fake-token"), \
         patch("clanker_on_call.providers.openai.OpenAIModel.generate", model):
        asyncio.run(runtime.finish_reserved(replace(run, source=source, resource=check), "", tool.incident_id))
    assert (tool.spec in model.await_args.args[1]) == allowed
    assert tool.nas.redeploy_jellyfin.call_count == int(allowed)
    assert not runtime.tools

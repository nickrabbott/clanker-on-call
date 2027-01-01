"""Offline capability, persistence and verification scenarios."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx2 as httpx
import pytest

from clanker_on_call.agent.models import Outcome, Report, StopReason, Turn
from clanker_on_call.config import Limits, tool_factories
from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.policies.permissions import GuideReads, RemediationPolicy
from clanker_on_call.runtime import Runtime
from clanker_on_call.services.jellyfin import JellyfinClient
from clanker_on_call.tools.dispatcher import dispatch
from clanker_on_call.tools.jellyfin import JellyfinRefreshStatusTool
from clanker_on_call.tools.refresh import RefreshGuide
from clanker_on_call.tools.registry import Arguments, ToolCall

CHECK = "jellyfin-guide"
TASK = {"Key": "RefreshGuide", "Id": "a" * 32, "State": "Idle"}
NAME = RefreshGuide.spec.name


def sample(history, status):
    history.record([{"name": CHECK, "status": status}], "", policies={CHECK: resolve_policy("high")})


@pytest.fixture
def active(tmp_path):
    history = History(tmp_path)
    for _ in range(2):
        sample(history, "failing")
    run = Incident("monitor", CHECK, "Guide below target")
    identifier = history.reserve_open(run, 20, 120)
    assert identifier
    client = JellyfinClient("jellyfin.invalid", "8096", "fake-key")
    return run, RefreshGuide(client, history, identifier, str(run.id))


def test_grants_are_scoped(active):
    run, tool = active
    assert NAME not in {spec.name for spec in tool_factories()}
    policy = RemediationPolicy(tool.run_id, CHECK)
    for candidate, grant, args in [
        (run, GuideReads(), {}), (replace(run, source="manual"), policy, {}),
        (replace(run, resource="export"), policy, {}),
        (Incident("monitor", CHECK, "other"), policy, {}),
        (run, policy, {"task": "anything"}),
    ]:
        result = asyncio.run(dispatch(ToolCall("a", NAME, args), incident=candidate,
                                      registry={NAME: tool}, policy=grant, limits=Limits()))
        assert result.error


@pytest.mark.parametrize("tasks", [[dict(TASK, State="Running")], [], [TASK, TASK],
                                   [dict(TASK, Id="../other")], [dict(TASK, Key="Other")]])
def test_refuse_unverified_or_active_task(active, tasks):
    _, tool = active
    with patch.object(httpx.AsyncClient, "get", return_value=httpx.Response(200, json=tasks)), \
         patch.object(httpx.AsyncClient, "post") as post:
        assert asyncio.run(tool.execute(Arguments()))["outcome"] == "not started"
        post.assert_not_awaited()


@pytest.mark.parametrize("status,outcome", [(204, "accepted"), (403, "rejected"),
                                             (302, "unconfirmed"), (None, "unconfirmed")])
def test_fixed_post_and_durable_no_retry(active, tmp_path, status, outcome):
    _, tool = active
    requests = []

    def respond(request):
        requests.append(request)
        assert request.headers["authorization"] == 'MediaBrowser Token="fake-key"'
        if request.method == "GET":
            assert request.url.path == "/ScheduledTasks"
            return httpx.Response(200, json=[TASK])
        assert request.method == "POST"
        assert request.url.path == "/ScheduledTasks/Running/" + TASK["Id"]
        if status is None:
            raise httpx.ReadTimeout("fake-key")
        return httpx.Response(status, headers={"Location": "http://other.invalid"}, text="private")

    client = httpx.AsyncClient
    with patch.object(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw)):
        result = asyncio.run(tool.execute(Arguments()))
        assert result["outcome"] == outcome
        assert "private" not in str(result) and "fake-key" not in str(result)
        restarted = replace(tool, history=History(tmp_path))
        assert asyncio.run(restarted.execute(Arguments()))["outcome"] == "not started"
    assert [r.method for r in requests] == ["GET", "POST", "GET"]
    detail = tool.history.incident(tool.incident_id)
    assert detail["events"][-1]["event"] == "guide refresh " + outcome
    assert detail["state"] == "open"


def test_recovery_before_action_and_cooldown(active):
    run, tool = active
    history = tool.history
    sample(history, "ok")
    assert history.claim_refresh(tool.incident_id, tool.run_id)
    sample(history, "failing")
    assert history.claim_refresh(tool.incident_id, tool.run_id) is None
    history.update(run, [], "completed")
    for status in ("ok", "ok", "failing", "failing"):
        sample(history, status)
    new = Incident("monitor", CHECK, "recurrence")
    identifier = history.reserve_open(new, 20, 120)
    assert identifier != tool.incident_id
    assert "cooling down" in history.claim_refresh(identifier, str(new.id))


@pytest.mark.parametrize("enabled", [False, True])
def test_agent_decides_and_monitor_verifies(active, enabled, monkeypatch):
    run, tool = active
    runtime = Runtime.__new__(Runtime)
    runtime.history = tool.history
    runtime.auto = runtime.suppress_notifications = True
    runtime.allow_refresh = enabled
    facts = {"reason": "failure", "detected": "2026-01-03T06:00:00+00:00",
             "baseline": "2 healthy, 1 failing, 0 unknown", "daily_streak": 0, "prior": []}
    monkeypatch.setattr(runtime.history, "recurrence", lambda identifier: facts)
    runtime.provider, runtime.limits, runtime.service_secrets = "openai", Limits(), ()
    monkeypatch.setenv("OPENAI_MODEL", "test")
    read = JellyfinRefreshStatusTool(tool.client)
    runtime.tools = {read.spec.name: read}
    report = Report(conclusion="Verification pending", confidence="high", narrative="Verification pending", remediation="Review the incident.", evidence_ids=["before"])
    decisions = [(ToolCall("before", read.spec.name, {}),)]
    if enabled:
        decisions += [(ToolCall("refresh", NAME, {}),), (ToolCall("after", read.spec.name, {}),)]
    decisions.append(Outcome(StopReason.COMPLETED, report))
    model = AsyncMock(side_effect=[Turn(d, 10, 10) for d in decisions])
    with patch("clanker_on_call.providers.chatgpt.access_token", return_value="fake-token"), \
         patch("clanker_on_call.providers.openai.OpenAIModel.generate", model), \
         patch("clanker_on_call.runtime.load_jellyfin", return_value=tool.client), \
         patch.object(tool.client, "refresh_task", side_effect=[TASK, dict(TASK, State="Running")]), \
         patch.object(tool.client, "idle_guide_task", return_value=TASK["Id"]), \
         patch.object(tool.client, "start_guide_task", return_value=204) as start:
        asyncio.run(runtime.finish_reserved(run, "", tool.incident_id))
    assert facts["baseline"] in model.await_args.args[0].problem
    assert runtime.history.investigations(str(run.id))[0]["summary"] == run.summary
    assert start.await_count == int(enabled)
    assert (NAME in {s.name for s in model.await_args.args[1]}) == enabled
    assert NAME not in runtime.tools
    result = runtime.history.investigations(str(run.id))[0]
    assert result["state"] == "completed"
    if enabled:
        assert any(e.get("evidence", {}).get("outcome") == "accepted" for e in result["events"])
    for status, state in [("failing", "open"), ("ok", "recovering"), ("ok", "resolved")]:
        sample(tool.history, status)
        assert tool.history.incident(tool.incident_id)["state"] == state


def test_notification_follows_recorded_action_not_model_claim(active):
    run, tool = active
    runtime = Runtime.__new__(Runtime)
    runtime.allow_refresh = True
    runtime.history = tool.history
    provider = AsyncMock()
    runtime.notification_provider = lambda: provider
    assert tool.history.claim_refresh(tool.incident_id, tool.run_id) is None
    tool.history.record_refresh(tool.incident_id, tool.run_id, "accepted")
    asyncio.run(runtime._notify_completion(run.id, tool.incident_id, {"summary": "No actions reported"}))
    assert "guide refresh · accepted" in provider.send.await_args.args[0].body


def test_concurrent_claims_are_serialized(active):
    from concurrent.futures import ThreadPoolExecutor

    _, tool = active
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: tool.history.claim_refresh(tool.incident_id, tool.run_id), range(2)))
    assert results.count(None) == 1


def test_cancelled_post_is_unconfirmed_and_consumes_attempt(active):
    _, tool = active

    async def cancel():
        started = asyncio.Event()

        async def hang(identifier):
            started.set()
            await asyncio.Event().wait()

        with patch.object(tool.client, "idle_guide_task", return_value=TASK["Id"]), \
             patch.object(tool.client, "start_guide_task", side_effect=hang) as post:
            async with asyncio.timeout(2):
                task = asyncio.create_task(tool.execute(Arguments()))
                await started.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert (await tool.execute(Arguments()))["outcome"] == "not started"
                post.assert_awaited_once()

    asyncio.run(cancel())
    assert tool.history.incident(tool.incident_id)["events"][-1]["event"] == "guide refresh unconfirmed"


def test_verification_recovery_at_deadline_survives_restart(active, tmp_path):
    run, tool = active
    assert tool.history.claim_refresh(tool.incident_id, tool.run_id) is None
    tool.history.record_refresh(tool.incident_id, tool.run_id, "accepted")
    tool.history.update(run, [], "completed")
    history = History(tmp_path)
    pending = history.verification_for(CHECK)
    with patch("time.time", return_value=pending.deadline - 1):
        sample(history, "failing")
        assert history.verification_for(CHECK) == pending
    with patch("time.time", return_value=pending.deadline):
        sample(history, "ok")
        assert history.verification_for(CHECK).state == "pending"
    with patch("time.time", return_value=pending.deadline + 30):
        sample(history, "ok")
    assert history.verification_for(CHECK) is None
    item = history.incident(tool.incident_id)
    assert len(item["runs"]) == 1
    assert item["events"][-1]["event"] == "verification recovered"


@pytest.mark.parametrize("outcome,status", [("accepted", "failing"), ("unconfirmed", "unknown"),
                                             ("rejected", "failing")])
def test_follow_up_after_restart_is_read_only_and_unique(active, tmp_path, monkeypatch, outcome, status):
    from clanker_on_call.monitoring.checks.runner import Result, Status
    from clanker_on_call.monitoring.scheduler import Scheduler

    run, tool = active
    assert tool.history.claim_refresh(tool.incident_id, tool.run_id) is None
    tool.history.record_refresh(tool.incident_id, tool.run_id, outcome)
    tool.history.update(run, [], "completed")
    deadline = tool.history.verification_for(CHECK).deadline
    runtime = Runtime.__new__(Runtime)
    runtime.auto = runtime.allow_refresh = runtime.suppress_notifications = True
    runtime.provider, runtime.limits, runtime.service_secrets = "openai", Limits(), ()
    runtime.daily, runtime.interval = 20, 900
    runtime.checks = [type("Check", (), {"name": CHECK})()]
    runtime.tools = {JellyfinRefreshStatusTool.spec.name: JellyfinRefreshStatusTool(tool.client)}
    monkeypatch.setenv("OPENAI_MODEL", "test")
    timestamps = iter([deadline - 540, deadline, deadline + 60])

    async def poll(self, record):
        with patch("time.time", return_value=next(timestamps)):
            record(Result(CHECK, Status(status), "15 h minimum" if status == "failing" else "private"))

    monkeypatch.setattr(Scheduler, "run", poll)
    report = Report(conclusion="Escalate", confidence="high", narrative="Escalate", remediation="Review the incident.", evidence_ids=["read"])
    model = AsyncMock(side_effect=[
        Turn((ToolCall("retry", NAME, {}),), 10, 10),
        Turn((ToolCall("read", JellyfinRefreshStatusTool.spec.name, {}),), 10, 10),
        Turn(Outcome(StopReason.COMPLETED, report), 10, 10),
    ])
    with patch("clanker_on_call.providers.chatgpt.access_token", return_value="fake-token"), \
         patch("clanker_on_call.providers.openai.OpenAIModel.generate", model), \
         patch.object(tool.client, "refresh_task", return_value=TASK):
        for index in range(3):
            runtime.history = History(tmp_path)
            asyncio.run(runtime.poll())
            if index == 0 and outcome != "rejected":
                assert runtime.scheduler.delay(CHECK, "open") == 30
                model.assert_not_awaited()
    assert model.await_count == 3
    context, specs = model.await_args.args
    assert "read-only follow-up" in context.instructions
    assert outcome in context.problem and "Guide below target" in context.problem
    assert "private" not in context.problem
    assert NAME not in {spec.name for spec in specs}
    assert context.observations[0].error
    assert runtime.scheduler.delay(CHECK, "open") == 900
    item = runtime.history.incident(tool.incident_id)
    assert item["state"] == "open" and len(item["runs"]) == 2
    assert {r["state"] for r in item["runs"]} == {"completed"}


def test_admission_limits_do_not_consume_follow_up(active):
    run, tool = active
    history = tool.history
    assert history.claim_refresh(tool.incident_id, tool.run_id) is None
    history.record_refresh(tool.incident_id, tool.run_id, "rejected")
    sample(history, "failing")
    follow = Incident("verification", CHECK, "review")
    def reserve(limit):
        return history.reserve(follow, tool.incident_id, limit, 120, incident_id=tool.incident_id,
                               request_id="verification:" + tool.incident_id)
    assert reserve(20) == "busy"
    history.update(run, [], "completed")
    assert reserve(1) == "daily limit"
    assert history.verification_for(CHECK).state == "unverified"
    assert reserve(2) is None
    assert history.verification_for(CHECK).state == "followed_up"


def test_first_verification_does_not_wait_for_normal_poll(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from clanker_on_call.monitoring.checks.runner import Result, Status
    from clanker_on_call.monitoring.scheduler import Scheduler

    runtime = Runtime.__new__(Runtime)
    runtime.auto = runtime.allow_refresh = runtime.suppress_notifications = True
    runtime.daily, runtime.interval, runtime.service_secrets = 20, 900, ()
    runtime.limits, runtime.history = Limits(), History(tmp_path)
    runtime.checks = [SimpleNamespace(name=CHECK), SimpleNamespace(name="export")]
    monkeypatch.setenv("CLANKER_PRIORITY_JELLYFIN_GUIDE", "high")
    monkeypatch.setenv("CLANKER_INTERVAL_JELLYFIN_GUIDE", "900")
    monkeypatch.setenv("CLANKER_INTERVAL_EXPORT", "300")
    async def finish(run, guidance, identifier):
        assert runtime.history.claim_refresh(identifier, str(run.id)) is None
        runtime.history.record_refresh(identifier, str(run.id), "accepted")
        runtime.history.update(run, [], "completed")

    async def poll(self, record):
        failing = Result(CHECK, Status.FAILING, "15 h")
        healthy = Result(CHECK, Status.OK, "39 h")
        record(failing)
        assert self.delay(CHECK, record(failing)) == 30
        await asyncio.sleep(0)
        assert self.delay("export", None) == 300
        assert self.delay(CHECK, record(failing)) == 30
        assert self.delay(CHECK, record(healthy)) == 30
        assert self.delay(CHECK, record(healthy)) == 900

    runtime.finish_reserved = AsyncMock(side_effect=finish)
    monkeypatch.setattr(Scheduler, "run", poll)
    asyncio.run(runtime.poll())
    runtime.finish_reserved.assert_awaited_once()

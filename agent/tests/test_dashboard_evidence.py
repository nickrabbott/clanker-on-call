import asyncio
from unittest.mock import patch

from clanker_on_call.agent.loop import investigate
from clanker_on_call.agent.models import Outcome, Report, StopReason, Turn
from clanker_on_call.config import Limits
from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.tools.evidence import snapshot
from clanker_on_call.tools.registry import Observation, ToolCall, ToolSpec


def test_snapshot_scope_and_bounds():
    def capture(name, data):
        return snapshot(name, Observation("a", data), ("sensitive",))

    assert capture("get_export_logs", "sensitive") == {}
    assert capture("get_export_status", {"result": "sensitive", "password": "secret"}) == {
        "result": "[redacted]"}
    assert capture("get_jellyfin_refresh_status", {
        "LastExecutionResult": {"Status": "Completed", "ErrorMessage": "secret"}
    }) == {"Status": "Completed"}
    channels = {"24.1": {"coverage_hours": 32.75, "token": "secret"}}
    assert capture("get_xmltv_coverage", {"channels": channels}) == {"Channel 24.1": "32.75 h"}
    huge = {str(i): {"coverage_hours": 1} for i in range(200)}
    assert capture("get_xmltv_coverage", {"channels": huge}) == {}


def test_evidence_survives_restart_and_expires(tmp_path):
    class Health:
        spec = ToolSpec("get_jellyfin_health", "health")

        async def execute(self, arguments):
            return {"healthy": True, "status_code": 200, "body": "private"}

    class Model:
        async def generate(self, context, tools, **kwargs):
            if not context.observations:
                return Turn((ToolCall("a", Health.spec.name, {}),), 3, 4)
            return Turn(Outcome(StopReason.COMPLETED, Report(conclusion="ok", confidence="high", narrative="ok", remediation="Review the incident.", evidence_ids=["a"])), 5, 6)

    incident = Incident("manual", "guide", "check")
    history = History(tmp_path, days=1)
    events = []
    assert history.reserve(incident, "", 3, 60) is None
    outcome = asyncio.run(investigate(incident, model=Model(), registry={Health.spec.name: Health()},
                                      policy=GuideReads(), limits=Limits(), trace=events.append))
    history.update(incident, events, "completed", outcome.report.model_dump())
    run = History(tmp_path).snapshot()["runs"][0]
    assert run["events"][1]["evidence"] == {"healthy": True, "status_code": 200}
    assert "private" not in str(run)
    with patch("clanker_on_call.history.time.time", return_value=run["at"] + 86401):
        history.record([], "")
    assert history.snapshot()["runs"] == []

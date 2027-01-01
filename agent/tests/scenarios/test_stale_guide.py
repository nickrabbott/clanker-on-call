"""A manual transcript for future loop tests. No live infrastructure or SDK."""

import asyncio

import pytest

from clanker_on_call.agent.models import Context, Model, Outcome, Report, StopReason, Turn
from clanker_on_call.incidents.models import Incident, IncidentState
from clanker_on_call.tools.registry import Observation, ToolCall, ToolSpec
from tests.fakes.model import ScriptedModel


def test_scripted_session(stale_guide: Incident):
    spec = ToolSpec("export_status", "Inspect the last export")
    call = ToolCall("read-1", spec.name, {})
    observation = Observation(call.id, {"share_mounted": False})
    report = Report(conclusion="Share is unmounted", confidence="high", narrative="Share is unmounted", remediation="Review the incident.", evidence_ids=[call.id])
    fake = ScriptedModel(
        Turn((call,), 100, 12),
        Turn(Outcome(StopReason.COMPLETED, report), 150, 25),
    )
    model: Model = fake

    async def replay():
        initial = Context("Read only", stale_guide.summary)
        updated = Context(initial.instructions, initial.problem, (observation,))
        first = await model.generate(initial, (spec,), max_output_tokens=100)
        assert first.decision == (call,)
        last = await model.generate(updated, (spec,), max_output_tokens=100)
        assert last.decision == Outcome(StopReason.COMPLETED, report)
        assert fake.requests[-1][0].observations == (observation,)
        with pytest.raises(AssertionError, match="Unexpected"):
            await model.generate(updated, (spec,), max_output_tokens=100)

    asyncio.run(replay())
    assert stale_guide.state == IncidentState.OPEN

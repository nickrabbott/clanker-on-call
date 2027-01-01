"""A rejected report is answered with the reason, and the model may correct it twice."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from clanker_on_call.agent.loop import investigate
from clanker_on_call.agent.models import Outcome, Rejection, Report, StopReason, Turn, rejection_reason
from clanker_on_call.config import Limits
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.tools.registry import ToolCall, ToolSpec
from tests.fakes.model import ScriptedModel

REPORT = dict(conclusion="Guide export stopped", confidence="high", narrative="At 00:00 the export failed.",
              remediation="Restart the timer.", evidence_ids=["read"])


def registry():
    name = "get_jellyfin_health"
    return {name: SimpleNamespace(spec=ToolSpec(name, "health"), execute=AsyncMock(return_value={"healthy": True}))}


def read():
    return Turn((ToolCall("read", "get_jellyfin_health", {}),), 1, 1)


def finish(call_id="finish", **changes):
    return Turn(Outcome(StopReason.COMPLETED, Report(**{**REPORT, **changes}), call_id), 1, 1)


def run(model, **limits):
    events = []
    result = asyncio.run(investigate(Incident("manual", "tv-guide", "check"), model=model, registry=registry(), policy=GuideReads(),
                                     limits=Limits(**limits), trace=events.append))
    return result, events, model


def test_confidence_ignores_case_and_long_conclusions_fit():
    assert Report(**{**REPORT, "confidence": " High "}).confidence == "high"
    assert Report(**{**REPORT, "conclusion": "x" * 1000}).conclusion


def test_rejection_reason_names_fields_without_echoing_text():
    with pytest.raises(ValidationError) as caught:
        Report(**{**REPORT, "confidence": "certain-secret-text", "narrative": ""})
    reason = rejection_reason(caught.value)
    assert "confidence:" in reason and "narrative:" in reason and "certain-secret-text" not in reason


def test_invalid_report_is_answered_and_corrected():
    model = ScriptedModel(read(), Turn(Rejection(("bad",), "confidence: Input should be 'high'"), 1, 1),
                          finish())
    result, events, model = run(model)
    assert result.reason == StopReason.COMPLETED
    answer = model.requests[2][0].observations[-1]
    assert answer.call_id == "bad" and answer.error.startswith("Report rejected: confidence")
    assert {"tool": "submit_report", "id": "bad"}.items() <= events[-2].items()


def test_invented_evidence_is_answered_and_corrected():
    model = ScriptedModel(read(), finish("first", evidence_ids=["invented"]), finish("second"))
    result, _, model = run(model)
    assert result.reason == StopReason.COMPLETED
    assert "invented" in model.requests[2][0].observations[-1].error


def test_corrections_are_bounded():
    model = ScriptedModel(read(), *(Turn(Rejection((f"bad-{n}",), "narrative: too short"), 1, 1) for n in range(3)))
    result, _, model = run(model)
    assert result.reason == StopReason.INCONCLUSIVE and not model.turns


def test_mixed_batches_are_rejected_for_every_call():
    model = ScriptedModel(read(), Turn(Rejection(("a", "b"), "Call submit_report alone"), 1, 1), finish())
    result, _, model = run(model)
    assert result.reason == StopReason.COMPLETED
    assert [o.call_id for o in model.requests[2][0].observations[-2:]] == ["a", "b"]


def test_no_correction_on_the_last_turn():
    model = ScriptedModel(read(), Turn(Rejection(("bad",), "narrative: too short"), 1, 1))
    result, _, _ = run(model, max_turns=2)
    assert result.reason == StopReason.INCONCLUSIVE

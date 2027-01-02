"""The trace records what each read asked for, redacted and bounded."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import Field

from clanker_on_call.agent.loop import ARGUMENTS_LIMIT, investigate
from clanker_on_call.agent.models import Outcome, Report, StopReason, Turn
from clanker_on_call.config import Limits
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.tools.registry import Arguments, ToolCall, ToolSpec
from tests.fakes.model import ScriptedModel

SECRET = "s3cret-token-value-123"


class QueryArguments(Arguments):
    query: str = Field(max_length=5000)


def registry():
    spec = ToolSpec("loki_query", "logs", QueryArguments)
    return {spec.name: SimpleNamespace(spec=spec, execute=AsyncMock(return_value={"entries": []}))}


def test_arguments_are_traced_redacted_and_bounded():
    report = Report(conclusion="Quiet", confidence="low", narrative="No errors.", remediation="None.",
                    evidence_ids=["a"])
    model = ScriptedModel(
        Turn((ToolCall("a", "loki_query", {"query": f'{{app="jellyfin"}} |= "{SECRET}"'}),
              ToolCall("b", "loki_query", {"query": "x" * 2000})), 1, 1),
        Turn(Outcome(StopReason.COMPLETED, report, "done"), 1, 1))
    events = []
    asyncio.run(investigate(Incident("manual", "jellyfin", "check"), model=model, registry=registry(),
                            policy=GuideReads(), limits=Limits(), trace=events.append, secrets=(SECRET,)))
    calls = [event for event in events if event.get("tool") == "loki_query"]
    assert calls[0]["arguments"]["query"].startswith('{app="jellyfin"}') and SECRET not in str(calls[0])
    assert isinstance(calls[1]["arguments"], str) and len(calls[1]["arguments"]) <= ARGUMENTS_LIMIT + 2

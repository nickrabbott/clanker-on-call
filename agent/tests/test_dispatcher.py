import asyncio
from unittest.mock import patch

import pytest

from clanker_on_call.config import Limits
from clanker_on_call.policies.permissions import DenyAllPolicy
from clanker_on_call.tools.dispatcher import dispatch
from clanker_on_call.tools.registry import Arguments, Observation, ToolCall
from tests.fakes.policies import AllowAllPolicy


@pytest.fixture
def execute_spy(jellyfin_tool):
    with patch.object(jellyfin_tool, "execute", wraps=jellyfin_tool.execute) as spy:
        yield spy


def run_health_check(tool, incident, policy):
    call = ToolCall("health-1", "get_jellyfin_health", {})
    return asyncio.run(dispatch(
        call,
        incident=incident,
        registry={tool.spec.name: tool},
        policy=policy,
        limits=Limits(),
    ))


def test_denied_tool_never_executes(stale_guide, jellyfin_tool, execute_spy):
    result = run_health_check(jellyfin_tool, stale_guide, DenyAllPolicy())

    execute_spy.assert_not_called()
    assert result == Observation("health-1", error="Permission Denied: Deny all policy")


def test_allowed_tool_executes_once(stale_guide, jellyfin_tool, execute_spy):
    result = run_health_check(jellyfin_tool, stale_guide, AllowAllPolicy())

    execute_spy.assert_awaited_once_with(Arguments())
    assert result == Observation("health-1", data={"healthy": True})


def test_dispatcher_cancels_stalled_read(stale_guide, jellyfin_tool, execute_spy, monkeypatch):
    monkeypatch.setenv("CLANKER_TOOL_TIMEOUT_SECONDS", "15")
    cancelled = False

    async def stall(arguments):
        nonlocal cancelled
        try:
            await asyncio.sleep(3)
        except asyncio.CancelledError:
            cancelled = True
            raise

    execute_spy.side_effect = stall
    result = asyncio.run(dispatch(
        ToolCall("slow-1", jellyfin_tool.spec.name, {}),
        incident=stale_guide,
        registry={jellyfin_tool.spec.name: jellyfin_tool},
        policy=AllowAllPolicy(),
        limits=Limits(tool_timeout_seconds=1),
    ))

    assert cancelled
    assert result == Observation("slow-1", error="Operation timed out")

import asyncio

import pytest
from pydantic import ValidationError

from clanker_on_call.tools.registry import Arguments, Registry, ToolCall
from tests.fakes.tools import FakeJellyfinHealthTool


@pytest.mark.parametrize("healthy", [True, False])
def test_jellyfin_health(healthy):
    tool = FakeJellyfinHealthTool(healthy=healthy)
    assert asyncio.run(tool.execute(Arguments())) == {"healthy": healthy}


@pytest.mark.parametrize("healthy", [True, False])
def test_registry_resolves_tool(healthy):
    tool = FakeJellyfinHealthTool(healthy=healthy)
    registry: Registry = {tool.spec.name: tool}
    call = ToolCall("call-001", "get_jellyfin_health", {})

    requested_tool = registry[call.name]
    arguments = requested_tool.spec.input_model.model_validate(call.arguments)
    assert asyncio.run(requested_tool.execute(arguments)) == {"healthy": healthy}


def test_tool_rejects_unexpected_arguments(jellyfin_tool):
    with pytest.raises(ValidationError) as exc:
        jellyfin_tool.spec.input_model.model_validate({"unexpected": "value"})
    assert exc.value.errors()[0]["type"] == "extra_forbidden"

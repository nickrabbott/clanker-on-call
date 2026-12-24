import asyncio
import json

from pydantic import ValidationError

from clanker_on_call.config import Limits
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import Policy
from clanker_on_call.tools.registry import Observation, Registry, ToolCall


async def dispatch(
    call: ToolCall, *, incident: Incident, registry: Registry, policy: Policy, limits: Limits
) -> Observation:
    """Execute one authorized operation within the caller's remaining time.

    Resolve the name, validate inputs, authorize, bound execution, sanitize and
    trace the outcome. Return a correlated observation even for denied calls.
    The caller owns cumulative budgets across calls and turns.
    """
    requested_tool = registry.get(call.name)
    if requested_tool is None:
        return Observation(
            call_id=call.id,
            error=f"Unknown tool: {call.name}"
        )

    # validate tool arguments
    try:
        arguments = requested_tool.spec.input_model.model_validate(call.arguments)
    except ValidationError:
        return Observation(
            call_id=call.id,
            error="Invalid tool arguments",
        )

    # consult policy
    policy_decision = policy.evaluate(
        incident=incident,
        tool_spec=requested_tool.spec,
        arguments=arguments
    )
    if policy_decision.allowed is not True:
        reason = policy_decision.reason or "Operation not permitted"
        return Observation(
            call_id=call.id,
            error=f"Permission Denied: {reason}"
        )

    # tool execution
    try:
        async with asyncio.timeout(limits.tool_timeout_seconds):
            tool_result = await requested_tool.execute(arguments)
            size = len(json.dumps(tool_result, ensure_ascii=False, allow_nan=False).encode())
    except TimeoutError:
        return Observation(
            call_id=call.id,
            error="Operation timed out"
        )
    except Exception:
        return Observation(
            call_id=call.id,
            error=f"Unknown exception: call {call.name} failed",
        )

    if size > limits.max_result_bytes:
        return Observation(call.id, error="Result exceeds byte limit", truncated=True)
    return Observation(call.id, data=tool_result)

"""One bounded investigation. No side effects beyond reads, inference and tracing."""

import asyncio
import logging
import re
import time
from collections.abc import Callable

from clanker_on_call.agent.context import build_context
from clanker_on_call.agent.models import Model, Outcome, StopReason
from clanker_on_call.config import Limits
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import Policy
from clanker_on_call.tools.dispatcher import dispatch
from clanker_on_call.tools.evidence import snapshot
from clanker_on_call.tools.registry import Observation, Registry


async def investigate(
    incident: Incident, *, model: Model, registry: Registry, policy: Policy, limits: Limits,
    guidance: str = "", secrets: tuple[str, ...] = (),
    trace: Callable[[dict], None] = lambda event: None,
) -> Outcome:
    observations: list[Observation] = []
    specs = tuple(tool.spec for tool in registry.values())
    seen: set[str] = set()
    exhausted = Outcome(StopReason.BUDGET_EXHAUSTED)
    try:
        async with asyncio.timeout(limits.deadline_seconds):
            for number in range(1, limits.max_turns + 1):
                turn = await model.generate(
                    build_context(incident, tuple(observations), guidance=guidance,
                                  xmltv_available="get_xmltv_coverage" in registry), specs,
                    max_output_tokens=limits.max_output_tokens,
                )
                trace({"turn": number, "input": turn.input_tokens, "output": turn.output_tokens})
                calls = turn.decision
                if isinstance(calls, Outcome):
                    if calls.reason == StopReason.COMPLETED:
                        ids = {o.call_id for o in observations if o.error is None}
                        if not calls.report or not calls.report.evidence_ids or not set(calls.report.evidence_ids) <= ids:
                            return Outcome(StopReason.INCONCLUSIVE)
                    return calls
                if len(seen) + len(calls) > limits.max_calls or number == limits.max_turns:
                    return exhausted
                if not calls or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", c.id) for c in calls):
                    return Outcome(StopReason.ERROR)
                if len({c.id for c in calls} - seen) != len(calls):
                    return Outcome(StopReason.ERROR)
                for call in calls:
                    seen.add(call.id)
                    start = time.monotonic()
                    observation = await dispatch(
                        call, incident=incident, registry=registry, policy=policy, limits=limits,
                    )
                    observations.append(observation)
                    evidence = snapshot(call.name, observation, secrets)
                    failed = isinstance(observation.data, dict) and bool(observation.data.get("error"))
                    trace({**({"evidence": evidence} if evidence else {}),
                           "read_failed": failed,
                           "tool": call.name if call.name in registry else "unknown",
                           "id": call.id, "error": observation.error if call.name in registry else "Unknown tool",
                           "truncated": observation.truncated,
                           "ms": round(1000 * (time.monotonic() - start))})
    except TimeoutError:
        return exhausted
    except Exception as error:
        logging.error("Investigation stopped (%s)", type(error).__name__)
        return Outcome(StopReason.ERROR)
    return exhausted

"""One bounded investigation using the granted capabilities."""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable

from clanker_on_call.agent.context import build_context
from clanker_on_call.agent.models import Model, Outcome, Rejection, StopReason
from clanker_on_call.config import Limits
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import Policy
from clanker_on_call.tools.dispatcher import dispatch
from clanker_on_call.tools.evidence import snapshot
from clanker_on_call.tools.registry import Observation, Registry, ToolCall
from clanker_on_call.tools.sanitize import clean

# Enough IDs for any investigation within the default call budget.
CITABLE_LIMIT = 60
# Enough to see what was asked, such as a path, query or time range, without storing large model output.
ARGUMENTS_LIMIT = 600


def asked(call: ToolCall, secrets: tuple[str, ...]) -> dict | str:
    """The call's arguments, redacted, or the start of their JSON when they are large."""
    arguments = clean(call.arguments, secrets)
    text = json.dumps(arguments, ensure_ascii=False)
    return arguments if len(text) <= ARGUMENTS_LIMIT else text[:ARGUMENTS_LIMIT] + " …"


async def investigate(
    incident: Incident, *, model: Model, registry: Registry, policy: Policy, limits: Limits,
    guidance: str = "", secrets: tuple[str, ...] = (), homelab: str = "",
    trace: Callable[[dict], None] = lambda event: None,
) -> Outcome:
    observations: list[Observation] = []
    specs = tuple(tool.spec for tool in registry.values())
    seen: set[str] = set()
    exhausted = Outcome(StopReason.BUDGET_EXHAUSTED)
    # A rejected report is answered with the reason so the model can correct it, at most this many times.
    corrections = 2

    def reject(call_ids: tuple[str, ...], reason: str) -> None:
        # Evidence rejections name the observations the report can cite, in the order they arrived.
        # Other rejections keep their reason unchanged. Rejections carry an error, so they never appear.
        if "evidence_ids" in reason:
            citable = [o.call_id for o in observations if o.error is None][-CITABLE_LIMIT:]
            if citable:
                reason += f". IDs you can cite: {', '.join(citable)}. Cite the ones your report relies on"
        for call_id in call_ids:
            observations.append(Observation(call_id, error=f"Report rejected: {reason}. Fix it and call submit_report again."))
            trace({"read_failed": False, "tool": "submit_report", "id": call_id, "error": f"Report rejected: {reason}",
                   "truncated": False, "ms": 0})

    try:
        async with asyncio.timeout(limits.deadline_seconds):
            for number in range(1, limits.max_turns + 1):
                turn = await model.generate(
                    build_context(incident, tuple(observations), guidance=guidance, homelab=homelab,
                                  xmltv_available="get_xmltv_coverage" in registry), specs,
                    max_output_tokens=limits.max_output_tokens,
                )
                trace({"turn": number, "input": turn.input_tokens, "output": turn.output_tokens})
                calls = turn.decision
                if isinstance(calls, Outcome) and calls.reason == StopReason.COMPLETED:
                    ids = {o.call_id for o in observations if o.error is None}
                    cited = set(calls.report.evidence_ids) if calls.report else set()
                    if calls.report and cited and cited <= ids:
                        return calls
                    reason = ("evidence_ids must list at least one successful observation" if not cited else
                              f"evidence_ids not among successful observations: {', '.join(sorted(cited - ids))[:300]}")
                    calls = Rejection((calls.call_id,) if calls.call_id else (), reason)
                if isinstance(calls, Rejection):
                    if corrections == 0 or not calls.call_ids or number == limits.max_turns:
                        return Outcome(StopReason.INCONCLUSIVE)
                    corrections -= 1
                    reject(calls.call_ids, calls.reason)
                    continue
                if isinstance(calls, Outcome):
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
                           **({"arguments": asked(call, secrets)} if call.name in registry and call.arguments else {}),
                           "id": call.id, "error": observation.error if call.name in registry else "Unknown tool",
                           "truncated": observation.truncated,
                           "ms": round(1000 * (time.monotonic() - start))})
    except TimeoutError:
        return exhausted
    except Exception as error:
        logging.error("Investigation stopped (%s)", type(error).__name__)
        return Outcome(StopReason.ERROR)
    return exhausted

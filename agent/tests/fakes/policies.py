"""Unconditional grants for isolated tests only."""

from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import PolicyDecision
from clanker_on_call.tools.registry import Arguments, ToolSpec


class AllowAllPolicy:
    def evaluate(self, incident: Incident, tool_spec: ToolSpec, arguments: Arguments) -> PolicyDecision:
        return PolicyDecision(
            allowed=True,
            reason="Allow all policy"
        )

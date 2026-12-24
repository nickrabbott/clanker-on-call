"""Authorization belongs to the application, including for reads."""

from dataclasses import dataclass
from typing import Protocol

from clanker_on_call.incidents.models import Incident
from clanker_on_call.tools.registry import Arguments, ToolSpec


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str | None = None


class Policy(Protocol):
    def evaluate(self, incident: Incident, tool_spec: ToolSpec, arguments: Arguments) -> PolicyDecision:
        """Require an explicit grant for the capability, target and requested scope."""
        ...


class DenyAllPolicy:
    def evaluate(self, incident: Incident, tool_spec: ToolSpec, arguments: Arguments) -> PolicyDecision:
        return PolicyDecision(
            allowed=False,
            reason="Deny all policy"
        )


class GuideReads:
    """Explicit diagnostic capabilities. No MCP discovery or write operations."""

    names = frozenset({
        "get_jellyfin_health", "get_jellyfin_guide_coverage", "get_jellyfin_refresh_status",
        "get_hdhomerun_health", "get_truenas_health", "get_truenas_apps", "get_truenas_app_updates",
        "get_xmltv_coverage", "get_export_status", "get_export_logs",
    })

    def evaluate(self, incident: Incident, tool_spec: ToolSpec, arguments: Arguments) -> PolicyDecision:
        return PolicyDecision(tool_spec.name in self.names, "Outside guide diagnostics")

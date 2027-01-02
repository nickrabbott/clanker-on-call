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
        "get_jellyfin_external_health", "get_jellyfin_playback", "get_jellyfin_recordings", "get_jellyfin_health", "get_jellyfin_guide_coverage", "get_jellyfin_refresh_status",
        "get_hdhomerun_health", "get_npm_admin_health", "get_npm_proxy_health",
        "get_grafana_health", "get_loki_health", "get_cloudflared_health", "get_calibre_web_health",
        "get_pihole_dns", "get_pihole_stats", "get_truenas_vms", "get_truenas_pools", "get_truenas_health", "get_truenas_apps", "get_truenas_app_updates",
        "get_truenas_app_status", "get_truenas_app_update_details", "get_truenas_job_status",
        "get_xmltv_coverage", "get_export_status", "get_export_logs", "get_ubuntu_host",
        # Broad read-only diagnostics on the Ubuntu VM. The server enforces paths and redaction.
        "ubuntu_journal", "ubuntu_journal_span", "ubuntu_list_units", "ubuntu_unit_details", "ubuntu_read_file",
        "ubuntu_file_info", "ubuntu_list_dir", "ubuntu_disk_usage", "ubuntu_packages", "ubuntu_package_owner",
        "ubuntu_processes", "ubuntu_resources", "ubuntu_network", "ubuntu_connections", "ubuntu_mounts",
        "ubuntu_resolve",
        # Grafana API, GET only with a Viewer token. Reviewed reads in services/grafana_reads.py.
        "grafana_get",
        # Nginx Proxy Manager API, GET only after a fixed login. Reviewed reads in services/npm_reads.py.
        "npm_get",
        # Pi-hole v5, fixed read commands with query strings built in code.
        "pihole_get",
        # Jellyfin API, GET only. Reviewed reads and parameters in services/jellyfin_reads.py.
        "jellyfin_get",
        # TrueNAS REST, GET only. Credential endpoints refused and secret fields redacted in the client.
        "truenas_get",
        # Loki's read API: any LogQL query within time, entry and size bounds.
        "loki_labels", "loki_query",
        # Prometheus's query API: metric discovery and PromQL over at most 30 days.
        "prometheus_metrics", "prometheus_query",
    })

    def evaluate(self, incident: Incident, tool_spec: ToolSpec, arguments: Arguments) -> PolicyDecision:
        return PolicyDecision(tool_spec.name in self.names, "Outside guide diagnostics")


class RemediationPolicy(GuideReads):
    """Additional grant for one monitor investigation, never manual requests."""

    def __init__(self, run_id: str, resource: str):
        self.resource = resource
        self.run_id = run_id

    def evaluate(self, incident: Incident, tool_spec: ToolSpec, arguments: Arguments) -> PolicyDecision:
        if tool_spec.name in self.names:
            return super().evaluate(incident, tool_spec, arguments)
        allowed = (incident.source == "monitor" and incident.resource == self.resource
                   and (incident.resource, tool_spec.name) in {("jellyfin-guide", "refresh_jellyfin_guide"),
                                                          ("jellyfin", "redeploy_jellyfin"),
                                                          ("truenas-vms", "start_truenas_vm")}
                   and str(incident.id) == self.run_id)
        return PolicyDecision(allowed, "Outside authorized monitor investigation")

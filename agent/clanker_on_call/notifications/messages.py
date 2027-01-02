"""Concise phone-friendly summaries. Keep diagnostic payloads in the dashboard."""

import json
import re
from datetime import UTC

from clanker_on_call.incidents.models import CheckIncident, OpeningReason
from clanker_on_call.monitoring.measurements import CONDITIONS, decode, describe
from clanker_on_call.notifications import Notification
from clanker_on_call.tools.sanitize import redact


CHECKS = {
    "jellyfin-external": ("Jellyfin HTTPS", "Compare direct health and check DNS, TLS and proxy routing."),
    "jellyfin": ("Jellyfin", "Check Jellyfin health and connectivity."),
    "jellyfin-guide": ("Jellyfin guide", "Compare XMLTV coverage with Jellyfin and check the last guide refresh."),
    "xmltv-file": ("XMLTV file", "Check the last Ubuntu export and the mounted guide file."),
    "truenas-pools": ("TrueNAS pools", "Check pool status, failed or removed disks, resilver progress and free space."),
    "truenas-vms": ("TrueNAS VMs", "Check the VM power state and confirm whether downtime is intentional."),
    "ubuntu-host": ("Ubuntu host", "Check disk space, memory, failed systemd units and time sync on the VM."),
    "ubuntu-mcp": ("Ubuntu MCP", "Check VM power, network connectivity and MCP authentication."),
    "export": ("Ubuntu export", "Check the export timer, last run and NFS mount."),
    "truenas": ("TrueNAS", "Check API connectivity and TLS identity."),
    "hdhomerun": ("HDHomeRun", "Check device reachability and tuner discovery."),
    "cloudflared": ("Cloudflare Tunnel", "Check the cloudflared container, outbound internet access and the tunnel in the Cloudflare dashboard. External routes may be unreachable."),
    "calibre-web": ("Calibre-Web", "Check the Calibre-Web Automated container and its library mount."),
    "pihole": ("Pi-hole DNS", "Check the Pi-hole host, the FTL service and upstream DNS. Clients may fail to resolve names."),
    "pihole-blocking": ("Pi-hole blocking", "Check whether blocking was paused and whether the blocklist update (gravity) is running."),
    "grafana": ("Grafana", "Check the Grafana container and its database. Dashboards and alerting may be unavailable."),
    "loki": ("Loki", "Check the Loki container, storage and readiness. Log queries and ingestion may be unavailable."),
    "prometheus": ("Prometheus", "Check the Prometheus app, its storage and readiness. Metric history may be unavailable."),
    "metrics-fresh": ("Metrics", "Check the Alloy service on the named host and its remote write to Prometheus. Investigations see no recent metrics from it."),
    "logs-fresh": ("Logs", "Check the log shipper for the named job (Alloy on TrueNAS, or Promtail) and Loki ingestion. Investigations see no recent logs from it."),
    "npm-admin": ("NPM admin", "Check the Nginx Proxy Manager container and admin port. Proxied routes may still work."),
    "npm-proxy": ("NPM proxy", "Check the NPM container, port 443, the proxy host entry and certificate renewal."),
}
REASONS = {
    OpeningReason.FAILURE: "Repeated failed checks.",
    OpeningReason.UNKNOWN: "Repeated inconclusive checks. Service health is unknown.",
    OpeningReason.NO_HEALTHY_SAMPLE: "No healthy sample across repeated checks.",
}


def _steps(text: str) -> list[str]:
    """Split a recommendation into its list items, or paragraphs when it has none."""
    items = re.split(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+", text)
    items = [item.strip() for item in items if item.strip()]
    if len(items) > 1 or re.match(r"\s*(?:[-*•]|\d+[.)])\s+", text):
        return items
    return [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]


def _measurement(detail: str) -> str:
    """Forward only recognizable check measurements, never arbitrary exceptions."""
    if re.fullmatch(
        r"(?:[0-9.]+ h minimum · [0-9.]+ h target · [0-9]+ channels|"
        r"(?:Healthy|Unhealthy|Degraded|[0-9]+ tuners reported) · [0-9.]+ ms)", detail
    ):
        return detail
    issues = []
    if detail.startswith("last run failed ("):
        issues.append("Last export failed")
    for problem in ("timer is not active", "share is not mounted"):
        if problem in detail.split("; "):
            issues.append(problem.capitalize())
    return " · ".join(issues)


def _evidence(event) -> str:
    """Prefer typed measurements. Events recorded before v0.7.0 only have display text."""
    keys = event.keys()
    typed = ()
    if "measurements" in keys and event["measurements"]:
        try:
            typed = decode(json.loads(event["measurements"]))
        except ValueError:
            typed = ()
    condition = event["condition"] if "condition" in keys and event["condition"] in CONDITIONS else None
    parts = []
    if condition:
        parts.append(condition)
    if typed:
        parts.append(describe(typed))
    if parts:
        return " · ".join(parts)
    return _measurement(event["detail"])


def incident_notice(incident: CheckIncident, event: str, opening, recovery, origin: str) -> Notification:
    name, hint = CHECKS.get(incident.check, (incident.check, "Review the incident timeline."))
    resolved = event == "resolved"
    when = incident.resolved_at if resolved else incident.opened_at
    priority = opening["priority"].capitalize() + " priority · " if opening else ""
    lines = [priority + ("Recovery confirmed." if resolved else REASONS[incident.opening_reason])]
    if incident.check == "truenas" and opening and "TrueNAS certificate fingerprint mismatch" in opening["detail"]:
        lines.append("TrueNAS certificate fingerprint mismatch. Verify the certificate on the NAS.")
    if opening and (value := _evidence(opening)):
        lines.append(("At opening · " if resolved else "") + value)
    if resolved:
        if recovery and (value := _evidence(recovery)):
            lines.append("At recovery · " + value)
        minutes = int((when - incident.opened_at).total_seconds() // 60)
        duration = f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"
        lines.append(f"{incident.streak} consecutive healthy checks. Open for {duration if minutes else 'under a minute'}.")
    else:
        lines.append(hint)
    lines.append(f"{when.astimezone(UTC):%b %d, %H:%M UTC} · Incident {str(incident.id)[:8]}")
    icon = "🟢" if resolved else "🔴" if incident.opening_reason == OpeningReason.FAILURE else "🟠"
    return Notification(
        title=f"{icon} {name} · {event.upper()}",
        body="\n".join(lines),
        url=f"{origin}/incidents/{incident.id}" if origin else None,
    )


def investigation_notice(run_id, incident_id, report: dict, origin: str, refresh: str | None = None,
                         redeploy: str | None = None, vm_start: str | None = None) -> Notification:
    sections = []
    if vm_start:
        outcome = "unconfirmed" if vm_start == "reserved" else vm_start
        sections.append(f"TrueNAS VM start · {outcome}. Monitoring verifies power state separately.")
    if redeploy:
        outcome = "unconfirmed" if redeploy == "reserved" else redeploy
        sections.append(f"Jellyfin redeploy · {outcome}. Check the incident timeline.")
    if refresh:
        outcome = "unconfirmed" if refresh == "reserved" else refresh
        sections.append(f"Jellyfin guide refresh · {outcome}. Monitoring verifies recovery separately.")
    seen = set()
    confidence = report.get("confidence")
    fields = (
        (("conclusion", "Conclusion", 450), ("remediation", "Recommended action", 500))
        if "conclusion" in report else
        # Reports stored before the narrative format.
        (("summary", "Findings", 450), ("recommendation", "Recommended action", 350), ("hypothesis", "Assessment", 250))
    )
    def tidy(raw: str) -> str:
        text = " ".join(redact(raw).split())
        text = re.sub(r"(?i)https?://\S+", "[link omitted]", text)
        return re.sub(r"\s*\(call_[\w-]+\)|\bcall_[\w-]+", "", text).strip()

    for field, label, limit in fields:
        text = tidy(report.get(field) or "")
        if not text or text.casefold() in seen:
            continue
        seen.add(text.casefold())
        if len(text) > limit:
            # Never cut a proposed action in half and omit its conditions.
            if field in ("recommendation", "remediation"):
                steps = [tidy(step) for step in _steps(report.get(field) or "")]
                first = steps[0] if steps else ""
                if first and len(first) <= limit - 60:
                    rest = len(steps) - 1
                    more = f"{rest} more step{'s' if rest != 1 else ''}" if rest else "Details"
                    text = f"{first}\n{more} in the dashboard."
                else:
                    text = "Review the full recommendation in the dashboard."
            else:
                text = text[:limit].rsplit(" ", 1)[0] + "…"
        if field == "conclusion" and confidence in ("high", "medium", "low"):
            label = f"{label} · {confidence} confidence"
        sections.append(f"{label}\n{text}")
    reference = f"Report {str(run_id)[:8]}"
    if incident_id:
        reference += f" · Incident {str(incident_id)[:8]}"
    return Notification(
        title="🔎 Investigation completed",
        body="\n\n".join([*sections, reference]),
        url=f"{origin}/investigations/{run_id}" if origin else None,
        link_label="View investigation",
    )

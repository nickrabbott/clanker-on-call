"""Small dashboard snapshots. Never copy arbitrary response fields or logs."""

import json
import re

from clanker_on_call.tools.registry import Observation
from clanker_on_call.tools.sanitize import clean

FIELDS = {
    "get_truenas_vms": ("count", "status_code", "code"),
    "get_truenas_pools": ("count", "status_code", "code"),
    "get_truenas_app_status": ("name", "state", "human_version", "status_code"),
    "get_truenas_app_update_details": ("name", "human_version", "upgrade_human_version", "upgrade_available",
                                       "image_updates_available", "latest_version", "status_code"),
    "get_truenas_job_status": ("job_id", "method", "state", "status_code"),
    "get_jellyfin_external_health": ("healthy", "status_code", "duration_ms", "code"),
    "get_jellyfin_playback": ("sessions", "occupied", "status_code"),
    "get_jellyfin_recordings": ("recording", "upcoming", "scheduled", "next_start_minutes", "status_code"),
    "start_truenas_vm": ("outcome", "verification", "status_code"),
    "redeploy_jellyfin": ("outcome", "job_id", "verification", "status_code"),
    "refresh_jellyfin_guide": ("outcome", "verification", "status_code"),
    "get_truenas_health": ("healthy", "state", "code", "status_code"),
    "get_truenas_apps": ("count", "code", "status_code"),
    "get_truenas_app_updates": ("count", "code", "status_code"),
    "get_hdhomerun_health": ("healthy", "reachable", "tuner_count", "status_code", "duration_ms"),
    "get_grafana_health": ("healthy", "reachable", "database", "version", "status_code", "duration_ms", "code"),
    "get_cloudflared_health": ("healthy", "reachable", "tunnel_status", "edge_connections", "status_code",
                               "duration_ms", "code"),
    "get_calibre_web_health": ("healthy", "reachable", "status_code", "duration_ms", "code"),
    "get_pihole_dns": ("healthy", "reachable", "local_ok", "upstream_ok", "upstream_ms", "upstream_rcode",
                       "blocking_ok", "code"),
    "get_pihole_stats": ("healthy", "reachable", "blocking", "blocking_timer", "queries", "blocked", "window",
                         "percent_blocked", "list_domains", "gravity_age_days", "status_code", "code"),
    "get_loki_health": ("healthy", "reachable", "status_code", "duration_ms", "code"),
    "get_npm_admin_health": ("healthy", "reachable", "version", "status_code", "duration_ms", "code"),
    "get_npm_proxy_health": ("healthy", "reachable", "cert_days", "cert_min_days", "tls_version",
                             "duration_ms", "code"),
    "get_jellyfin_health": ("healthy", "status_code", "duration_ms"),
    "get_ubuntu_host": ("uptime_seconds", "cpus", "memory_available_percent", "swap_used_percent",
                        "system_state", "failed_units", "reboot_required", "time_synchronized", "revision", "code"),
    "get_export_status": ("active_state", "result", "exit_code", "timer_active",
                          "timer_enabled", "share_mounted", "last_finished", "next_run"),
    "get_jellyfin_refresh_status": ("State", "CurrentProgressPercentage"),
    "get_jellyfin_guide_coverage": ("observed_at",),
    "get_xmltv_coverage": ("observed_at",),
}


def snapshot(tool: str, observation: Observation, secrets: tuple[str, ...]) -> dict:
    data = observation.data
    if tool not in FIELDS or observation.error or observation.truncated or not isinstance(data, dict):
        return {}
    fields = {}

    def select(source, keys):
        if isinstance(source, dict):
            for key in keys:
                value = source.get(key)
                if isinstance(value, (bool, int, float)):
                    fields[key] = value
                elif isinstance(value, str) and len(value) <= 64 and re.fullmatch(r"[\w .:+%-]+", value):
                    fields[key] = value

    select(data, FIELDS[tool])
    if tool == "get_jellyfin_refresh_status":
        select(data.get("LastExecutionResult"), ("Status", "StartTimeUtc", "EndTimeUtc"))
    if tool.endswith("_coverage") and isinstance(data.get("channels"), dict):
        for channel, row in data["channels"].items():
            if isinstance(row, dict) and re.fullmatch(r"[0-9.-]{1,12}", str(channel)):
                hours = row.get("coverage_hours")
                if type(hours) in (int, float):
                    fields[f"Channel {channel}"] = f"{hours} h"
    result = clean(fields, secrets)
    return result if len(json.dumps(result).encode()) <= 2048 else {}

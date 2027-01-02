"""Local preflight and operator CLI. Never start polling or a model session."""

import json
import os
import re
import sqlite3
import sys
import time
from dataclasses import asdict

from pydantic import PositiveFloat, PositiveInt, TypeAdapter, ValidationError

from clanker_on_call.settings_file import describe
from clanker_on_call.config import (
    CONFIRMATION_SECONDS, DEFAULT_DAILY_RUNS, Limits, SettingError, get_setting, homelab_context, load_schedule,
    tool_factories,
)
from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.tools.dispatcher import dispatch
from clanker_on_call.tools.registry import Observation, ToolCall
from clanker_on_call.tools.sanitize import clean


async def _probe(name, factory, arguments, limits):
    tool = factory()
    return await dispatch(
        ToolCall("cli-1", name, arguments),
        incident=Incident("cli", "tv-guide", "Operator diagnostic"),
        registry={tool.spec.name: tool}, policy=GuideReads(), limits=limits,
    )


def _summary(name: str, observation: Observation, hours: float) -> tuple[bool, str]:
    """Render only known, non-sensitive fields. Never print raw service errors or logs."""
    if observation.error:
        return False, observation.error
    data = observation.data
    if name == "get_export_logs" and isinstance(data, str):
        return True, f"{len(data.splitlines())} lines withheld"
    if not isinstance(data, dict):
        return False, "Unexpected response"
    status = data.get("status_code")
    service = "HDHomeRun" if name == "get_hdhomerun_health" else "Jellyfin"
    if name.startswith("get_npm_"):
        service = "Nginx Proxy Manager"
    if name == "get_grafana_health":
        service = "Grafana"
    if name == "get_loki_health":
        service = "Loki"
    if name == "get_cloudflared_health":
        service = "Cloudflare API"
    if name == "get_pihole_dns":
        service = "Pi-hole DNS"
    if name == "get_pihole_stats":
        service = "Pi-hole API"
    if name == "get_calibre_web_health":
        service = "Calibre-Web"
    if name.startswith("get_truenas_"):
        service = "TrueNAS"
        if not data.get("error"):
            if name == "get_truenas_pools":
                unhealthy = [p for p in data["pools"] if p["status"] != "ONLINE" or not p["healthy"]]
                return not (unhealthy or data["missing"]), (
                    f"{data['count']} pools, {len(unhealthy)} unhealthy, {len(data['missing'])} missing")
            if name == "get_truenas_vms":
                return not data["missing"], f"{data['count']} VMs, {len(data['missing'])} missing"
            if name == "get_truenas_health":
                return data["healthy"], data["state"]
            label = "apps with updates" if name == "get_truenas_app_updates" else "installed apps"
            return True, f"{data['count']} {label}"
    if data.get("error"):
        if type(status) is int and status != 200:
            return False, f"HTTP {status}"
        if data.get("code") == "mcp_read" and re.fullmatch(
            r"MCP (HTTP [0-9]{3}|connection failed|timed out|initialization or read failed)", str(data["error"])
        ):
            return False, data["error"]
        return False, {
            "pin_mismatch": "TrueNAS certificate fingerprint mismatch",
            "xmltv_missing": "Check XMLTV_PATH and mount",
            "xmltv_denied": "Check XMLTV read permissions",
            "xmltv_invalid": "Check XMLTV format and GUIDE_CHANNELS",
            "guide_invalid": "Check Jellyfin channel mapping and GUIDE_CHANNELS",
            "service_timeout_error": f"{service} request timed out",
            "service_connection_error": f"{service} connection failed",
            "tls_cert_expired": "Certificate expired",
            "tls_cert_not_yet_valid": "Certificate not yet valid",
            "tls_hostname_mismatch": "Certificate does not match the configured hostname",
            "tls_untrusted": "Certificate not trusted",
            "tls_unrecognized_name": "Proxy does not serve the configured hostname",
            "tls_handshake_failed": "TLS handshake failed",
            "tls_invalid": "Unreadable certificate expiry",
        }.get(data.get("code"), "Service read failed (check connectivity and permissions)")
    if name == "get_hdhomerun_health":
        return data.get("healthy") is True, f"{data['tuner_count']} tuners reported"
    if name == "get_grafana_health":
        version = f", version {data['version']}" if data.get("version") else ""
        return data.get("healthy") is True, ("Database OK" if data.get("healthy") else "Database failing") + version
    if name == "get_pihole_dns":
        parts = ["pi.hole answered" if data.get("local_ok") else "pi.hole not answered",
                 "upstream resolving" if data.get("upstream_ok") else "upstream not resolving"]
        if data.get("blocking_ok") is not None:
            parts.append("blocking effective" if data["blocking_ok"] else "test domain not blocked")
        return data.get("healthy") is True, ", ".join(parts)
    if name == "get_pihole_stats":
        return data.get("healthy") is True, (f"Blocking {data['blocking']}, {data['list_domains']} list domains, "
                                             f"{data['percent_blocked']:g}% blocked")
    if name == "get_cloudflared_health":
        count = data["edge_connections"]
        noun = "edge connection" if count == 1 else "edge connections"
        return data.get("healthy") is True, f"Tunnel {data['tunnel_status']}, {count} {noun}"
    if name == "get_calibre_web_health":
        return data.get("healthy") is True, "Login page served" if data.get("healthy") else f"HTTP {status}"
    if name == "get_loki_health":
        return data.get("healthy") is True, "Ready" if data.get("healthy") else "Not ready"
    if name == "get_npm_admin_health":
        version = f", version {data['version']}" if data.get("version") else ""
        return data.get("healthy") is True, ("Status OK" if data.get("healthy") else "Status not OK") + version
    if name == "get_npm_proxy_health":
        return data.get("healthy") is True, f"Certificate {data['cert_days']:g} d left, {data['cert_min_days']:g} d target"
    if name == "get_jellyfin_recordings":
        soon = f", next in {data['next_start_minutes']:g} min" if data.get("next_start_minutes") is not None else ""
        return True, f"{data['recording']} recording, {data['upcoming']} starting within {data['horizon_minutes']} min{soon}"
    if name == "get_jellyfin_playback":
        return True, f"{data['occupied']} occupied of {data['sessions']} sessions"
    if name in ("get_jellyfin_health", "get_jellyfin_external_health"):
        return data.get("healthy") is True, f"HTTP {status}" if type(status) is int else "No HTTP status"
    if name == "get_jellyfin_refresh_status":
        if not data.get("State"):
            return False, "Missing task state"
        last = data.get("LastExecutionResult") or {}
        if last.get("Status") in ("Failed", "Aborted", "Cancelled"):
            return False, "Task readable, last refresh unsuccessful"
        return True, "Authenticated task read"
    if name == "get_ubuntu_host":
        state = data.get("system_state") or "unknown"
        revision = data.get("revision") or "unrecorded"
        return state == "running", f"systemd {state}, {data.get('failed_units')} failed units, MCP at {revision}"
    if name.startswith(("ubuntu_", "loki_", "prometheus_", "truenas_get", "jellyfin_get", "grafana_get", "npm_get", "pihole_get")):
        # Broad readers: a successful read is the check. Content is evidence, not a verdict.
        return "error" not in data, data.get("error") or "Reader answered"
    if name == "get_export_status":
        if not {"active_state", "result", "timer_active", "share_mounted", "exit_code", "last_finished"} <= data.keys():
            return False, "Incomplete MCP status"
        problems = []
        if data["share_mounted"] is not True:
            problems.append("share unavailable")
        if data["timer_active"] is not True:
            problems.append("timer inactive")
        if data["active_state"] != "activating" and data["result"] != "success":
            problems.append("last export failed")
        return not problems, ", ".join(problems) or "MCP status read, timer active, share mounted"
    channels = data.get("channels", {})
    if not channels:
        return False, "No channels returned"
    minimum = min(item["coverage_hours"] for item in channels.values())
    return minimum >= hours, f"{len(channels)} channels, shortest {minimum:g}h (target {hours:g}h)"


def _storage_check():
    history = History(get_setting("CLANKER_DATA", "./data"))
    with history.connect() as db:
        db.execute("INSERT INTO snapshots(at,checks,fingerprint) VALUES(0,'[]','')")
        db.rollback()


def _model_check():
    from clanker_on_call.config import model_provider
    try:
        if model_provider() == "openai":
            from clanker_on_call.providers.chatgpt import status
            get_setting("OPENAI_MODEL")
            ok, detail = status()
            return ("OK" if ok else "FAIL"), detail
    except (SettingError, OSError, ValueError) as error:
        return "FAIL", str(error) if isinstance(error, SettingError) else "Unreadable session"
    auto = get_setting("CLANKER_AUTO", "false").lower() == "true"
    missing = []
    for key in ("ANTHROPIC_MODEL", "ANTHROPIC_API_KEY"):
        try:
            get_setting(key)
        except SettingError:
            missing.append(key)
    if missing:
        return ("FAIL" if auto else "SKIP"), "Missing or unreadable " + ", ".join(missing)
    return "OK", "Settings present, inference skipped"


async def _doctor(factories, limits):
    failed = False

    def show(state, label, detail):
        nonlocal failed
        failed |= state == "FAIL"
        # Messages may use internal setting names. Show the TOML keys people edit.
        print(f"{state:4}  {describe(label):32} {describe(detail)}", flush=True)

    print("Clanker preflight · read-only service probes · no model calls")
    if os.environ.get("CLANKER_CONFIG"):
        # Everything serve builds, so a passing doctor means serve starts.
        from clanker_on_call.config_check import check
        for level, area, message in check():
            if level != "OK":
                show(level, f"Config · {area}", message)
    try:
        _storage_check()
        show("OK", "SQLite", "Write verified and rolled back")
    except (SettingError, OSError, sqlite3.Error):
        show("FAIL", "SQLite", "Check CLANKER_DATA, permissions and available space")
    if get_setting("CLANKER_CONTEXT_DIR", ""):
        text, problems = homelab_context()
        for problem in problems:
            show("WARN", "Homelab context", problem)
        if text:
            files = text.count("\n### ") + text.startswith("### ")
            show("OK", "Homelab context", f"{files} files, {len(text.encode()) / 1024:.1f} KiB sent with every investigation")
    state, message = _model_check()
    show(state, "ChatGPT" if get_setting("MODEL_PROVIDER", "anthropic") == "openai" else "Anthropic", message)
    for name in CONFIRMATION_SECONDS:
        try:
            load_schedule(name, 3600)
        except SettingError as error:
            show("FAIL", "Schedule", str(error))
            break
    for key, default in (("CHECK_INTERVAL", "3600"), ("CLANKER_DAILY_RUNS", DEFAULT_DAILY_RUNS)):
        try:
            TypeAdapter(PositiveInt).validate_python(get_setting(key, default))
        except (ValueError, SettingError):
            show("FAIL", key, "Expected a positive integer")
    try:
        hours = TypeAdapter(PositiveFloat).validate_python(get_setting("GUIDE_MIN_DAYS", "1")) * 24
    except (ValueError, SettingError):
        show("FAIL", "GUIDE_MIN_DAYS", "Expected a positive number")
        hours = 24
    # Doctor checks that a reader answers, so it measures a small directory instead of the whole disk.
    PROBE_ARGUMENTS = {"ubuntu_disk_usage": {"path": "/etc", "depth": 0}}
    for spec, factory in factories.items():
        if any(field.is_required() for field in spec.input_model.model_fields.values()):
            show("SKIP", spec.name, "Requires arguments via tools run")
            continue
        start = time.monotonic()
        try:
            observation = await _probe(spec.name, factory, PROBE_ARGUMENTS.get(spec.name, {}), limits)
            ok, detail = _summary(spec.name, observation, hours)
        except SettingError as error:
            ok, detail = False, str(error)
        except (KeyError, ValueError, TypeError, AttributeError):
            ok, detail = False, "Invalid response or configuration"
        show("OK" if ok else "FAIL", spec.name, f"{detail} ({(time.monotonic()-start)*1000:.0f} ms)")
    if not any(spec.name == "get_xmltv_coverage" for spec in factories):
        show("SKIP", "get_xmltv_coverage", "CLANKER_INCLUDE_XMLTV is off")
    if not any(spec.name == "get_export_logs" for spec in factories):
        show("SKIP", "get_export_logs", "CLANKER_INCLUDE_LOGS is off")
    return int(failed)


async def diagnose(args) -> int:
    try:
        factories = tool_factories()
        if args.command == "tools" and args.action == "list":
            for spec in factories:
                print(f"{spec.name:32} {spec.description}")
            return 0
        limits = Limits.from_settings()
        if args.command == "doctor":
            return await _doctor(factories, limits)

        factory = next((make for spec, make in factories.items() if spec.name == args.name), None)
        if factory is None:
            print("Unknown or disabled tool. See tools list.", file=sys.stderr)
            return 2
        arguments = json.loads(args.args)
        if not isinstance(arguments, dict):
            raise ValueError
        observation = await _probe(args.name, factory, arguments, limits)
        secrets = []
        for key in ("JELLYFIN_API_KEY", "VM_MCP_TOKEN", "TRUENAS_API_KEY", "ANTHROPIC_API_KEY"):
            try:
                secrets.append(get_setting(key))
            except SettingError:
                continue
        print(json.dumps(clean(asdict(observation), tuple(secrets)), indent=2))
        return int(observation.error is not None)
    except SettingError as error:
        print(error, file=sys.stderr)
    except ValidationError:
        print("Invalid [limits] value. Expected positive integers.", file=sys.stderr)
    except ValueError:
        print("Expected --args to be a JSON object.", file=sys.stderr)
    return 2

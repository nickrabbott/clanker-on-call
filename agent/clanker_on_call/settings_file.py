"""TOML settings file, organized by service. The only source of configuration.

CLANKER_CONFIG names the file. It is the one environment variable the agent
reads. Each key maps to an internal setting name, so every loader reads
through config.get_setting(). A missing key falls back to the built-in default.

Secrets never appear in the file. A secret key must be a reference such as
api_key = { file = "../jellyfin_api_key" }, resolved relative to the file's
directory, which becomes the corresponding NAME_FILE setting. Unknown keys and
wrong types are rejected so a typo cannot silently fall back to a default.
The file is read once per process. Restart to apply changes.
"""

import errno
import os
import re
import tomllib
from functools import cache
from pathlib import Path

# Kinds: str, int, float, bool, list (comma-joined), secret ({ file = ... } only, read as the value),
# path (a path string, or { file = ... } resolved relative to this file and kept as a path).
SECTIONS: dict[str, dict[str, tuple[str, str]]] = {
    "clanker": {
        "auto": ("CLANKER_AUTO", "bool"),
        "daily_runs": ("CLANKER_DAILY_RUNS", "int"),
        "history_days": ("CLANKER_HISTORY_DAYS", "int"),
        "data_dir": ("CLANKER_DATA", "str"),
        "auth_dir": ("CLANKER_AUTH_DIR", "str"),
        "context_dir": ("CLANKER_CONTEXT_DIR", "path"),
        "dashboard_url": ("CLANKER_DASHBOARD_URL", "str"),
        "access_team": ("CLANKER_ACCESS_TEAM", "str"),
        "access_aud": ("CLANKER_ACCESS_AUD", "str"),
        "include_logs": ("CLANKER_INCLUDE_LOGS", "bool"),
        "maintenance_actions": ("CLANKER_MAINTENANCE_ACTIONS", "list"),
        "release_review": ("CLANKER_RELEASE_REVIEW", "str"),
        "release_registry_path": ("CLANKER_RELEASE_REGISTRY_PATH", "path"),
        "daily_release_reviews": ("CLANKER_DAILY_RELEASE_REVIEWS", "int"),
        "allow_guide_refresh": ("CLANKER_ALLOW_GUIDE_REFRESH", "bool"),
        "allow_jellyfin_redeploy": ("CLANKER_ALLOW_JELLYFIN_REDEPLOY", "bool"),
        "vm_start_names": ("CLANKER_VM_START_NAMES", "list"),
    },
    "model": {
        "provider": ("MODEL_PROVIDER", "str"),
        "anthropic_model": ("ANTHROPIC_MODEL", "str"),
        "anthropic_api_key": ("ANTHROPIC_API_KEY", "secret"),
        "openai_model": ("OPENAI_MODEL", "str"),
        "openai_auth_mode": ("OPENAI_AUTH_MODE", "str"),
    },
    "limits": {
        name: (f"CLANKER_{name.upper()}", "int")
        for name in ("max_turns", "max_calls", "deadline_seconds", "tool_timeout_seconds",
                     "max_result_bytes", "max_output_tokens")
    },
    "checks": {
        "interval": ("CHECK_INTERVAL", "int"),
        "confirmation_interval": ("CLANKER_CONFIRMATION_INTERVAL", "int"),
    },
    "slack": {
        "alerts": ("CLANKER_SLACK_ALERTS", "bool"),
        "notify_deploy": ("CLANKER_NOTIFY_DEPLOY", "bool"),
        "notify_app_updates": ("CLANKER_NOTIFY_APP_UPDATES", "bool"),
        "webhook_url": ("SLACK_WEBHOOK_URL", "secret"),
        "beta_webhook_url": ("BETA_SLACK_WEBHOOK_URL", "secret"),
        "app_updates_webhook_url": ("APP_UPDATES_SLACK_WEBHOOK_URL", "secret"),
    },
    "slack.approvals": {},
    "slack.beta_approvals": {},
    "services.jellyfin": {
        "host": ("JELLYFIN_API_HOST", "str"),
        "port": ("JELLYFIN_API_PORT", "int"),
        "scheme": ("JELLYFIN_API_SCHEME", "str"),
        "api_key": ("JELLYFIN_API_KEY", "secret"),
        "external_url": ("JELLYFIN_EXTERNAL_URL", "str"),
    },
    "services.guide": {
        "channels": ("GUIDE_CHANNELS", "list"),
        "min_days": ("GUIDE_MIN_DAYS", "float"),
        "xmltv_path": ("XMLTV_PATH", "path"),
        "include_xmltv": ("CLANKER_INCLUDE_XMLTV", "bool"),
    },
    "services.ubuntu": {
        "mcp_url": ("VM_MCP_URL", "str"),
        "mcp_token": ("VM_MCP_TOKEN", "secret"),
        "maintenance_url": ("UBUNTU_MAINTENANCE_URL", "str"),
        "maintenance_token": ("UBUNTU_MAINTENANCE_TOKEN", "secret"),
        "maintenance_ca_path": ("UBUNTU_MAINTENANCE_CA_PATH", "path"),
        "host_metrics": ("UBUNTU_HOST_METRICS", "bool"),
        "disk_max_used_percent": ("UBUNTU_DISK_MAX_USED_PERCENT", "float"),
        "memory_min_available_percent": ("UBUNTU_MEMORY_MIN_AVAILABLE_PERCENT", "float"),
    },
    "services.truenas": {
        "url": ("TRUENAS_URL", "str"),
        "cert_sha256": ("TRUENAS_CERT_SHA256", "str"),
        "api_key": ("TRUENAS_API_KEY", "secret"),
        "vm_names": ("TRUENAS_VM_NAMES", "list"),
        "vm_expect_running": ("TRUENAS_VM_EXPECT_RUNNING", "list"),
        "pool_names": ("TRUENAS_POOL_NAMES", "list"),
        "pool_max_used_percent": ("TRUENAS_POOL_MAX_USED_PERCENT", "float"),
    },
    "services.hdhomerun": {"ip": ("HDHOMERUN_IP", "str")},
    "services.npm": {
        "ip": ("NPM_IP", "str"),
        "admin_port": ("NPM_ADMIN_PORT", "int"),
        "tls_server_name": ("NPM_TLS_SERVER_NAME", "str"),
        "tls_port": ("NPM_TLS_PORT", "int"),
        "cert_min_days": ("NPM_CERT_MIN_DAYS", "float"),
        "email": ("NPM_EMAIL", "str"),
        "password": ("NPM_PASSWORD", "secret"),
    },
    "services.grafana": {"url": ("GRAFANA_URL", "str"), "token": ("GRAFANA_TOKEN", "secret")},
    "services.loki": {"url": ("LOKI_URL", "str")},
    "services.prometheus": {"url": ("PROMETHEUS_URL", "str")},
    "services.calibre_web": {"url": ("CALIBRE_WEB_URL", "str")},
    "services.cloudflare": {
        "account_id": ("CLOUDFLARE_ACCOUNT_ID", "str"),
        "tunnel_id": ("CLOUDFLARE_TUNNEL_ID", "str"),
        "api_token": ("CLOUDFLARE_API_TOKEN", "secret"),
    },
    "services.pihole": {
        "ip": ("PIHOLE_IP", "str"),
        "test_domain": ("PIHOLE_TEST_DOMAIN", "str"),
        "blocked_domain": ("PIHOLE_BLOCKED_DOMAIN", "str"),
        "api_version": ("PIHOLE_API_VERSION", "int"),
        "api_url": ("PIHOLE_API_URL", "str"),
        "password": ("PIHOLE_PASSWORD", "secret"),
        "gravity_max_days": ("PIHOLE_GRAVITY_MAX_DAYS", "float"),
    },
}
for prefix, section in (("", "slack.approvals"), ("BETA_", "slack.beta_approvals")):
    SECTIONS[section] = {
        "enabled": (f"{prefix}CLANKER_SLACK_APPROVALS", "bool"),
        **{key: (f"{prefix}SLACK_APPROVAL_{key.upper()}", "str")
           for key in ("team_id", "app_id", "channel_id", "user_id")},
        "bot_token": (f"{prefix}SLACK_APPROVAL_BOT_TOKEN", "secret"),
        "app_token": (f"{prefix}SLACK_APPROVAL_APP_TOKEN", "secret"),
    }
CHECK_KEYS = {"interval": ("CLANKER_INTERVAL_", "int"), "priority": ("CLANKER_PRIORITY_", "str")}
CHECK_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


SECRET_SETTINGS = {name for keys in SECTIONS.values() for name, kind in keys.values() if kind == "secret"}


def secret_reference(name: str) -> bool:
    """NAME_FILE holds a secret's path only for secret settings. A check named
    xmltv-file makes CLANKER_INTERVAL_XMLTV_FILE, which is an interval."""
    return name.endswith("_FILE") and name[:-5] in SECRET_SETTINGS


def key_for(name: str) -> str:
    """The TOML key for an internal setting name, for messages people read."""
    base = name[:-5] if secret_reference(name) else name
    for section, keys in SECTIONS.items():
        for key, (setting, _) in keys.items():
            if setting == base:
                return f"{section}.{key}"
    for field, (prefix, _) in CHECK_KEYS.items():
        if base.startswith(prefix) and len(base) > len(prefix):
            return f"checks.{base[len(prefix):].lower().replace('_', '-')}.{field}"
    return name


def describe(message: str) -> str:
    """Replace internal setting names in a message with their TOML keys."""
    return re.sub(r"\b[A-Z][A-Z0-9_]{2,}\b", lambda match: key_for(match.group()), message)


def file_reason(error: OSError) -> str:
    """Say why a file could not be used, in words an operator can act on. Never includes contents."""
    if error.errno in (errno.EACCES, errno.EPERM):
        return f"permission denied for uid {os.getuid()} gid {os.getgid()}"
    reasons = {errno.ENOENT: "not found", errno.EROFS: "read-only file system", errno.EISDIR: "is a directory",
               errno.ENOTDIR: "a parent is not a directory", errno.ENOSPC: "no space left"}
    return reasons.get(error.errno) or error.strerror or type(error).__name__


class SettingsFileError(ValueError):
    """Safe to display. Names the key, never the value."""


def _convert(key: str, kind: str, value, base: Path) -> tuple[str, str]:
    """Return (suffix, text). The suffix is "_FILE" for secrets."""
    if kind == "path":
        if isinstance(value, str) and value.strip():
            return "", value.strip()
        if isinstance(value, dict) and set(value) == {"file"} and isinstance(value["file"], str) \
                and value["file"].strip():
            return "", str((base / value["file"].strip()).resolve())
        raise SettingsFileError(f'{key} must be a path or {{ file = "path" }}')
    if kind == "secret":
        if not isinstance(value, dict) or set(value) != {"file"} or not isinstance(value["file"], str) \
                or not value["file"].strip():
            raise SettingsFileError(f'{key} is a secret. Use {key.rsplit(".", 1)[-1]} = {{ file = "path" }}')
        return "_FILE", str((base / value["file"].strip()).resolve())
    if kind == "bool":
        if not isinstance(value, bool):
            raise SettingsFileError(f"{key} must be true or false")
        return "", "true" if value else "false"
    if kind == "int":
        if type(value) is not int:
            raise SettingsFileError(f"{key} must be a whole number")
        return "", str(value)
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SettingsFileError(f"{key} must be a number")
        return "", repr(float(value))
    if kind == "list":
        if isinstance(value, str):
            return "", value
        if not isinstance(value, list) or not all(isinstance(item, str) and "," not in item for item in value):
            raise SettingsFileError(f"{key} must be a list of names")
        return "", ",".join(value)
    if not isinstance(value, str):
        raise SettingsFileError(f"{key} must be text")
    return "", value


def parse(data: dict, base: Path) -> dict[str, str]:
    """Flatten validated TOML into setting names. Raise SettingsFileError on any unknown key or bad type."""
    settings: dict[str, str] = {}

    def put(key, name, kind, value):
        suffix, text = _convert(key, kind, value, base)
        settings[name + suffix] = text

    def walk(table: dict, path: str):
        for key, value in table.items():
            dotted = f"{path}.{key}" if path else key
            if path == "checks" and isinstance(value, dict):
                if not CHECK_NAME.fullmatch(key):
                    raise SettingsFileError(f"{dotted} is not a check name")
                for field, item in value.items():
                    if field not in CHECK_KEYS:
                        raise SettingsFileError(f"Unknown setting {dotted}.{field}")
                    prefix, kind = CHECK_KEYS[field]
                    put(f"{dotted}.{field}", prefix + key.upper().replace("-", "_"), kind, item)
            elif path in SECTIONS and key in SECTIONS[path]:
                put(dotted, *SECTIONS[path][key], value)
            elif isinstance(value, dict) and (dotted in SECTIONS or any(s.startswith(dotted + ".") for s in SECTIONS)):
                walk(value, dotted)
            else:
                raise SettingsFileError(f"Unknown setting {dotted}")

    walk(data, "")
    return settings


@cache
def _load(path: str) -> dict[str, str]:
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except OSError as error:
        raise SettingsFileError(f"Cannot read CLANKER_CONFIG at {path}: {file_reason(error)}") from None
    except tomllib.TOMLDecodeError as error:
        # tomllib messages give the position, not the content.
        raise SettingsFileError(f"CLANKER_CONFIG is not valid TOML: {error}") from None
    return parse(data, Path(path).parent)


def file_settings() -> dict[str, str]:
    """Settings from CLANKER_CONFIG, or none when it is unset. Every setting then uses its default."""
    path = os.environ.get("CLANKER_CONFIG", "").strip()
    if not path:
        return {}
    return _load(str(Path(path).expanduser().resolve()))

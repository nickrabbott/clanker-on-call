"""Settings from the environment, and everything they configure."""

import re
from collections.abc import Callable
from functools import cache
from ipaddress import IPv4Address
from pathlib import Path

from pydantic import BaseModel, ConfigDict, PositiveInt

from clanker_on_call.monitoring.checks.export import ExportCheck
from clanker_on_call.monitoring.checks.guide import GuideCheck
from clanker_on_call.monitoring.checks.health import CalibreWebProbe, CloudflaredProbe, GrafanaProbe, HdHomerunProbe, JellyfinProbe, LogsFreshProbe, LokiProbe, MetricsFreshProbe, PrometheusProbe, NpmAdminProbe, PiholeBlockingProbe, PiholeDnsProbe, NpmProxyProbe, TrueNasPoolsProbe, TrueNasProbe, UbuntuHostProbe, UbuntuMcpProbe, TrueNasVmsProbe
from clanker_on_call.monitoring.checks.runner import Check
from clanker_on_call.monitoring.scheduler import Schedule
from clanker_on_call.settings_file import SettingsFileError, describe, file_reason, file_settings
from clanker_on_call.services.hdhomerun import HdHomerunClient
from clanker_on_call.services.jellyfin import JellyfinClient, JellyfinExternal
from clanker_on_call.services.nginx import NpmClient, NpmReader
from clanker_on_call.services.calibre import CalibreWebClient
from clanker_on_call.services.cloudflared import CloudflareTunnelClient
from clanker_on_call.services.observability import GrafanaClient, GrafanaReader, LokiClient, LokiReader, PrometheusReader
from clanker_on_call.services.pihole import PiholeApi, PiholeDns
from clanker_on_call.services.truenas import TrueNasClient
from clanker_on_call.tools import truenas
from clanker_on_call.services.vm import UbuntuMcpClient
from clanker_on_call.services.xmltv import XMLTVFile
from clanker_on_call.tools.hdhomerun import HdHomerunHealthTool
from clanker_on_call.tools.jellyfin import (
    JELLYFIN_GET,
    JellyfinGetTool,
    JellyfinGuideCoverageTool,
    JellyfinExternalHealthTool,
    JellyfinHealthTool,
    JellyfinPlaybackTool,
    JellyfinRecordingsTool,
    JellyfinRefreshStatusTool,
)
from clanker_on_call.tools.nginx import NpmAdminHealthTool, NpmGetTool, NpmProxyHealthTool
from clanker_on_call.tools.homelab import CalibreWebHealthTool, CloudflaredReadyTool
from clanker_on_call.tools.observability import GrafanaGetTool, GrafanaHealthTool, LokiLabelsTool, LokiQueryTool, LokiReadyTool, PrometheusMetricsTool, PrometheusQueryTool
from clanker_on_call.tools.pihole import PiholeDnsTool, PiholeStatsTool, PiholeReadTool
from clanker_on_call.tools.registry import Registry, Tool, ToolSpec
from clanker_on_call.tools.ubuntu import READERS as UBUNTU_READERS, UbuntuReader
from clanker_on_call.tools.xmltv import ExportLogsTool, UbuntuHostTool, XmltvCoverageTool, XmltvStatus


DEFAULT_DAILY_RUNS = "20"
CONFIRMATION_SECONDS = {
    "ubuntu-mcp": 30, "ubuntu-host": 60, "truenas-vms": 30,
    "jellyfin": 15, "jellyfin-external": 15, "truenas": 30, "truenas-pools": 60, "hdhomerun": 15, "npm-admin": 30, "npm-proxy": 15, "grafana": 30, "loki": 30, "prometheus": 30, "metrics-fresh": 60, "logs-fresh": 60, "cloudflared": 15, "calibre-web": 30, "pihole": 15, "pihole-blocking": 60, "export": 30, "xmltv-file": 60, "jellyfin-guide": 60,
}


class SettingError(RuntimeError):
    """Configuration failure safe to display without exposing the value.

    Messages may use internal setting names. They are shown as TOML keys.
    """

    def __init__(self, message: str):
        super().__init__(describe(message))


def _read_secret(name: str, path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError as error:
        raise SettingError(f"Cannot read the file for {name} at {path}: {file_reason(error)}") from None
    except (UnicodeError, ValueError):
        raise SettingError(f"The file for {name} at {path} is not UTF-8 text") from None


def _file_settings() -> dict[str, str]:
    try:
        return file_settings()
    except SettingsFileError as error:
        raise SettingError(str(error)) from None


def get_setting(name: str, default: str | None = None) -> str:
    """Read one setting from the CLANKER_CONFIG file, or return the default.

    Secrets are file references in the settings file and are read here. The
    environment is never consulted, except for CLANKER_CONFIG itself.
    """
    from_file = _file_settings()
    if path := from_file.get(f"{name}_FILE"):
        value = _read_secret(name, path)
    else:
        value = from_file.get(name, "").strip()
    value = value or default
    if value is None:
        raise SettingError(f"Missing setting {name}")
    return value


def load_schedule(name: str, fallback: float) -> Schedule:
    suffix = name.upper().replace("-", "_")

    def seconds(key, default):
        value = get_setting(key, "")
        if not value:
            return default
        if not value.isascii() or not value.isdigit() or len(value) > 9 or int(value) < 1:
            raise SettingError(f"{key} must be positive whole seconds")
        return int(value)

    normal = seconds(f"CLANKER_INTERVAL_{suffix}", fallback)
    confirmation = seconds("CLANKER_CONFIRMATION_INTERVAL", CONFIRMATION_SECONDS.get(name, normal))
    return Schedule(normal, confirmation)


def dashboard_url() -> str:
    return https_origin("CLANKER_DASHBOARD_URL")


def https_origin(setting: str) -> str:
    """Accept a bare HTTPS origin only. Never construct links from request headers."""
    value = get_setting(setting, "")
    if not value:
        return ""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    match = re.fullmatch(rf"https://{label}(?:\.{label})*(?::([0-9]{{1,5}}))?/?", value, re.I | re.ASCII)
    if not match or not 1 <= int(match[1] or 443) <= 65535 or len(value) > 268:
        raise SettingError(f"{setting} must be an HTTPS origin without a path")
    return value.rstrip("/")


def lan_origin(setting: str) -> str:
    """Accept a bare HTTP or HTTPS origin for a LAN service. No path, query or credentials."""
    value = get_setting(setting, "")
    if not value:
        return ""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    match = re.fullmatch(rf"https?://{label}(?:\.{label})*(?::([0-9]{{1,5}}))?/?", value, re.I | re.ASCII)
    if not match or not 1 <= int(match[1] or 80) <= 65535 or len(value) > 268:
        raise SettingError(f"{setting} must be an HTTP or HTTPS origin without a path")
    return value.rstrip("/")


def _dns_name(setting: str, default: str) -> str | None:
    value = get_setting(setting, default).strip().lower().rstrip(".")
    if not value:
        return None
    label = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?"
    if len(value) > 253 or not re.fullmatch(rf"{label}(?:\.{label})+", value, re.ASCII):
        raise SettingError(f"{setting} must be a DNS name")
    return value


def load_pihole() -> tuple[PiholeDns, PiholeApi | None] | None:
    """PIHOLE_IP enables DNS checks. PIHOLE_API_VERSION enables statistics. The password is optional."""
    if not (ip := get_setting("PIHOLE_IP", "")):
        return None
    try:
        address = str(IPv4Address(ip))
    except ValueError:
        raise SettingError("PIHOLE_IP must be an IPv4 address") from None
    dns = PiholeDns(address, _dns_name("PIHOLE_TEST_DOMAIN", "example.com") or "example.com",
                    _dns_name("PIHOLE_BLOCKED_DOMAIN", ""))
    version = get_setting("PIHOLE_API_VERSION", "")
    if not version:
        return dns, None
    if version not in ("5", "6"):
        raise SettingError("PIHOLE_API_VERSION must be 5 or 6")
    # A Pi-hole without a web password serves its API without credentials.
    password = get_setting("PIHOLE_PASSWORD", "") or None
    origin = lan_origin("PIHOLE_API_URL") or f"http://{address}"
    try:
        days = float(get_setting("PIHOLE_GRAVITY_MAX_DAYS", "14"))
    except ValueError:
        days = -1
    if not 1 <= days <= 365:
        raise SettingError("PIHOLE_GRAVITY_MAX_DAYS must be between 1 and 365")
    return dns, PiholeApi(origin, password, days, int(version))


def load_cloudflare_tunnel() -> CloudflareTunnelClient | None:
    """CLOUDFLARE_TUNNEL_ID enables the check. The token should only read tunnels."""
    if not (tunnel := get_setting("CLOUDFLARE_TUNNEL_ID", "")):
        return None
    try:
        return CloudflareTunnelClient(get_setting("CLOUDFLARE_ACCOUNT_ID"), tunnel,
                                      get_setting("CLOUDFLARE_API_TOKEN"))
    except ValueError:
        raise SettingError("Check Cloudflare account ID, tunnel ID and API token") from None


def load_jellyfin() -> JellyfinClient:
    return JellyfinClient(
        host=get_setting("JELLYFIN_API_HOST"),
        port=get_setting("JELLYFIN_API_PORT", "8096"),
        api_key=get_setting("JELLYFIN_API_KEY"),
        scheme=get_setting("JELLYFIN_API_SCHEME", "http"),
    )


def vm_scope() -> tuple[frozenset[str] | None, frozenset[str] | None]:
    """None selects all guests for discovery or uses autostart for desired state."""
    def names(key: str, value: str) -> frozenset[str]:
        items = frozenset(part.strip() for part in value.split(","))
        if any(not item or "*" in item for item in items):
            raise SettingError(f"{key} requires comma-separated VM names")
        return items

    selected = get_setting("TRUENAS_VM_NAMES", "*")
    required = get_setting("TRUENAS_VM_EXPECT_RUNNING", "")
    scope = None if selected == "*" else names("TRUENAS_VM_NAMES", selected)
    if not required:
        return scope, None
    if required == "@none":
        return scope, frozenset()
    expected = names("TRUENAS_VM_EXPECT_RUNNING", required)
    if scope is not None and not expected <= scope:
        raise SettingError("Expected VMs must be included in TRUENAS_VM_NAMES")
    return scope, expected


def pool_scope() -> tuple[frozenset[str] | None, float]:
    """None monitors every pool. The ceiling fails a pool above that percent used."""
    selected = get_setting("TRUENAS_POOL_NAMES", "*")
    names = None
    if selected != "*":
        names = frozenset(part.strip() for part in selected.split(","))
        if any(not name or "*" in name for name in names):
            raise SettingError("TRUENAS_POOL_NAMES requires comma-separated pool names")
    try:
        ceiling = float(get_setting("TRUENAS_POOL_MAX_USED_PERCENT", "90"))
    except ValueError:
        ceiling = -1
    if not 1 <= ceiling <= 100:
        raise SettingError("TRUENAS_POOL_MAX_USED_PERCENT must be between 1 and 100")
    return names, ceiling


def load_truenas() -> TrueNasClient:
    try:
        return TrueNasClient(get_setting("TRUENAS_URL"), get_setting("TRUENAS_CERT_SHA256"),
                             get_setting("TRUENAS_API_KEY"))
    except ValueError:
        raise SettingError("Check TrueNAS HTTPS origin, SHA-256 fingerprint and API key") from None


def load_hdhomerun() -> HdHomerunClient | None:
    if not (ip := get_setting("HDHOMERUN_IP", "")):
        return None
    try:
        return HdHomerunClient(str(IPv4Address(ip)))
    except ValueError:
        raise SettingError("HDHOMERUN_IP must be an IPv4 address") from None


def _port(name: str, default: str) -> int:
    value = get_setting(name, default)
    if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= 65535:
        raise SettingError(f"{name} must be a TCP port")
    return int(value)


def load_npm() -> NpmClient | None:
    """NPM_IP enables the admin check. NPM_TLS_SERVER_NAME also enables the proxy check."""
    if not (ip := get_setting("NPM_IP", "")):
        return None
    try:
        address = str(IPv4Address(ip))
    except ValueError:
        raise SettingError("NPM_IP must be an IPv4 address") from None
    server_name = get_setting("NPM_TLS_SERVER_NAME", "").lower() or None
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if server_name and (len(server_name) > 253
                        or not re.fullmatch(rf"{label}(?:\.{label})+", server_name, re.ASCII)):
        raise SettingError("NPM_TLS_SERVER_NAME must be a DNS hostname")
    try:
        days = float(get_setting("NPM_CERT_MIN_DAYS", "14"))
    except ValueError:
        days = -1
    if not 0 <= days <= 365:
        raise SettingError("NPM_CERT_MIN_DAYS must be between 0 and 365")
    return NpmClient(address, _port("NPM_ADMIN_PORT", "81"), server_name,
                     _port("NPM_TLS_PORT", "443"), days)


def host_metrics() -> tuple[float, float] | None:
    """Opt-in until the VM runs an MCP server with host_status. Returns disk and memory thresholds."""
    enabled = get_setting("UBUNTU_HOST_METRICS", "false").lower()
    if enabled not in ("true", "false"):
        raise SettingError("UBUNTU_HOST_METRICS must be true or false")
    if enabled == "false":
        return None
    limits = []
    for name, default in (("UBUNTU_DISK_MAX_USED_PERCENT", "90"), ("UBUNTU_MEMORY_MIN_AVAILABLE_PERCENT", "10")):
        try:
            value = float(get_setting(name, default))
        except ValueError:
            value = -1
        if not 0 < value < 100:
            raise SettingError(f"{name} must be between 0 and 100")
        limits.append(value)
    return limits[0], limits[1]


def load_vm() -> UbuntuMcpClient:
    return UbuntuMcpClient(get_setting("VM_MCP_URL"), get_setting("VM_MCP_TOKEN"))


def load_guide_channels() -> list[str]:
    channels = [number.strip() for number in get_setting("GUIDE_CHANNELS").split(",")]
    if not all(channels):
        raise SettingError("GUIDE_CHANNELS must contain nonempty channel numbers")
    return channels


def include_xmltv() -> bool:
    value = get_setting("CLANKER_INCLUDE_XMLTV", "true").lower()
    if value not in {"true", "false"}:
        raise SettingError("CLANKER_INCLUDE_XMLTV must be true or false")
    return value == "true"


def tool_factories() -> dict[ToolSpec, Callable[[], Tool]]:
    """Share clients within a catalog without loading unrelated configuration."""
    jellyfin = cache(load_jellyfin)
    vm = cache(load_vm)
    factories = {
        JellyfinPlaybackTool.spec: lambda: JellyfinPlaybackTool(jellyfin()),
        JellyfinRecordingsTool.spec: lambda: JellyfinRecordingsTool(jellyfin()),
        JellyfinHealthTool.spec: lambda: JellyfinHealthTool(jellyfin()),
        JellyfinGuideCoverageTool.spec: lambda: JellyfinGuideCoverageTool(jellyfin(), load_guide_channels()),
        JellyfinRefreshStatusTool.spec: lambda: JellyfinRefreshStatusTool(jellyfin()),
        JELLYFIN_GET: lambda: JellyfinGetTool(jellyfin().read, Limits.from_settings().max_result_bytes - 1024,
                                              (jellyfin().api_key,)),
        XmltvStatus.spec: lambda: XmltvStatus(vm()),
    }
    if host_metrics():
        factories[UbuntuHostTool.spec] = lambda: UbuntuHostTool(vm())
    # Leave room in the observation limit for the call envelope.
    budget = Limits.from_settings().max_result_bytes - 1024
    for reader, spec in UBUNTU_READERS.items():
        factories[spec] = lambda reader=reader: UbuntuReader(vm(), reader, budget)
    if origin := https_origin("JELLYFIN_EXTERNAL_URL"):
        factories[JellyfinExternalHealthTool.spec] = lambda: JellyfinExternalHealthTool(JellyfinExternal(origin))
    if get_setting("TRUENAS_URL", ""):
        nas = cache(load_truenas)
        scope = vm_scope()
        factories[truenas.VMS] = lambda: truenas.TrueNasTool(truenas.VMS, lambda: nas().vms(*scope))
        pool_names = pool_scope()[0]
        factories[truenas.POOLS] = lambda: truenas.TrueNasTool(truenas.POOLS, lambda: nas().pools(pool_names))
        factories[truenas.STATUS] = lambda: truenas.TrueNasTool(truenas.STATUS, nas().app_status)
        factories[truenas.DETAILS] = lambda: truenas.TrueNasTool(truenas.DETAILS, nas().update_details)
        factories[truenas.JOB] = lambda: truenas.TrueNasTool(truenas.JOB, nas().job_status)
        factories[truenas.HEALTH] = lambda: truenas.TrueNasTool(truenas.HEALTH, nas().probe_health)
        factories[truenas.APPS] = lambda: truenas.TrueNasTool(truenas.APPS, nas().apps)
        factories[truenas.UPDATES] = lambda: truenas.TrueNasTool(truenas.UPDATES, nas().updates)
        read_budget = Limits.from_settings().max_result_bytes - 1024
        factories[truenas.GET] = lambda: truenas.TrueNasGetTool(nas().read, read_budget, (nas()._key,))
    if tuner := load_hdhomerun():
        factories[HdHomerunHealthTool.spec] = lambda: HdHomerunHealthTool(tuner)
    # Distinct names: the lambdas above read their variables when called, not when defined.
    if grafana_origin := lan_origin("GRAFANA_URL"):
        grafana = GrafanaClient(grafana_origin)
        factories[GrafanaHealthTool.spec] = lambda: GrafanaHealthTool(grafana)
        if grafana_token := get_setting("GRAFANA_TOKEN", ""):
            dashboards = GrafanaReader(grafana_origin, grafana_token)
            factories[GrafanaGetTool.spec] = lambda: GrafanaGetTool(dashboards, budget)
    if loki_origin := lan_origin("LOKI_URL"):
        loki = LokiClient(loki_origin)
        factories[LokiReadyTool.spec] = lambda: LokiReadyTool(loki)
        logs = LokiReader(loki_origin)
        factories[LokiLabelsTool.spec] = lambda: LokiLabelsTool(logs, budget)
        factories[LokiQueryTool.spec] = lambda: LokiQueryTool(logs, budget)
    if prometheus_origin := lan_origin("PROMETHEUS_URL"):
        metrics = PrometheusReader(prometheus_origin)
        factories[PrometheusMetricsTool.spec] = lambda: PrometheusMetricsTool(metrics, budget)
        factories[PrometheusQueryTool.spec] = lambda: PrometheusQueryTool(metrics, budget)
    if pihole := load_pihole():
        pihole_dns, pihole_api = pihole
        factories[PiholeDnsTool.spec] = lambda: PiholeDnsTool(pihole_dns)
        if pihole_api:
            factories[PiholeStatsTool.spec] = lambda: PiholeStatsTool(pihole_api)
            if pihole_api.version == 5:
                # v6 serves a different API; its reader would follow its own description.
                factories[PiholeReadTool.spec] = lambda: PiholeReadTool(pihole_api, budget)
    if tunnel := load_cloudflare_tunnel():
        factories[CloudflaredReadyTool.spec] = lambda: CloudflaredReadyTool(tunnel)
    if calibre_origin := lan_origin("CALIBRE_WEB_URL"):
        calibre = CalibreWebClient(calibre_origin)
        factories[CalibreWebHealthTool.spec] = lambda: CalibreWebHealthTool(calibre)
    if npm := load_npm():
        factories[NpmAdminHealthTool.spec] = lambda: NpmAdminHealthTool(npm)
        if npm.server_name:
            factories[NpmProxyHealthTool.spec] = lambda: NpmProxyHealthTool(npm)
        if (npm_email := get_setting("NPM_EMAIL", "")) and (npm_password := get_setting("NPM_PASSWORD", "")):
            proxies = NpmReader(npm.ip, npm.admin_port, npm_email, npm_password)
            factories[NpmGetTool.spec] = lambda: NpmGetTool(proxies, budget)
    if include_xmltv():
        factories[XmltvCoverageTool.spec] = lambda: XmltvCoverageTool(
            XMLTVFile(get_setting("XMLTV_PATH")), tuple(load_guide_channels())
        )
    if get_setting("CLANKER_INCLUDE_LOGS", "false").lower() == "true":
        factories[ExportLogsTool.spec] = lambda: ExportLogsTool(vm())
    return factories


def load_tools() -> Registry:
    """Jellyfin-only catalog for callers without the VM or XMLTV file."""
    return {spec.name: make() for spec, make in tool_factories().items()
            if spec.name.startswith("get_jellyfin_")}


def investigation_tools() -> Registry:
    return {spec.name: make() for spec, make in tool_factories().items()}


def load_checks() -> list[Check]:
    """Build every check the agent runs. Register new checks here."""
    jellyfin = load_jellyfin()
    channels = load_guide_channels()
    min_days = float(get_setting("GUIDE_MIN_DAYS", "1"))

    vm = load_vm()
    checks = [
        UbuntuMcpProbe(vm),
    ]
    if limits := host_metrics():
        checks.append(UbuntuHostProbe(vm, *limits))
    checks += [
        JellyfinProbe(jellyfin),
        ExportCheck("export", vm),
    ]
    if origin := https_origin("JELLYFIN_EXTERNAL_URL"):
        checks.append(JellyfinProbe(JellyfinExternal(origin), "jellyfin-external"))
    if tuner := load_hdhomerun():
        checks.append(HdHomerunProbe(tuner))
    if grafana_origin := lan_origin("GRAFANA_URL"):
        checks.append(GrafanaProbe(GrafanaClient(grafana_origin)))
    if loki_origin := lan_origin("LOKI_URL"):
        checks.append(LokiProbe(LokiClient(loki_origin)))
        checks.append(LogsFreshProbe(LokiReader(loki_origin)))
    if prometheus_origin := lan_origin("PROMETHEUS_URL"):
        checks.append(PrometheusProbe(PrometheusReader(prometheus_origin)))
        checks.append(MetricsFreshProbe(PrometheusReader(prometheus_origin)))
    if pihole := load_pihole():
        checks.append(PiholeDnsProbe(pihole[0]))
        if pihole[1]:
            checks.append(PiholeBlockingProbe(pihole[1]))
    if tunnel := load_cloudflare_tunnel():
        checks.append(CloudflaredProbe(tunnel))
    if calibre_origin := lan_origin("CALIBRE_WEB_URL"):
        checks.append(CalibreWebProbe(CalibreWebClient(calibre_origin)))
    if npm := load_npm():
        checks.append(NpmAdminProbe(npm))
        if npm.server_name:
            checks.append(NpmProxyProbe(npm))
    if get_setting("TRUENAS_URL", ""):
        nas = load_truenas()
        checks.append(TrueNasProbe(nas))
        checks.append(TrueNasVmsProbe(nas, *vm_scope()))
        checks.append(TrueNasPoolsProbe(nas, *pool_scope()))
    if include_xmltv():
        xmltv = XMLTVFile(get_setting("XMLTV_PATH"))
        checks.append(GuideCheck("xmltv-file", xmltv, channels, min_days))
    checks.append(GuideCheck("jellyfin-guide", jellyfin, channels, min_days))
    return checks


class Limits(BaseModel):
    """Per-investigation ceilings. The loop and dispatcher enforce them."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    # Room to audit: follow configuration, read long histories and write a narrative.
    # Tune down in [limits] if provider quota runs short.
    max_turns: PositiveInt = 20
    max_calls: PositiveInt = 60
    deadline_seconds: PositiveInt = 600
    tool_timeout_seconds: PositiveInt = 30
    max_result_bytes: PositiveInt = 32768
    max_output_tokens: PositiveInt = 8192

    @classmethod
    def from_settings(cls) -> "Limits":
        """Override defaults with [limits] from the settings file."""
        values = {}
        for field in cls.model_fields:
            if value := get_setting(f"CLANKER_{field.upper()}", ""):
                values[field] = value
        return cls.model_validate(values)


def model_provider() -> str:
    provider = get_setting("MODEL_PROVIDER", "anthropic")
    if provider == "openai":
        if get_setting("OPENAI_AUTH_MODE", "chatgpt") != "chatgpt":
            raise SettingError("Only OPENAI_AUTH_MODE=chatgpt is supported")
    elif provider != "anthropic":
        raise SettingError("Choose MODEL_PROVIDER=anthropic or openai")
    return provider


# Operator-written Markdown that describes the homelab: who operates it, what runs where, what depends on
# what, where logs and metrics live and what is intended. Sent with every investigation, so it is bounded.
CONTEXT_LIMIT = 24 * 1024


def homelab_context() -> tuple[str, list[str]]:
    """homelab.md, then the other context files in name order, and any problems. Empty text when none are configured or found."""
    setting = get_setting("CLANKER_CONTEXT_DIR", "")
    if not setting:
        return "", []
    directory = Path(setting)
    if not directory.is_dir():
        return "", [f"clanker.context_dir {directory} is not a directory"]
    parts, problems, size = [], [], 0
    # The overview comes first; service files follow in name order.
    for path in sorted(directory.glob("*.md"), key=lambda path: (path.name != "homelab.md", path.name)):
        try:
            text = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as error:
            problems.append(f"{path.name} unreadable: {type(error).__name__}")
            continue
        if not text:
            continue
        section = f"### {path.stem}\n\n{text}\n"
        if size + len(section.encode()) > CONTEXT_LIMIT:
            problems.append(f"Context files exceed {CONTEXT_LIMIT // 1024} KiB; {path.name} and later files left out")
            break
        parts.append(section)
        size += len(section.encode())
    if not parts and not problems:
        problems.append(f"No Markdown files in clanker.context_dir {directory}")
    return "\n".join(parts), problems

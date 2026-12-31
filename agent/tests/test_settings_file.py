from pathlib import Path

import pytest

from clanker_on_call import config, settings_file
from clanker_on_call.config import Limits, SettingError, get_setting
from clanker_on_call.settings_file import parse

EXAMPLE = Path(__file__).parents[1] / "clanker.example.toml"


def use(tmp_path, monkeypatch, text, name="clanker.toml"):
    path = tmp_path / name
    path.write_text(text)
    monkeypatch.setenv("CLANKER_CONFIG", str(path))
    settings_file._load.cache_clear()
    return path


def clear(monkeypatch, *names):
    for name in names:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name + "_FILE", raising=False)


def test_example_file_changes_nothing_and_every_commented_key_is_valid():
    import re
    import tomllib
    text = EXAMPLE.read_text()
    assert parse(tomllib.loads(text), EXAMPLE.parent) == {}
    # Uncomment "# key = value" lines and "# [checks.x]" headers, then validate them all.
    enabled = re.sub(r"(?m)^# (\[checks\.[a-z-]+\]|[a-z_]+ = .*)$", r"\1", text)
    flat = parse(tomllib.loads(enabled), EXAMPLE.parent)
    assert len(flat) > 60
    assert flat["CLANKER_INTERVAL_PIHOLE_BLOCKING"] == "300"
    assert flat["CLANKER_PRIORITY_JELLYFIN"] == "high"
    assert flat["GUIDE_CHANNELS"] == "24.1,36.1"
    assert flat["JELLYFIN_API_KEY_FILE"] == str(EXAMPLE.parent / "jellyfin_api_key")
    assert "JELLYFIN_API_KEY" not in flat


def test_values_reach_get_setting(tmp_path, monkeypatch):
    clear(monkeypatch, "NPM_IP", "NPM_CERT_MIN_DAYS", "CLANKER_AUTO", "CLANKER_MAINTENANCE_ACTIONS",
          "CLANKER_INTERVAL_NPM_PROXY", "CLANKER_MAX_TURNS", "SLACK_APPROVAL_TEAM_ID")
    use(tmp_path, monkeypatch, """
[clanker]
auto = true
maintenance_actions = ["security", "reboot"]
[limits]
max_turns = 4
[checks.npm-proxy]
interval = 45
[slack.approvals]
team_id = "T123"
[services.npm]
ip = "192.0.2.5"
cert_min_days = 7
""")
    assert get_setting("NPM_IP") == "192.0.2.5"
    assert float(get_setting("NPM_CERT_MIN_DAYS")) == 7
    assert get_setting("CLANKER_AUTO") == "true"
    assert get_setting("CLANKER_MAINTENANCE_ACTIONS") == "security,reboot"
    assert get_setting("CLANKER_INTERVAL_NPM_PROXY") == "45"
    assert get_setting("SLACK_APPROVAL_TEAM_ID") == "T123"
    assert Limits.from_settings().max_turns == 4
    assert get_setting("GRAFANA_URL", "") == ""


def test_environment_is_ignored(tmp_path, monkeypatch):
    (tmp_path / "from_file").write_text("file-secret\n")
    (tmp_path / "from_env").write_text("env-secret\n")
    use(tmp_path, monkeypatch, """
[services.npm]
ip = "192.0.2.5"
[services.jellyfin]
api_key = { file = "from_file" }
""")
    # Only CLANKER_CONFIG comes from the environment. Everything else is the file or a default.
    monkeypatch.setenv("NPM_IP", "192.0.2.6")
    monkeypatch.setenv("JELLYFIN_API_KEY_FILE", str(tmp_path / "from_env"))
    monkeypatch.setenv("GRAFANA_URL", "http://192.0.2.7:3000")
    assert get_setting("NPM_IP") == "192.0.2.5"
    assert get_setting("JELLYFIN_API_KEY") == "file-secret"
    assert get_setting("GRAFANA_URL", "") == ""


def test_missing_setting_names_the_toml_key(tmp_path, monkeypatch):
    use(tmp_path, monkeypatch, "[services.npm]\n")
    with pytest.raises(SettingError, match="Missing setting services.jellyfin.host"):
        get_setting("JELLYFIN_API_HOST")
    with pytest.raises(SettingError, match="checks.npm-proxy.priority"):
        raise SettingError("CLANKER_PRIORITY_NPM_PROXY must be low, medium or high")


def test_missing_secret_file_names_the_setting(tmp_path, monkeypatch):
    clear(monkeypatch, "CLOUDFLARE_API_TOKEN")
    use(tmp_path, monkeypatch, '[services.cloudflare]\napi_token = { file = "absent" }\n')
    with pytest.raises(SettingError, match="Cannot read the file for services.cloudflare.api_token"):
        get_setting("CLOUDFLARE_API_TOKEN")


@pytest.mark.parametrize("text, message", [
    ('[services.jellyfin]\napi_key = "hunter2-literal"\n', 'services.jellyfin.api_key is a secret'),
    ('[services.npm]\ntls_sever_name = "hunter2-literal"\n', "Unknown setting services.npm.tls_sever_name"),
    ('[services.radarr]\nurl = "hunter2-literal"\n', "Unknown setting services.radarr"),
    ('[nonsense]\nx = "hunter2-literal"\n', "Unknown setting nonsense"),
    ('[clanker]\nauto = "hunter2-literal"\n', "clanker.auto must be true or false"),
    ('[limits]\nmax_turns = "hunter2-literal"\n', "limits.max_turns must be a whole number"),
    ('[services.npm]\nport = 81\n', "Unknown setting services.npm.port"),
    ('[services.npm]\ncert_min_days = true\n', "services.npm.cert_min_days must be a number"),
    ('[services.guide]\nchannels = ["24.1,hunter2-literal"]\n', "services.guide.channels must be a list"),
    ('[services.grafana]\nurl = 3000\n', "services.grafana.url must be text"),
    ('[checks."Bad Name"]\ninterval = 5\n', "is not a check name"),
    ('[checks.npm-proxy]\ncolour = "hunter2-literal"\n', "Unknown setting checks.npm-proxy.colour"),
    ('[services.pihole]\npassword = { path = "hunter2-literal" }\n', "services.pihole.password is a secret"),
    ("[services.npm\nip = 'hunter2-literal'\n", "not valid TOML"),
])
def test_invalid_files_name_the_key_not_the_value(tmp_path, monkeypatch, text, message):
    clear(monkeypatch, "NPM_IP")
    use(tmp_path, monkeypatch, text)
    with pytest.raises(SettingError) as error:
        get_setting("NPM_IP", "")
    assert message in str(error.value)
    assert "hunter2" not in str(error.value)


def test_unreadable_config(tmp_path, monkeypatch):
    monkeypatch.setenv("CLANKER_CONFIG", str(tmp_path / "missing.toml"))
    with pytest.raises(SettingError, match="Cannot read CLANKER_CONFIG"):
        get_setting("NPM_IP", "")


def test_checks_and_tools_from_file_alone(tmp_path, monkeypatch):
    clear(monkeypatch, "JELLYFIN_API_HOST", "JELLYFIN_API_KEY", "VM_MCP_URL", "VM_MCP_TOKEN", "GUIDE_CHANNELS",
          "CLANKER_INCLUDE_XMLTV", "NPM_IP", "NPM_TLS_SERVER_NAME", "GRAFANA_URL", "PIHOLE_IP",
          "PIHOLE_API_VERSION", "TRUENAS_URL", "HDHOMERUN_IP", "LOKI_URL", "CALIBRE_WEB_URL",
          "CLOUDFLARE_TUNNEL_ID", "JELLYFIN_EXTERNAL_URL")
    (tmp_path / "secrets").mkdir()
    for name in ("jellyfin", "mcp"):
        (tmp_path / "secrets" / name).write_text("test")
    use(tmp_path, monkeypatch, """
[services.jellyfin]
host = "192.0.2.4"
api_key = { file = "secrets/jellyfin" }
[services.guide]
channels = ["24.1"]
include_xmltv = false
[services.ubuntu]
mcp_url = "http://192.0.2.10:8765/mcp"
mcp_token = { file = "secrets/mcp" }
[services.npm]
ip = "192.0.2.5"
tls_server_name = "media.example.com"
[services.grafana]
url = "http://192.0.2.7:3000"
[services.pihole]
ip = "192.0.2.53"
api_version = 5
""")
    names = {check.name for check in config.load_checks()}
    assert {"npm-admin", "npm-proxy", "grafana", "pihole", "pihole-blocking", "jellyfin"} <= names
    assert "get_pihole_stats" in config.investigation_tools()

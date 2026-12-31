import tomllib
from pathlib import Path

import pytest

from clanker_on_call import settings_file
from clanker_on_call.config import get_setting
from clanker_on_call.migrate_env import migrate, read_env


@pytest.fixture
def lab(tmp_path):
    agent, dev = tmp_path / "agent", tmp_path / "secrets" / "dev"
    agent.mkdir()
    dev.mkdir(parents=True)
    (dev / "infra.env").write_text(
        "# hosts\n"
        "export NPM_IP=192.0.2.5\n"
        "JELLYFIN_API_HOST='jellyfin.example.internal'\n"
        "GUIDE_CHANNELS=24.1, 36.1\n"
        "TRUENAS_VM_NAMES=*\n"
        "TRUENAS_VM_EXPECT_RUNNING=@none\n"
        "CLANKER_BIND=0.0.0.0\n"
        "GRAFANA_URL=\n"
    )
    (dev / "credentials.env").write_text(
        "JELLYFIN_API_KEY_FILE=../secrets/jellyfin_api_key\n"
        'VM_MCP_TOKEN="literal-secret-value"\n'
        "XMLTV_PATH_FILE=../secrets/xmltv_path\n"
    )
    (dev / "clanker.env").write_text(
        "CLANKER_AUTO=TRUE\n"
        "CLANKER_DAILY_RUNS=12  # per day\n"
        "CLANKER_MAX_TURNS=many\n"
        "CLANKER_INTERVAL_NPM_PROXY=45\n"
        "CLANKER_PRIORITY_PIHOLE_BLOCKING=low\n"
        "NPM_CERT_MIN_DAYS=10\n"
        "TRUENAS_POOL_MAX_USED_PERCENT=87.5\n"
        "CLANKER_MAINTENANCE_ACTIONS=security,reboot\n"
        "CLANKER_CONFIG=/elsewhere.toml\n"
    )
    return agent, dev


def run(lab, force=False):
    agent, dev = lab
    files = [dev / f"{name}.env" for name in ("infra", "credentials", "clanker")]
    return migrate(files, dev / "clanker.toml", agent, force)


def test_migration_writes_valid_typed_toml(lab, capsys):
    agent, dev = lab
    assert run(lab) == 0
    data = tomllib.loads((dev / "clanker.toml").read_text())
    assert data["services"]["npm"] == {"ip": "192.0.2.5", "cert_min_days": 10}
    assert data["services"]["jellyfin"] == {"host": "jellyfin.example.internal",
                                            "api_key": {"file": "../jellyfin_api_key"}}
    assert data["services"]["guide"]["channels"] == ["24.1", "36.1"]
    assert data["services"]["truenas"] == {"vm_names": "*", "vm_expect_running": "@none",
                                           "pool_max_used_percent": 87.5}
    assert data["clanker"] == {"auto": True, "daily_runs": 12, "maintenance_actions": ["security", "reboot"]}
    assert data["checks"] == {"npm-proxy": {"interval": 45}, "pihole-blocking": {"priority": "low"}}
    assert "grafana" not in data["services"]          # empty values stay unset
    report = capsys.readouterr().out
    for kept in ("VM_MCP_TOKEN: literal secret", "XMLTV_PATH_FILE: file reference for a non-secret",
                 "CLANKER_MAX_TURNS: value is not a valid int", "CLANKER_BIND: no settings file key"):
        assert kept in report
    # Names only. No value from any env file appears in the report.
    for value in ("literal-secret-value", "192.0.2.5", "jellyfin.example.internal", "0.0.0.0", "many"):
        assert value not in report
    assert (dev / "clanker.toml").stat().st_mode & 0o077 == 0


def test_secret_reference_resolves_to_the_same_file(lab, monkeypatch):
    agent, dev = lab
    (dev.parent / "jellyfin_api_key").write_text("from-secret-file")
    run(lab)
    for name in ("JELLYFIN_API_KEY", "JELLYFIN_API_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLANKER_CONFIG", str(dev / "clanker.toml"))
    settings_file._load.cache_clear()
    assert get_setting("JELLYFIN_API_KEY") == "from-secret-file"


def test_never_overwrites_without_force(lab, capsys):
    agent, dev = lab
    (dev / "clanker.toml").write_text("# hand edited\n")
    assert run(lab) == 1
    assert (dev / "clanker.toml").read_text() == "# hand edited\n"
    assert run(lab, force=True) == 0
    assert (dev / "clanker.toml.bak").read_text() == "# hand edited\n"
    assert "[services.npm]" in (dev / "clanker.toml").read_text()


def test_dotenv_parsing(tmp_path):
    path = tmp_path / "x.env"
    path.write_text("A=1\n  export B = two words \n# C=3\nnot a line\nD='quoted # kept'\nE=value # dropped\n")
    assert read_env(path) == {"A": "1", "B": "two words", "D": "quoted # kept", "E": "value"}


def test_production_capture_uses_bare_names(tmp_path, capsys):
    # The shape of `docker exec <container> env`: absolute secret paths, plus unrelated variables.
    captured = tmp_path / "container.env"
    captured.write_text(
        "PATH=/app/.venv/bin:/usr/bin\nHOSTNAME=abc123\nCLANKER_DATA=/data\nCLANKER_NOTIFY_DEPLOY=true\n"
        "JELLYFIN_API_KEY_FILE=/run/secrets/jellyfin_api_key\nXMLTV_PATH=/xmltv/xmltv.xml\n"
        "VM_MCP_URL=http://192.0.2.10:8765/mcp\nCLANKER_PRIORITY_JELLYFIN=medium\n"
    )
    assert migrate([captured], tmp_path / "clanker.toml", tmp_path, False, Path("/run/secrets")) == 0
    data = tomllib.loads((tmp_path / "clanker.toml").read_text())
    assert data["services"]["jellyfin"]["api_key"] == {"file": "jellyfin_api_key"}
    assert data["clanker"]["data_dir"] == "/data"
    assert data["slack"]["notify_deploy"] is True
    assert data["checks"]["jellyfin"]["priority"] == "medium"
    report = capsys.readouterr().out
    assert "PATH: no settings file key" in report and "abc123" not in report

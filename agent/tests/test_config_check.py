"""Each case reproduces a failure from the v0.7.0 production deploy."""

import os
import sys

import pytest

from clanker_on_call import settings_file
from clanker_on_call.__main__ import entrypoint
from clanker_on_call.config_check import check, report

as_root = pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file permissions")


SECRET = "s3cr3t-value-never-printed"


def write(tmp_path, monkeypatch, text, secrets=("jellyfin_api_key", "vm_mcp_token")):
    # Run from the temporary folder, as a container effectively does, so relative paths mean nothing here.
    monkeypatch.chdir(tmp_path)
    for name in secrets:
        (tmp_path / name).write_text(SECRET)
    path = tmp_path / "clanker.toml"
    path.write_text(text)
    monkeypatch.setenv("CLANKER_CONFIG", str(path))
    settings_file._load.cache_clear()
    return path


BASE = """
[clanker]
data_dir = "{data}"
[services.jellyfin]
host = "192.0.2.4"
api_key = {{ file = "jellyfin_api_key" }}
[services.guide]
channels = ["24.1"]
include_xmltv = false
[services.ubuntu]
mcp_url = "http://192.0.2.10:8765/mcp"
mcp_token = {{ file = "vm_mcp_token" }}
"""


def rows_for(level, rows):
    return [(area, message) for found, area, message in rows if found == level]


def test_healthy_configuration(tmp_path, monkeypatch, capsys):
    write(tmp_path, monkeypatch, BASE.format(data=tmp_path / "data"))
    assert report(check()) == 0
    assert capsys.readouterr().out.strip().endswith("Configuration OK")


def test_no_settings_file(monkeypatch):
    monkeypatch.delenv("CLANKER_CONFIG", raising=False)
    assert rows_for("FAIL", check()) == [("settings", "CLANKER_CONFIG is not set, so every setting uses its default")]


def test_missing_data_dir_is_flagged(tmp_path, monkeypatch):
    write(tmp_path, monkeypatch, BASE.format(data="unused").replace('data_dir = "unused"\n', ""))
    assert any("clanker.data_dir is not set" in message for _, message in rows_for("WARN", check()))


@as_root
def test_unwritable_data_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir(mode=0o500)
    write(tmp_path, monkeypatch, BASE.format(data=data))
    try:
        failures = rows_for("FAIL", check())
    finally:
        data.chmod(0o700)
    assert ("storage", f"clanker.data_dir at {data}: permission denied for uid {os.getuid()} gid {os.getgid()}") \
        in failures


def test_every_problem_is_reported_at_once(tmp_path, monkeypatch):
    # A missing Jellyfin key and a missing Cloudflare token: both reported in one run.
    write(tmp_path, monkeypatch, BASE.format(data=tmp_path / "data") + """
[services.cloudflare]
account_id = "0123456789abcdef0123456789abcdef"
tunnel_id = "12345678-90ab-cdef-1234-567890abcdef"
api_token = { file = "cloudflare_api_token" }
""", secrets=("vm_mcp_token",))
    failures = rows_for("FAIL", check())
    messages = " | ".join(message for _, message in failures)
    assert f"services.jellyfin.api_key at {tmp_path / 'jellyfin_api_key'}: not found" in messages
    assert f"services.cloudflare.api_token at {tmp_path / 'cloudflare_api_token'}: not found" in messages
    assert SECRET not in messages


def test_leftover_ca_path_names_the_key_and_path(tmp_path, monkeypatch):
    text = BASE.format(data=tmp_path / "data").replace('[services.ubuntu]\n', '''[services.ubuntu]
maintenance_url = "https://192.0.2.10:8766/mcp"
maintenance_token = { file = "maintenance_token" }
maintenance_ca_path = "../secrets/dev/ubuntu_maintenance_ca.pem"
''')
    text = text.replace('data_dir = ', 'maintenance_actions = ["reboot"]\ndata_dir = ')
    write(tmp_path, monkeypatch, text, secrets=("jellyfin_api_key", "vm_mcp_token"))
    (tmp_path / "maintenance_token").write_text("m" * 40)
    failures = rows_for("FAIL", check())
    areas = {area for area, _ in failures}
    assert {"paths", "maintenance"} <= areas
    maintenance = next(message for area, message in failures if area == "maintenance")
    assert "services.ubuntu.maintenance_ca_path" in maintenance and "ubuntu_maintenance_ca.pem" in maintenance
    assert "not found" in maintenance
    warnings = " | ".join(message for _, message in rows_for("WARN", check()))
    assert "services.ubuntu.maintenance_ca_path is relative" in warnings


def test_path_settings_accept_file_references(tmp_path, monkeypatch):
    (tmp_path / "ca.pem").write_text("not really a certificate")
    write(tmp_path, monkeypatch, BASE.format(data=tmp_path / "data").replace(
        '[services.ubuntu]\n', '[services.ubuntu]\nmaintenance_ca_path = { file = "ca.pem" }\n'))
    flat = settings_file.file_settings()
    assert flat["UBUNTU_MAINTENANCE_CA_PATH"] == str(tmp_path / "ca.pem")
    assert "UBUNTU_MAINTENANCE_CA_PATH_FILE" not in flat


@as_root
def test_unreadable_settings_file_says_why(tmp_path, monkeypatch):
    path = write(tmp_path, monkeypatch, BASE.format(data=tmp_path / "data"))
    path.chmod(0o000)
    try:
        ((level, area, message),) = check()
    finally:
        path.chmod(0o600)
    assert level == "FAIL" and area == "settings"
    assert message == f"Cannot read CLANKER_CONFIG at {path}: permission denied for uid {os.getuid()} gid {os.getgid()}"


def test_cli_startup_error_names_setting_and_reason(tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "data"
    blocker.write_text("a file where the data directory should be")
    write(tmp_path, monkeypatch, BASE.format(data=blocker))
    monkeypatch.setattr(sys, "argv", ["clanker_on_call", "serve"])
    assert entrypoint() == 1
    error = capsys.readouterr().err
    assert "clanker.data_dir" in error and str(blocker) in error
    assert "Command failed (OSError)" not in error


def test_check_names_ending_in_file_are_not_secrets(tmp_path, monkeypatch):
    # Regression from the v0.7.1 deploy: [checks.xmltv-file] interval = 900 is CLANKER_INTERVAL_XMLTV_FILE.
    write(tmp_path, monkeypatch, BASE.format(data=tmp_path / "data") + "\n[checks.xmltv-file]\ninterval = 900\n")
    assert rows_for("FAIL", check()) == []
    assert settings_file.key_for("CLANKER_INTERVAL_XMLTV_FILE") == "checks.xmltv-file.interval"
    assert settings_file.key_for("JELLYFIN_API_KEY_FILE") == "services.jellyfin.api_key"

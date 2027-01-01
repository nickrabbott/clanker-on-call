import gzip
import os

import pytest

import readers
import server
from mcp.server.mcpserver.exceptions import ToolError


@pytest.fixture
def roots(tmp_path, monkeypatch):
    """A fake filesystem: etc and var/log are readable, home is a home directory."""
    base = os.path.realpath(tmp_path)
    for name in ("etc/systemd/system", "var/log", "home/nick", "elsewhere"):
        os.makedirs(f"{base}/{name}")
    monkeypatch.setattr(readers, "READ_ROOTS", (f"{base}/etc", f"{base}/var/log"))
    monkeypatch.setattr(readers, "HOMES", (f"{base}/home",))
    monkeypatch.setattr(readers, "DENIED", [*readers.DENIED, readers.re.compile(rf"^{base}/etc/shadow$")])
    return base


def write(path, text):
    with open(path, "w") as handle:
        handle.write(text)


def test_read_file_reads_unit_file(roots):
    unit = f"{roots}/etc/systemd/system/nessus-exporter.service"
    write(unit, "[Service]\nExecStart=/opt/nessus/exporter --host 10.0.0.9\n")
    result = readers.read_file(unit)
    assert result["lines"] == ["[Service]", "ExecStart=/opt/nessus/exporter --host 10.0.0.9"]
    assert result["more"] is False


def test_read_file_pages_tails_and_greps(roots):
    log = f"{roots}/var/log/app.log"
    write(log, "".join(f"line {n}\n" for n in range(10)))
    assert readers.read_file(log, lines=3, offset=2)["lines"] == ["line 2", "line 3", "line 4"]
    assert readers.read_file(log, lines=3, offset=2)["more"] is True
    assert readers.read_file(log, lines=2, tail=True)["lines"] == ["line 8", "line 9"]
    assert readers.read_file(log, grep=r"line [35]")["lines"] == ["line 3", "line 5"]


def test_read_file_decompresses_rotated_logs(roots):
    with gzip.open(f"{roots}/var/log/syslog.2.gz", "wt") as handle:
        handle.write("old boot\n")
    assert readers.read_file(f"{roots}/var/log/syslog.2.gz")["lines"] == ["old boot"]


def test_read_file_redacts_secret_values(roots):
    conf = f"{roots}/etc/app.conf"
    write(conf, "user = svc\npassword = hunter2\nAuthorization: Bearer abcdefghijklmnop\napi_key=\"xyz123\"\n")
    text = "\n".join(readers.read_file(conf)["lines"])
    assert "hunter2" not in text and "abcdefghijklmnop" not in text and "xyz123" not in text
    assert "user = svc" in text


@pytest.mark.parametrize("name, reason", [
    ("home/nick/.bashrc", "home directories"),
    ("elsewhere/notes.txt", "outside readable roots"),
    ("etc/shadow", "holds secrets"),
    ("etc/tls/server.key", "holds secrets"),
])
def test_read_file_refuses(roots, name, reason):
    path = f"{roots}/{name}"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write(path, "private\n")
    with pytest.raises(readers.ReadError, match=reason):
        readers.read_file(path)


def test_symlinks_are_judged_by_their_target(roots):
    write(f"{roots}/home/nick/secret.txt", "private\n")
    os.symlink(f"{roots}/home/nick/secret.txt", f"{roots}/var/log/innocent.log")
    with pytest.raises(readers.ReadError, match="home directories"):
        readers.read_file(f"{roots}/var/log/innocent.log")
    with pytest.raises(readers.ReadError, match="home directories"):
        readers.read_file(f"{roots}/var/log/../../home/nick/secret.txt")


def test_read_file_refuses_embedded_private_keys(roots):
    write(f"{roots}/etc/bundle.pem", "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n")
    with pytest.raises(readers.ReadError, match="private key"):
        readers.read_file(f"{roots}/etc/bundle.pem")


def test_read_file_refuses_binaries_and_bounds_lines(roots):
    with open(f"{roots}/var/log/wtmp", "wb") as handle:
        handle.write(b"\0\1\2")
    with pytest.raises(readers.ReadError, match="binary"):
        readers.read_file(f"{roots}/var/log/wtmp")
    with pytest.raises(readers.ReadError, match="1 to 1000"):
        readers.read_file(f"{roots}/var/log/wtmp", lines=5000)
    write(f"{roots}/var/log/wide.log", "x" * 5000 + "\n")
    assert len(readers.read_file(f"{roots}/var/log/wide.log")["lines"][0]) < 2100


def test_file_info_reports_missing_targets(roots):
    os.symlink("/opt/nessus/gone", f"{roots}/etc/exporter")
    info = readers.file_info(f"{roots}/etc/exporter")
    assert info["type"] == "symlink" and info["target_exists"] is False
    assert readers.file_info(f"{roots}/etc/nothing") == {"path": f"{roots}/etc/nothing", "exists": False}
    with pytest.raises(readers.ReadError, match="home directories"):
        readers.file_info(f"{roots}/home/nick")


def test_list_dir_shows_metadata_only(roots):
    write(f"{roots}/elsewhere/a.bin", "12345")
    result = readers.list_dir(f"{roots}/elsewhere")
    assert result["entries"][0]["name"] == "a.bin" and result["entries"][0]["size"] == 5
    with pytest.raises(readers.ReadError, match="home directories"):
        readers.list_dir(f"{roots}/home")


@pytest.mark.parametrize("arguments", [
    dict(unit="nessus; rm -rf /"), dict(since="$(reboot)"), dict(priority="everything"),
    dict(boot="--all"), dict(grep="x" * 300),
])
def test_journal_rejects_unsafe_inputs(arguments):
    with pytest.raises(readers.ReadError):
        readers.journal(**arguments)


def test_journal_builds_a_fixed_command(monkeypatch):
    commands = []
    monkeypatch.setattr(readers, "_run", lambda command, **kw: commands.append(command) or (["2020-01-01 a"], ""))
    result = readers.journal(unit="nessus-exporter.service", since="-3y", priority="err", lines=5)
    assert commands[0][:5] == ["journalctl", "--no-pager", "-o", "short-iso", "-q"]
    assert ["-u", "nessus-exporter.service"] == commands[0][5:7]
    assert commands[0][-2:] == ["-n", "5"] and result["entries"] == ["2020-01-01 a"]
    readers.journal(unit="x.service", lines=1, oldest_first=True)
    assert "-n" not in commands[1]


def test_journal_reports_errors_when_empty(monkeypatch):
    monkeypatch.setattr(readers, "_run", lambda command, **kw: ([], "Failed to parse timestamp\n"))
    assert readers.journal()["error"] == "Failed to parse timestamp"


def test_unit_details_reads_fixed_properties(monkeypatch, tmp_path):
    fragment = tmp_path / "x.service"
    fragment.write_text("[Service]\n")
    output = [f"FragmentPath={fragment}", "NRestarts=4", "ExecStart={ path=/opt/x ; argv[]=/opt/x --token=abc123 }",
              "Environment=SECRET=1"]
    monkeypatch.setattr(readers, "_run", lambda command, **kw: (output, ""))
    details = readers.unit("x.service")
    assert details["NRestarts"] == "4" and details["FragmentModified"]
    assert "abc123" not in details["ExecStart"]
    assert "Environment" not in details
    with pytest.raises(readers.ReadError):
        readers.unit("../../etc/passwd")


def test_units_parses_rows(monkeypatch):
    monkeypatch.setattr(readers, "_run", lambda command, **kw: (
        ["nessus-exporter.service loaded failed failed Nessus exporter"], ""))
    assert readers.units(state="failed")["units"][0] == {
        "unit": "nessus-exporter.service", "load": "loaded", "active": "failed", "sub": "failed",
        "description": "Nessus exporter"}


def test_disk_usage_reports_unreadable_directories(monkeypatch, roots):
    monkeypatch.setattr(readers, "_run", lambda command, **kw: (
        [f"5000000000\t{roots}/var/log", f"7000000000\t{roots}"],
        f"du: cannot read directory '{roots}/etc/private': Permission denied\n"))
    result = readers.disk_usage(roots, depth=1)
    assert result["largest"][0] == {"path": roots, "gb": 7.0}
    assert result["unreadable_count"] == 1 and result["note"]
    with pytest.raises(readers.ReadError):
        readers.disk_usage(roots, depth=9)


def test_packages_rejects_options():
    with pytest.raises(readers.ReadError):
        readers.packages("--admindir=/tmp")


def test_server_turns_read_errors_into_tool_errors():
    with pytest.raises(ToolError, match="Path must be absolute"):
        server.read_file("relative/path")


def test_readers_are_advertised():
    import asyncio

    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"journal", "journal_span", "list_units", "unit_details", "read_file", "file_info", "list_dir",
            "disk_usage", "packages", "package_owner"} <= names

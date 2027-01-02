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


def test_homes_reached_through_a_symlinked_home_root_are_refused(roots, monkeypatch, tmp_path):
    # /home itself a symlink to another disk, as on many servers.
    real = tmp_path / "data-home"
    (real / "nick").mkdir(parents=True)
    (real / "nick" / "notes").write_text("private\n")
    os.symlink(real, f"{roots}/linked-home")
    monkeypatch.setattr(readers, "HOMES", (f"{roots}/linked-home",))
    with pytest.raises(readers.ReadError, match="home directories"):
        readers.file_info(f"{real}/nick/notes")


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
    monkeypatch.setattr(readers, "_stream", lambda command, limit, **kw: commands.append(command) or (
        ["2020-01-02 b", "2020-01-01 a"], "", True))
    result = readers.journal(unit="nessus-exporter.service", since="-3y", priority="err", lines=5)
    assert commands[0][:5] == ["journalctl", "--no-pager", "-o", "short-iso", "-q"]
    assert ["-u", "nessus-exporter.service"] == commands[0][5:7]
    # Read newest first, returned oldest first.
    assert commands[0][-3:] == ["-r", "-n", "5"] and result["entries"] == ["2020-01-01 a", "2020-01-02 b"]
    assert result["complete"] is True and "note" not in result
    readers.journal(unit="x.service", lines=1, oldest_first=True)
    assert "-n" not in commands[1] and "-r" not in commands[1]


def test_journal_reports_errors_when_empty(monkeypatch):
    monkeypatch.setattr(readers, "_stream", lambda command, limit, **kw: ([], "Failed to parse timestamp\n", True))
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
            "disk_usage", "packages", "package_owner", "processes", "resources", "network", "connections", "mounts",
            "resolve"} <= names


# The privileged du wrapper and the reader's use of it.

import importlib.machinery
import importlib.util
import pathlib
import subprocess
import sys

WRAPPER = pathlib.Path(__file__).resolve().parent.parent / "deploy" / "clanker-du"


def load_wrapper():
    loader = importlib.machinery.SourceFileLoader("clanker_du", str(WRAPPER))
    spec = importlib.util.spec_from_loader("clanker_du", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.mark.parametrize("arguments, message", [
    (["--files0-from=/etc/shadow", "1"], "absolute"),
    (["/", "--max-depth=9"], "depth"),
    (["/", "1", "extra"], "usage"),
    (["/"], "usage"),
    (["/home/nick", "1"], "not measured"),
    (["/var/../root", "0"], "not measured"),
    (["/proc", "1"], "not measured"),
    (["/etc/hostname", "0"], "not a directory"),
])
def test_wrapper_refuses_unsafe_arguments(arguments, message):
    with pytest.raises(ValueError, match=message):
        load_wrapper().validate(arguments)


def test_wrapper_follows_symlinks_before_checking(tmp_path):
    link = tmp_path / "innocent"
    link.symlink_to("/home")
    with pytest.raises(ValueError, match="not measured"):
        load_wrapper().validate([str(link), "1"])


def test_wrapper_accepts_a_directory_and_depth():
    assert load_wrapper().validate(["/", "2"]) == ("/", 2)


def test_wrapper_reports_refusals_without_running_du():
    result = subprocess.run([sys.executable, "-I", str(WRAPPER), "--files0-from=/etc/passwd", "1"],
                            capture_output=True, text=True)
    assert result.returncode == 2 and result.stderr.startswith("clanker-du: ") and not result.stdout


def test_sudo_rule_allows_only_the_wrapper():
    rules = [line for line in (WRAPPER.parent / "clanker-on-call-mcp.sudoers").read_text().splitlines()
             if line and not line.startswith("#")]
    assert rules == ["clanker-on-call-mcp ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block tvguide.service",
                     "clanker-on-call-mcp ALL=(root) NOPASSWD: /usr/local/sbin/clanker-du *"]


def test_disk_usage_measures_as_root_when_the_wrapper_is_installed(monkeypatch, roots):
    commands = []
    monkeypatch.setattr(readers.os.path, "exists", lambda path: path == readers.PRIVILEGED_DU)
    monkeypatch.setattr(readers, "_run", lambda command, **kw: commands.append(command) or (
        [f"9000000000\t{roots}/opt", f"12000000000\t{roots}"], ""))
    result = readers.disk_usage(roots, depth=1)
    assert commands == [["sudo", "-n", readers.PRIVILEGED_DU, roots, "1"]]
    assert result["measured_as"] == "root" and result["complete"] and result["unreadable_count"] == 0


def test_disk_usage_falls_back_when_sudo_refuses(monkeypatch, roots):
    answers = iter([([], "sudo: a password is required\n"), ([f"1000\t{roots}"], "")])
    monkeypatch.setattr(readers.os.path, "exists", lambda path: path == readers.PRIVILEGED_DU)
    monkeypatch.setattr(readers, "_run", lambda command, **kw: next(answers))
    assert readers.disk_usage(roots, depth=0)["measured_as"] == "diagnostics account"


def test_disk_usage_passes_on_wrapper_refusals(monkeypatch, roots):
    monkeypatch.setattr(readers.os.path, "exists", lambda path: path == readers.PRIVILEGED_DU)
    monkeypatch.setattr(readers, "_run", lambda command, **kw: ([], "clanker-du: /x: not measured\n"))
    with pytest.raises(readers.ReadError, match="not measured"):
        readers.disk_usage(roots, depth=0)


def test_disk_usage_flags_partial_scans(monkeypatch, roots):
    monkeypatch.setattr(readers.os.path, "exists", lambda path: False)
    monkeypatch.setattr(readers, "_run", lambda command, **kw: ([f"5000\t{roots}/var"], ""))
    result = readers.disk_usage(roots, depth=1)
    assert result["complete"] is False and "time limit" in result["note"]


def test_disk_usage_inside_a_private_directory_reports_the_filesystem(monkeypatch, roots):
    private = f"{roots}/var/log/private"
    os.makedirs(private)
    real = os.statvfs
    monkeypatch.setattr(readers.os, "statvfs", lambda path: (_ for _ in ()).throw(PermissionError(13, "denied"))
                        if path == private else real(path))
    monkeypatch.setattr(readers.os.path, "exists", lambda path: path == readers.PRIVILEGED_DU)
    monkeypatch.setattr(readers, "_run", lambda command, **kw: ([f"9000000000\t{private}"], ""))
    result = readers.disk_usage(private, depth=0)
    assert result["measured_as"] == "root" and result["complete"] and result["filesystem_total_gb"] > 0


def test_unexpected_os_errors_reach_the_model_by_name(monkeypatch):
    def broken(*args):
        raise PermissionError(13, "Permission denied")
    broken.__name__ = "list_dir"
    monkeypatch.setattr(readers, "list_dir", broken)
    with pytest.raises(ToolError, match="list_dir failed: PermissionError Permission denied"):
        server.list_dir("/x")


def stat_line(pid, comm, state, ppid, ticks, start, rss, threads=1):
    # Fields after the command: state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt
    # utime stime cutime cstime priority nice num_threads itrealvalue starttime vsize rss
    return (f"{pid} ({comm}) {state} {ppid} 0 0 0 0 0 0 0 0 0 {ticks} 0 0 0 20 0 {threads} 0 {start} 0 {rss}"
            " 0 0 0 0\n")


@pytest.fixture
def proc(tmp_path, monkeypatch):
    """A fake /proc with a busy worker, a big idle cache, a zombie and a kernel thread."""
    base = tmp_path / "proc"
    base.mkdir()
    write(base / "stat", "cpu  100 0 50 800 40 0 0 10\nbtime 1767225600\n")
    write(base / "meminfo", "MemTotal: 1000000 kB\nMemAvailable: 250000 kB\nMemFree: 50000 kB\n"
                            "SwapTotal: 0 kB\nSwapFree: 0 kB\n")
    processes = {
        "101": ("worker", "R", 1, 500, 1000, 2500, "/usr/bin/python3\0worker.py\0--db-password\0hunter2\0"),
        "202": ("cache", "S", 1, 20, 2000, 100000, "/opt/cache/bin/cache\0--api-key=abc123\0"),
        "303": ("defunct", "Z", 101, 0, 3000, 0, ""),
        "2": ("kthreadd", "S", 0, 0, 0, 0, ""),
    }
    for pid, (comm, state, ppid, ticks, start, rss, cmdline) in processes.items():
        (base / pid).mkdir()
        write(base / pid / "stat", stat_line(pid, comm, state, ppid, ticks, start, rss))
        write(base / pid / "status", f"Name:\t{comm}\nUid:\t{os.getuid()}\t0\t0\t0\n")
        (base / pid / "cmdline").write_bytes(cmdline.encode())

    def sleep(seconds):
        # The worker uses 80 ticks during the sample; the cache uses none.
        write(base / "101" / "stat", stat_line("101", "worker", "R", 1, 580, 1000, 2500, threads=4))
        write(base / "stat", "cpu  160 0 60 820 40 0 0 20\nbtime 1767225600\n")

    monkeypatch.setattr(readers, "PROC", str(base))
    monkeypatch.setattr(readers, "TICKS", 100)
    monkeypatch.setattr(readers, "PAGE", 4096)
    monkeypatch.setattr(readers.time, "sleep", sleep)
    return base


def test_processes_sorts_by_current_cpu_not_lifetime(proc):
    result = readers.processes()
    first = result["processes"][0]
    assert first["pid"] == 101 and first["cpu_percent"] == 80.0 and first["threads"] == 4
    assert first["state"] == "running" and first["ppid"] == 1
    assert first["started"] == "2026-01-01T00:00:10+00:00"
    assert result["total_processes"] == 4 and result["states"]["zombie"] == 1


def test_processes_sorts_by_memory_and_filters(proc):
    result = readers.processes(sort="memory", limit=1)
    assert [p["pid"] for p in result["processes"]] == [202]
    assert result["processes"][0]["memory_mb"] == 409.6 and result["processes"][0]["memory_percent"] == 40.0
    assert [p["pid"] for p in readers.processes(match="CACHE")["processes"]] == [202]
    assert readers.processes(match="nothing-like-this")["processes"] == []


def test_processes_redact_secrets_in_command_lines(proc):
    commands = {p["pid"]: p["command"] for p in readers.processes()["processes"]}
    assert "hunter2" not in commands[101] and "--db-password <redacted>" in commands[101]
    assert "abc123" not in commands[202]
    assert commands[2] == "[kthreadd]"


def test_processes_started_during_the_sample_count_all_their_time(proc, monkeypatch):
    # pid 101 was reused: a new start time means the earlier ticks belonged to another process.
    write(proc / "101" / "stat", stat_line("101", "old", "S", 1, 9000, 500, 2500))
    monkeypatch.setattr(readers.time, "sleep", lambda seconds: write(
        proc / "101" / "stat", stat_line("101", "worker", "R", 1, 30, 1000, 2500)))
    assert readers.processes()["processes"][0]["cpu_percent"] == 30.0


@pytest.mark.parametrize("arguments", [{"sort": "age"}, {"match": "$(reboot)"}, {"limit": 0}, {"limit": 201}])
def test_processes_reject_unsafe_inputs(proc, arguments):
    with pytest.raises(readers.ReadError):
        readers.processes(**arguments)


def test_resources_reports_load_cpu_split_memory_and_pressure(proc):
    write(proc / "loadavg", "3.50 2.00 1.00 5/300 4242\n")
    write(proc / "uptime", "3600.00 100.00\n")
    write(proc / "vmstat", "nr_free_pages 1\noom_kill 2\n")
    (proc / "sys" / "fs").mkdir(parents=True)
    write(proc / "sys" / "fs" / "file-nr", "2048\t0\t100000\n")
    (proc / "pressure").mkdir()
    write(proc / "pressure" / "memory", "some avg10=12.50 avg60=3.00 avg300=1.00 total=1\n"
                                         "full avg10=5.00 avg60=1.00 avg300=0.50 total=1\n")
    result = readers.resources()
    assert result["load"] == {"1m": 3.5, "5m": 2.0, "15m": 1.0, "runnable": 5, "tasks": 300}
    assert result["cpu_percent"]["user"] == 60.0 and result["cpu_percent"]["steal"] == 10.0
    assert result["memory_mb"]["total"] == 1024.0 and result["memory_used_percent"] == 75.0
    assert result["pressure"]["memory"]["full"]["avg10"] == 5.0 and result["pressure"]["cpu"] is None
    assert result["open_files"] == {"open": 2048, "max": 100000} and result["oom_kills_since_boot"] == 2


def test_resources_without_pressure_support(proc):
    write(proc / "loadavg", "0.10 0.10 0.10 1/100 1\n")
    write(proc / "uptime", "10.0 5.0\n")
    result = readers.resources()
    assert result["pressure"] is None and result["open_files"] is None and result["oom_kills_since_boot"] is None


def test_resources_names_an_unlimited_file_limit(proc):
    write(proc / "loadavg", "0.10 0.10 0.10 1/100 1\n")
    write(proc / "uptime", "10.0 5.0\n")
    (proc / "sys" / "fs").mkdir(parents=True)
    write(proc / "sys" / "fs" / "file-nr", "1792\t0\t9223372036854775807\n")
    assert readers.resources()["open_files"] == {"open": 1792, "max": "unlimited"}


IP_ADDRESS = """[{"ifindex":2,"ifname":"ens18","flags":["UP"],"mtu":1500,"operstate":"UP","address":"bc:24:11:00:00:01",
"addr_info":[{"family":"inet","local":"192.0.2.54","prefixlen":24},{"family":"inet6","local":"fe80::1","prefixlen":64}]}]"""
IP_ROUTE = """[{"dst":"default","gateway":"192.0.2.1","dev":"ens18","protocol":"dhcp","metric":100,"flags":[]},
{"dst":"192.0.2.0/24","dev":"ens18","protocol":"kernel","prefsrc":"192.0.2.54","flags":[]}]"""
SS_LISTEN = """\
udp   UNCONN 0      0      127.0.0.53%lo:53        0.0.0.0:*
tcp   LISTEN 0      4096   0.0.0.0:8080        0.0.0.0:*
tcp   LISTEN 0      128    [::]:22            [::]:*"""
SS_ALL = """\
ESTAB 0 0 192.0.2.54:8080 192.0.2.4:51000
ESTAB 0 0 192.0.2.54:8080 192.0.2.4:51001
ESTAB 0 0 192.0.2.54:22 192.0.2.98:60000
ESTAB 0 0 192.0.2.54:41000 192.0.2.4:2049
TIME-WAIT 0 0 192.0.2.54:8080 192.0.2.4:50999
LISTEN 0 128 0.0.0.0:22 0.0.0.0:*
LISTEN 0 128 0.0.0.0:8080 0.0.0.0:*"""


def fake_commands(monkeypatch, answers):
    def run(command, **kwargs):
        return answers[" ".join(command)].splitlines(), ""
    monkeypatch.setattr(readers, "_run", run)


def test_network_reports_interfaces_routes_dns_and_listeners(monkeypatch):
    fake_commands(monkeypatch, {"ip -j address": IP_ADDRESS, "ip -j route": IP_ROUTE, "ss -H -tuln": SS_LISTEN,
                                "resolvectl dns": "Global:\nLink 2 (ens18): 192.0.2.2 192.0.2.3"})
    result = readers.network()
    assert result["interfaces"] == [{"name": "ens18", "state": "UP", "mtu": 1500, "mac": "bc:24:11:00:00:01",
                                     "addresses": ["192.0.2.54/24", "fe80::1/64"]}]
    assert result["routes"][0] == {"dst": "default", "gateway": "192.0.2.1", "dev": "ens18", "protocol": "dhcp",
                                   "metric": 100}
    assert result["dns_servers"] == {"Link 2 (ens18)": ["192.0.2.2", "192.0.2.3"]}
    assert result["listening"] == [{"protocol": "tcp", "address": "::", "port": "22"},
                                   {"protocol": "tcp", "address": "0.0.0.0", "port": "8080"},
                                   {"protocol": "udp", "address": "127.0.0.53%lo", "port": "53"}]


def test_network_names_unreadable_command_output(monkeypatch):
    fake_commands(monkeypatch, {"ip -j address": "not json"})
    with pytest.raises(readers.ReadError, match="ip returned unreadable output"):
        readers.network()


def test_connections_count_states_and_busiest_peers(monkeypatch):
    fake_commands(monkeypatch, {"ss -H -tan": SS_ALL})
    result = readers.connections()
    assert result["states"] == {"ESTAB": 4, "TIME-WAIT": 1, "LISTEN": 2} and result["total"] == 7
    assert result["entries"] == [
        {"direction": "inbound", "peer": "192.0.2.4", "service_port": "8080", "connections": 2},
        {"direction": "inbound", "peer": "192.0.2.98", "service_port": "22", "connections": 1},
        {"direction": "outbound", "peer": "192.0.2.4", "service_port": "2049", "connections": 1},
    ]
    with pytest.raises(readers.ReadError):
        readers.connections(limit=0)


MOUNTINFO_HOST = """\
22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw
23 22 0:5 / /proc rw,nosuid shared:2 - proc proc rw
24 22 0:40 / /mnt/xmltv rw,relatime shared:3 - nfs4 192.0.2.4:/mnt/tank/xmltv rw
25 22 8:3 / /home rw,relatime shared:4 - ext4 /dev/sda3 rw
26 22 7:1 / /snap/core/1 ro,nodev shared:5 - squashfs /dev/loop1 ro
27 22 8:4 / /srv/read\\040only ro,relatime shared:6 - ext4 /dev/sda4 ro
"""


def test_mounts_measure_local_filesystems_only(proc, monkeypatch):
    (proc / "1").mkdir(exist_ok=True)
    write(proc / "1" / "mountinfo", MOUNTINFO_HOST)
    monkeypatch.setattr(readers, "HOMES", ("/home",))
    statted = []

    class Stats:
        f_frsize, f_blocks, f_bfree, f_bavail, f_files, f_ffree = 4096, 1000, 400, 300, 100, 25

    monkeypatch.setattr(readers.os, "statvfs", lambda path: statted.append(path) or Stats())
    result = readers.mounts()
    rows = {row["target"]: row for row in result["entries"]}
    assert result["seen_from"] == "host" and result["pseudo_filesystems_skipped"] == 2
    assert rows["/"]["used_percent"] == 66.7 and rows["/"]["inodes_used_percent"] == 75.0
    assert rows["/mnt/xmltv"]["usage"] == "network filesystem not measured"
    assert rows["/mnt/xmltv"]["source"] == "192.0.2.4:/mnt/tank/xmltv"
    assert rows["/home"]["usage"] == "hidden from the diagnostics service"
    assert rows["/srv/read only"]["read_only"] is True
    assert statted == ["/", "/srv/read only"]


def test_resolve_validates_and_reports(monkeypatch):
    import socket

    for bad in ("-n evil", "a b", "x" * 300, "", "host;reboot"):
        with pytest.raises(readers.ReadError):
            readers.resolve(bad)
    monkeypatch.setattr(socket, "getaddrinfo", lambda name, port, proto: [
        (2, 1, 6, "", ("192.0.2.4", 0)), (2, 1, 6, "", ("192.0.2.4", 0))])
    assert readers.resolve("nas.home.arpa")["addresses"] == ["192.0.2.4"]

    def fail(name, port, proto):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    assert readers.resolve("missing.home.arpa") == {
        "name": "missing.home.arpa", "resolved": False, "error": "Name or service not known",
        "ms": readers.resolve("missing.home.arpa")["ms"]}


def test_slow_commands_return_what_arrived():
    lines, _, complete = readers._stream(["sh", "-c", "echo one; echo two; sleep 5; echo three"], 10, timeout=1)
    assert lines == ["one", "two"] and complete is False
    lines, _, complete = readers._stream(["sh", "-c", "echo one; echo two"], 10, timeout=5)
    assert lines == ["one", "two"] and complete is True
    lines, _, complete = readers._stream(["sh", "-c", "yes line"], 3, timeout=5)
    assert lines == ["line"] * 3 and complete is True


def test_a_timed_out_journal_search_keeps_its_newest_entries(monkeypatch):
    monkeypatch.setattr(readers, "_stream", lambda command, limit, **kw: (
        ["2027-01-02T02:00:00+0000 host kernel: nfs: server not responding",
         "2026-12-20T10:00:00+0000 host kernel: nfs: server not responding"], "", False))
    result = readers.journal(since="-30d", grep="nfs", lines=100)
    assert result["complete"] is False and len(result["entries"]) == 2
    assert "Entries earlier than 2026-12-20T10:00:00+0000 were not searched" in result["note"]


def test_journal_span_survives_a_slow_boot_listing(monkeypatch):
    monkeypatch.setattr(readers, "_stream", lambda command, limit, **kw: (["2026-08-28 first"], "", True))

    def slow(command, **kwargs):
        raise readers.ReadError("journalctl timed out after 10 s")

    monkeypatch.setattr(readers, "_run", slow)
    span = readers.journal_span()
    assert span["first_entry"] == "2026-08-28 first" and span["boots_retained"] is None

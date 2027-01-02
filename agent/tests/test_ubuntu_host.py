import asyncio
import json

import pytest

from clanker_on_call import config, diagnostics
from clanker_on_call.monitoring.checks.health import UbuntuHostProbe
from clanker_on_call.monitoring.checks.runner import Status, run_check
from clanker_on_call.services.vm import UbuntuMcpClient, parse_host


def host(**changes):
    status = {
        "uptime_seconds": 3 * 86400, "load": [0.8, 0.6, 0.5], "cpus": 4, "memory_total_gb": 8.0,
        "memory_available_percent": 40.0, "swap_used_percent": 5.0,
        "disks": [{"mount": "/", "used_percent": 55.0, "available_gb": 40.0},
                  {"mount": "/mnt/xmltv", "error": "network filesystem not measured"}],
        "system_state": "running", "failed_units": 0, "reboot_required": False, "time_synchronized": True,
    }
    status.update(changes)
    return status


class FakeVm:
    def __init__(self, status):
        self.status = status

    def host_status(self):
        if isinstance(self.status, Exception):
            raise self.status
        return parse_host(self.status)


def probe(status, disk_max=90, memory_min=10):
    return run_check(UbuntuHostProbe(FakeVm(status), disk_max, memory_min))


def test_healthy_summary_and_measurements():
    result = probe(host())
    assert result.status is Status.OK and result.condition == "Healthy"
    assert result.summary == "Up 3.0 d · load 0.20/CPU · memory 40% available · fullest disk / 55%"
    assert [m.key for m in result.measurements] == ["disk_used", "memory_available", "load_per_cpu", "uptime"]
    assert result.measurements[0].target == 90 and result.measurements[0].direction == "max"


@pytest.mark.parametrize("changes, summary", [
    ({"disks": [{"mount": "/", "used_percent": 93.5, "available_gb": 2.0}]}, "/ 93.5% used"),
    ({"disks": [{"mount": "/srv", "error": "not mounted"}]}, "/srv not mounted"),
    ({"memory_available_percent": 4.0}, "memory 4% available"),
    ({"system_state": "degraded", "failed_units": 2}, "2 failed units"),
    ({"system_state": "degraded", "failed_units": None}, "systemd degraded"),
    ({"time_synchronized": False}, "clock not synchronized"),
])
def test_problems_fail_as_degraded(changes, summary):
    result = probe(host(**changes))
    assert result.status is Status.FAILING and result.condition == "Degraded"
    assert result.summary == summary


def test_pending_reboot_and_unknown_fields_do_not_fail():
    result = probe(host(reboot_required=True, system_state=None, failed_units=None, time_synchronized=None,
                        memory_available_percent=None))
    assert result.status is Status.OK
    assert result.summary.endswith(" · reboot pending")
    assert [m.key for m in result.measurements] == ["disk_used", "load_per_cpu", "uptime"]


@pytest.mark.parametrize("changes", [
    {"load": [1, 2]}, {"cpus": 0}, {"cpus": True}, {"uptime_seconds": -1}, {"uptime_seconds": "3d"},
    {"memory_available_percent": float("nan")}, {"disks": [{"mount": "relative", "used_percent": 1}]},
    {"disks": [{"mount": "/", "error": "private text"}]}, {"system_state": "private"},
    {"failed_units": True}, {"reboot_required": None}, {"time_synchronized": "yes"},
])
def test_malformed_status_is_unknown(changes):
    result = probe(host(**changes))
    assert result.status is Status.UNKNOWN
    assert "private" not in result.summary


def test_parse_drops_unknown_fields():
    parsed = parse_host(host(extra="private", disks=[{"mount": "/", "used_percent": 1, "available_gb": 9,
                                                       "device": "private"}]))
    assert "private" not in json.dumps(parsed)


@pytest.fixture
def vm_settings(monkeypatch):
    for name, value in {"CLANKER_INCLUDE_XMLTV": "false", "JELLYFIN_API_HOST": "unused", "JELLYFIN_API_KEY": "test",
                        "VM_MCP_URL": "http://unused/mcp", "VM_MCP_TOKEN": "test", "GUIDE_CHANNELS": "24.1"}.items():
        monkeypatch.delenv(name + "_FILE", raising=False)
        monkeypatch.setenv(name, value)
    for name in ("UBUNTU_HOST_METRICS", "UBUNTU_DISK_MAX_USED_PERCENT", "UBUNTU_MEMORY_MIN_AVAILABLE_PERCENT"):
        monkeypatch.delenv(name, raising=False)


def test_opt_in_and_thresholds(vm_settings, monkeypatch):
    assert "ubuntu-host" not in {c.name for c in config.load_checks()}
    assert "get_ubuntu_host" not in config.investigation_tools()
    monkeypatch.setenv("UBUNTU_HOST_METRICS", "true")
    monkeypatch.setenv("UBUNTU_DISK_MAX_USED_PERCENT", "80")
    check = next(c for c in config.load_checks() if c.name == "ubuntu-host")
    assert (check.disk_max, check.memory_min) == (80, 10)
    for name, value in (("UBUNTU_HOST_METRICS", "yes"), ("UBUNTU_DISK_MAX_USED_PERCENT", "100"),
                        ("UBUNTU_MEMORY_MIN_AVAILABLE_PERCENT", "low")):
        monkeypatch.setenv(name, value)
        with pytest.raises(config.SettingError):
            config.load_checks()
        monkeypatch.setenv(name, {"UBUNTU_HOST_METRICS": "true"}.get(name, "50"))


def test_tool_reads_only_host_status(vm_settings, monkeypatch):
    monkeypatch.setenv("UBUNTU_HOST_METRICS", "true")
    calls = []

    async def read(self, name):
        calls.append(name)
        return json.dumps(host())

    monkeypatch.setattr(UbuntuMcpClient, "read", read)
    factory = next(f for spec, f in config.tool_factories().items() if spec.name == "get_ubuntu_host")
    observation = asyncio.run(diagnostics._probe("get_ubuntu_host", factory, {}, config.Limits()))
    assert calls == ["host_status"]
    assert observation.data["cpus"] == 4
    assert diagnostics._summary("get_ubuntu_host", observation, 24) == (True, "systemd running, 0 failed units, MCP at unrecorded")


def test_client_allowlist_rejects_other_tools():
    with pytest.raises(PermissionError):
        asyncio.run(UbuntuMcpClient("http://unused/mcp", "t").read("tvguide_rerun_export"))


def test_installed_revision_is_kept_only_when_well_formed():
    assert parse_host(host(revision="d1d52be0a1b2-dirty"))["revision"] == "d1d52be0a1b2-dirty"
    assert parse_host(host())["revision"] is None  # servers before the stamp
    assert parse_host(host(revision="<script>"))["revision"] is None
    assert parse_host(host(revision=42))["revision"] is None

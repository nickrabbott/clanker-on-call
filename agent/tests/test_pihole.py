import asyncio
import json
import socket
import struct
import time
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from clanker_on_call import config, diagnostics
from clanker_on_call.monitoring.checks.runner import Status, run_check
from clanker_on_call.services import pihole
from clanker_on_call.services.pihole import build_query, parse_response

IP = "192.0.2.53"


def answer(query: bytes, rcode=0, addresses=(), cname=False) -> bytes:
    """Echo the question and append answers. Uses name compression like real servers."""
    ident = struct.unpack("!H", query[:2])[0]
    records = b""
    count = len(addresses)
    if cname:
        target = b"\x03cdn\x07example\x03net\x00"
        records += b"\xc0\x0c" + struct.pack("!HHIH", 5, 1, 60, len(target)) + target
        count += 1
    for address in addresses:
        records += b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(address)
    header = struct.pack("!HHHHHH", ident, 0x8180 | rcode, 1, count, 0, 0)
    return header + query[12:] + records


# Wire format

def test_query_and_compressed_answers():
    query = build_query(0x1234, "pi.hole")
    assert query[:2] == b"\x12\x34" and b"\x02pi\x04hole\x00" in query
    assert parse_response(answer(query, 0, ["192.0.2.53"]), 0x1234) == (0, ["192.0.2.53"])
    assert parse_response(answer(query, 0, ["198.51.100.7"], cname=True), 0x1234) == (0, ["198.51.100.7"])
    assert parse_response(answer(query, 3), 0x1234) == (3, [])


@pytest.mark.parametrize("mangle", [
    lambda r: r[:11],                                   # short header
    lambda r: b"\x00\x01" + r[2:],                      # wrong ID
    lambda r: r[:2] + b"\x01\x00" + r[4:],              # not a response
    lambda r: r[:-3],                                   # truncated answer data
    lambda r: r[:12] + b"\x40" + r[13:],                # invalid label type
])
def test_malformed_responses_are_rejected(mangle):
    query = build_query(7, "example.com")
    with pytest.raises(ValueError):
        parse_response(mangle(answer(query, 0, ["198.51.100.7"])), 7)


@pytest.mark.parametrize("name", ["", "a..b", "x" * 64 + ".com", "ünicode.com"])
def test_invalid_names(name):
    with pytest.raises(ValueError):
        build_query(1, name)


class FakeSocket:
    """Connected UDP socket that first delivers a stray datagram, then the real answer."""

    def __init__(self, *args):
        self.sent = None
        self.connected = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connect(self, address):
        self.connected = address

    def send(self, data):
        self.sent = data

    def settimeout(self, value):
        assert 0 < value <= 3

    def recv(self, size):
        if not hasattr(self, "stray"):
            self.stray = True
            return b"\xff\xff" + answer(self.sent, 0, ["203.0.113.66"])[2:]
        return answer(self.sent, 0, ["198.51.100.7"])


def test_resolve_ignores_stray_datagrams(monkeypatch):
    sockets = []
    monkeypatch.setattr(pihole.socket, "socket", lambda *a: sockets.append(FakeSocket()) or sockets[-1])
    code, addresses, elapsed = pihole.resolve(IP, "example.com")
    assert (code, addresses) == (0, ["198.51.100.7"]) and elapsed >= 0
    assert sockets[0].connected == (IP, 53)


# DNS check

@pytest.fixture
def lab(monkeypatch):
    for name, value in {
        "PIHOLE_IP": IP, "CLANKER_INCLUDE_XMLTV": "false", "JELLYFIN_API_HOST": "unused",
        "JELLYFIN_API_KEY": "test", "VM_MCP_URL": "http://unused", "VM_MCP_TOKEN": "test", "GUIDE_CHANNELS": "24.1",
    }.items():
        monkeypatch.delenv(name + "_FILE", raising=False)
        monkeypatch.setenv(name, value)
    for name in ("PIHOLE_PASSWORD", "PIHOLE_API_URL", "PIHOLE_API_VERSION", "PIHOLE_BLOCKED_DOMAIN",
                 "PIHOLE_TEST_DOMAIN", "PIHOLE_GRAVITY_MAX_DAYS"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name + "_FILE", raising=False)


def fake_dns(monkeypatch, replies):
    def resolve(ip, name, port=53):
        assert ip == IP and port == 53
        reply = replies[name]
        if isinstance(reply, Exception):
            raise reply
        code, addresses = reply
        return code, addresses, 12.5
    monkeypatch.setattr(pihole, "resolve", resolve)


def dns_check():
    return next(c for c in config.load_checks() if c.name == "pihole")


HEALTHY = {"pi.hole": (0, [IP]), "example.com": (0, ["198.51.100.7"])}


@pytest.mark.parametrize("replies, status, condition, summary", [
    (HEALTHY, Status.OK, "Healthy", "Upstream resolving · 12.5 ms"),
    ({**HEALTHY, "example.com": (2, [])}, Status.FAILING, "Degraded", "Upstream not resolving"),
    ({**HEALTHY, "example.com": TimeoutError()}, Status.FAILING, "Degraded", "Upstream not resolving"),
    ({**HEALTHY, "pi.hole": (2, [])}, Status.FAILING, "Unhealthy", "pi.hole not answered"),
    ({**HEALTHY, "pi.hole": TimeoutError()}, Status.UNKNOWN, None, None),
    ({**HEALTHY, "pi.hole": ConnectionRefusedError()}, Status.UNKNOWN, None, None),
])
def test_dns_health(lab, monkeypatch, replies, status, condition, summary):
    fake_dns(monkeypatch, replies)
    result = run_check(dns_check())
    assert result.status is status and result.condition == condition
    if summary:
        assert result.summary == summary
    if status is Status.OK:
        assert [m.key for m in result.measurements] == ["latency"]


@pytest.mark.parametrize("reply, blocked", [
    ((0, ["0.0.0.0"]), True), ((3, []), True), ((0, []), True), ((0, [IP]), True),
    ((0, ["198.51.100.9"]), False), ((0, ["0.0.0.0", "198.51.100.9"]), False), (TimeoutError(), False),
])
def test_blocking_probe(lab, monkeypatch, reply, blocked):
    monkeypatch.setenv("PIHOLE_BLOCKED_DOMAIN", "ads.example.net")
    fake_dns(monkeypatch, {**HEALTHY, "ads.example.net": reply})
    result = run_check(dns_check())
    assert result.status is (Status.OK if blocked else Status.FAILING)
    assert result.summary.endswith("blocking effective" if blocked else "test domain not blocked")


def test_dns_tool_and_settings(lab, monkeypatch):
    fake_dns(monkeypatch, HEALTHY)
    factory = next(f for spec, f in config.tool_factories().items() if spec.name == "get_pihole_dns")
    observation = asyncio.run(diagnostics._probe("get_pihole_dns", factory, {}, config.Limits()))
    assert diagnostics._summary("get_pihole_dns", observation, 24) == (True, "pi.hole answered, upstream resolving")
    assert "get_pihole_stats" not in config.investigation_tools()
    assert "pihole-blocking" not in {c.name for c in config.load_checks()}
    for name, value in [("PIHOLE_IP", "pi.hole"), ("PIHOLE_TEST_DOMAIN", "https://example.com"),
                        ("PIHOLE_BLOCKED_DOMAIN", "bad domain"), ("PIHOLE_API_VERSION", "4"),
                        ("PIHOLE_GRAVITY_MAX_DAYS", "0")]:
        monkeypatch.setenv(name, value)
        if name == "PIHOLE_GRAVITY_MAX_DAYS":
            monkeypatch.setenv("PIHOLE_API_VERSION", "5")
        with pytest.raises(config.SettingError):
            config.load_checks()
        # Restore a valid configuration before the next case.
        if name == "PIHOLE_IP":
            monkeypatch.setenv("PIHOLE_IP", IP)
        else:
            monkeypatch.delenv(name)
        monkeypatch.delenv("PIHOLE_API_VERSION", raising=False)
    monkeypatch.delenv("PIHOLE_IP")
    assert not any(c.name.startswith("pihole") for c in config.load_checks())


# Statistics API

TOKEN = "f" * 64


def v5_summary(status="enabled", days_old=2, domains=123456, total=1000, blocked=182, exists=True):
    return {"domains_being_blocked": domains, "dns_queries_today": total, "ads_blocked_today": blocked,
            "ads_percentage_today": 18.2, "unique_clients": 9, "status": status, "privacy_level": 0,
            "gravity_last_updated": {"file_exists": exists, "absolute": int(time.time() - days_old * 86400),
                                     "relative": {"days": days_old, "hours": 0, "minutes": 0}}}


def respond_json(payload, status=200):
    if isinstance(payload, Exception):
        raise payload
    if status != 200:
        raise HTTPError("private", status, "private", {}, BytesIO(b"private"))
    response = BytesIO(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    response.status = 200
    return response


def stats_check(monkeypatch, version, password=TOKEN):
    monkeypatch.setenv("PIHOLE_API_VERSION", version)
    if password:
        monkeypatch.setenv("PIHOLE_PASSWORD", password)
    return next(c for c in config.load_checks() if c.name == "pihole-blocking")


@pytest.mark.parametrize("payload, status, summary", [
    (v5_summary(), Status.OK, "Blocking enabled · 123,456 list domains · 18.2% blocked (today) · lists 2 d old"),
    (v5_summary(status="disabled"), Status.FAILING, None),
    (v5_summary(days_old=30), Status.FAILING, None),
    (v5_summary(exists=False), Status.FAILING, None),
    (v5_summary(domains=0), Status.FAILING, None),
    ([], Status.UNKNOWN, None),
    ({"status": "private"}, Status.UNKNOWN, None),
    (v5_summary(total="1,000"), Status.UNKNOWN, None),
    (b"<html>private</html>", Status.UNKNOWN, None),
])
def test_v5_statistics(lab, monkeypatch, payload, status, summary):
    check = stats_check(monkeypatch, "5")

    def respond(request, timeout):
        assert request.get_method() == "GET" and timeout == 5
        assert request.full_url == f"http://{IP}/admin/api.php?summaryRaw&auth={TOKEN}"
        return respond_json(payload)

    with patch("urllib.request.urlopen", side_effect=respond):
        result = run_check(check)
    assert result.status is status
    if summary:
        assert result.summary == summary
        keys = [m.key for m in result.measurements]
        assert keys == ["percent_blocked", "list_domains", "gravity_age"]
    assert TOKEN not in repr(result) and "private" not in repr(result)


def test_v5_tool_hides_token(lab, monkeypatch):
    stats_check(monkeypatch, "5")
    factory = next(f for spec, f in config.tool_factories().items() if spec.name == "get_pihole_stats")
    with patch("urllib.request.urlopen", side_effect=lambda r, timeout: respond_json({}, 404)):
        observation = asyncio.run(diagnostics._probe("get_pihole_stats", factory, {}, config.Limits()))
    assert "v5 API not found" in observation.data["error"]
    assert TOKEN not in repr(observation)


def test_v6_logs_in_reads_and_logs_out(lab, monkeypatch):
    check = stats_check(monkeypatch, "6")
    calls = []
    summary = {"queries": {"total": 2000, "blocked": 500, "percent_blocked": 25.0},
               "gravity": {"domains_being_blocked": 99, "last_update": int(time.time() - 86400)}}

    def respond(request, timeout):
        calls.append((request.get_method(), request.full_url.removeprefix(f"http://{IP}"),
                      request.get_header("X-ftl-sid")))
        if request.get_method() == "POST":
            assert json.loads(request.data) == {"password": TOKEN}
            return respond_json({"session": {"valid": True, "sid": "session-id", "validity": 1800}})
        if request.get_method() == "DELETE":
            return respond_json(b"")
        if request.full_url.endswith("/api/dns/blocking"):
            return respond_json({"blocking": "enabled", "timer": None})
        return respond_json(summary)

    with patch("urllib.request.urlopen", side_effect=respond):
        result = run_check(check)
    assert result.status is Status.OK
    assert result.summary == "Blocking enabled · 99 list domains · 25% blocked (24 h) · lists 1 d old"
    assert calls == [("POST", "/api/auth", None), ("GET", "/api/dns/blocking", "session-id"),
                     ("GET", "/api/stats/summary", "session-id"), ("DELETE", "/api/auth", "session-id")]


def test_v6_logs_out_even_when_reading_fails(lab, monkeypatch):
    check = stats_check(monkeypatch, "6")
    methods = []

    def respond(request, timeout):
        methods.append(request.get_method())
        if request.get_method() == "POST":
            return respond_json({"session": {"valid": True, "sid": "session-id"}})
        if request.get_method() == "DELETE":
            return respond_json({}, 410)
        return respond_json(b"private")

    with patch("urllib.request.urlopen", side_effect=respond):
        assert run_check(check).status is Status.UNKNOWN
    assert methods == ["POST", "GET", "DELETE"]


def test_v6_rejected_password(lab, monkeypatch):
    check = stats_check(monkeypatch, "6")
    with patch("urllib.request.urlopen", side_effect=lambda r, timeout: respond_json({}, 401)):
        result = run_check(check)
    assert result.status is Status.UNKNOWN and TOKEN not in repr(result)


def test_v5_without_password(lab, monkeypatch):
    check = stats_check(monkeypatch, "5", password=None)

    def respond(request, timeout):
        assert request.full_url == f"http://{IP}/admin/api.php?summaryRaw"
        return respond_json(v5_summary())

    with patch("urllib.request.urlopen", side_effect=respond):
        assert run_check(check).status is Status.OK


def test_password_alone_does_not_enable_statistics(lab, monkeypatch):
    monkeypatch.setenv("PIHOLE_PASSWORD", TOKEN)
    assert "pihole-blocking" not in {c.name for c in config.load_checks()}

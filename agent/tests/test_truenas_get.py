import asyncio
import hashlib
import http.client
import io
import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from clanker_on_call.config import load_truenas, tool_factories
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services import truenas_reads
from clanker_on_call.services.truenas import hide_secrets, refused_read
from clanker_on_call.tools import truenas


@pytest.fixture
def peer(monkeypatch):
    sock = Mock()
    sock.getpeercert.return_value = b"cert"
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", lambda conn: setattr(conn, "sock", sock))
    monkeypatch.setenv("TRUENAS_URL", "https://nas.invalid:8443")
    monkeypatch.setenv("TRUENAS_CERT_SHA256", hashlib.sha256(b"cert").digest().hex(":"))
    monkeypatch.setenv("TRUENAS_API_KEY", "fake-key-0123456789")
    return sock


def reply(peer, data, status=200):
    body = json.dumps(data).encode()
    peer.makefile.return_value = io.BytesIO(
        f"HTTP/1.1 {status} test\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)


def sent(peer):
    return peer.sendall.call_args.args[0]


def get(arguments, budget=30000):
    tool = truenas.TrueNasGetTool(load_truenas().read, budget, ("fake-key-0123456789",))
    return asyncio.run(tool.execute(truenas.TrueNasGetArguments(**arguments)))


def test_reads_a_path_with_get_only(peer):
    reply(peer, {"version": "TrueNAS-SCALE-24.10.2", "uptime_seconds": 100})
    result = get({"path": "system/info"})
    assert result == {"path": "system/info", "result": {"version": "TrueNAS-SCALE-24.10.2", "uptime_seconds": 100}}
    assert sent(peer).startswith(b"GET /api/v2.0/system/info HTTP/1.1")


def test_lists_are_paged_and_filtered_on_the_server(peer):
    reply(peer, [{"name": f"tank/d{n}"} for n in range(120)])
    result = get({"path": "pool/dataset", "filters": {"pool": "tank", "encrypted": True}, "limit": 10, "offset": 100})
    assert b"GET /api/v2.0/pool/dataset?pool=tank&encrypted=true " in sent(peer)
    assert result["total"] == 120 and result["items"][0] == {"name": "tank/d100"} and result["more"] is True


def test_secret_fields_are_hidden_but_flags_stay(peer):
    reply(peer, [{"username": "nick", "unixhash": "$6$abc", "password_disabled": False,
                  "sshpubkey": "ssh-ed25519 AAAA", "smb": True},
                 {"name": "cert", "privatekey": "-----BEGIN PRIVATE KEY-----x", "certificate": "PUBLIC",
                  "until": "2027-03-01"}])
    items = get({"path": "user"})["items"]
    assert items[0]["unixhash"] == "[redacted]" and items[0]["password_disabled"] is False
    assert items[0]["sshpubkey"] == "ssh-ed25519 AAAA"
    assert items[1]["privatekey"] == "[redacted]" and items[1]["until"] == "2027-03-01"


def test_nested_secrets_and_the_key_itself_are_hidden():
    data = {"bindpw": "x", "attributes": {"secret_key": "y"}, "options": {"smtp": {"pass": "z", "user": "u"}},
            "community": "public", "api_key": "k", "token_ttl": 60}
    assert hide_secrets(data) == {"bindpw": "[redacted]", "attributes": "[redacted]",
                                  "options": {"smtp": {"pass": "[redacted]", "user": "u"}},
                                  "community": "[redacted]", "api_key": "[redacted]", "token_ttl": 60}


@pytest.mark.parametrize("path, reason", [
    ("api_key", "credentials"), ("keychaincredential/id/3", "credentials"), ("cloudsync/credentials", "credentials"),
    ("kerberos/keytab/system_keytab_list", "credentials"), ("system/advanced/sed_global_password", "credentials"),
    ("core/sessions", "credentials"),
    # Actions TrueNAS serves as GET. A verb check missed several of these.
    ("boot/scrub", "Changes state"), ("failover/force_master", "Changes state"),
    ("interface/checkin", "Changes state"), ("truenas/accept_eula", "Changes state"),
    ("jbof/reapply_config", "Changes state"), ("system/general/ui_restart", "Changes state"),
    ("update/download", "Changes state"),
    # Anything not reviewed, including POST-only operations.
    ("system/reboot", "Not a reviewed read"), ("vm/id/1/start", "Not a reviewed read"),
    ("app/redeploy", "Not a reviewed read"), ("pool/nonsense", "Reads under pool: pool,"),
    ("../etc/passwd", "API path"), ("/pool", "API path"), ("pool?x=1", "API path"),
])
def test_refused_paths_never_reach_truenas(peer, path, reason):
    assert reason in (refused_read(path) or "")
    assert "error" in load_truenas().read(path)
    peer.sendall.assert_not_called()


@pytest.mark.parametrize("path", ["pool", "pool/id/1", "pool/dataset", "alert/list", "system/info", "disk",
                                  "app/id/jellyfin", "vm/device", "smart/test/results", "zfs/snapshot"])
def test_reviewed_reads_are_allowed(path):
    assert refused_read(path) is None


def test_the_lists_do_not_overlap():
    assert not truenas_reads.ALLOWED & (truenas_reads.ACTIONS | truenas_reads.CREDENTIALS)
    assert len(truenas_reads.ALLOWED) == 297


def test_agent_schema_rejects_malformed_paths_and_filters():
    for bad in ({"path": "/pool"}, {"path": "pool/../x"[0:0] or ""}, {"path": "pool", "filters": {"Name;": "x"}},
                {"path": "pool", "filters": {f"f{n}": 1 for n in range(6)}}, {"path": "pool", "limit": 501}):
        with pytest.raises(ValidationError):
            truenas.TrueNasGetArguments(**bad)


def test_errors_carry_truenas_reason_without_the_key(peer):
    reply(peer, {"message": "Method not found for fake-key-0123456789"}, status=422)
    result = get({"path": "pool/id/99"})
    assert result["error"] == "TrueNAS HTTP 422" and "Method not found" in result["detail"]
    assert "fake-key-0123456789" not in json.dumps(result)


def test_large_results_are_fitted_not_dropped(peer):
    reply(peer, [{"name": f"snap{n}", "note": "x" * 200} for n in range(500)])
    result = get({"path": "zfs/snapshot", "limit": 500}, budget=5000)
    assert result["items"][0]["name"] == "snap0" and result["omitted"] > 0


def test_registered_and_permitted_when_truenas_is_configured(peer):
    assert truenas.GET in tool_factories() and truenas.GET.name in GuideReads.names


def test_dataset_trees_and_properties_are_compacted(peer):
    prop = lambda v: {"value": v, "rawvalue": v, "parsed": v, "source": "LOCAL"}  # noqa: E731
    child = {"name": "tank/apps", "used": prop("1G"), "children": []}
    reply(peer, [{"name": "tank", "used": prop("5G"), "compression": prop("LZ4"), "children": [child]}, child])
    items = get({"path": "pool/dataset"})["items"]
    assert items[0] == {"name": "tank", "used": "5G", "compression": "LZ4", "children": ["tank/apps"]}
    assert items[1]["used"] == "1G"


def test_fields_select_what_each_item_keeps(peer):
    reply(peer, [{"name": f"d{n}", "used": n, "big": "x" * 5000} for n in range(20)])
    result = get({"path": "pool/dataset", "fields": ["name", "used"]}, budget=4000)
    assert result["items"][0] == {"name": "d0", "used": 0} and len(result["items"]) == 20


def test_items_too_large_to_fit_suggest_fields(peer):
    reply(peer, [{"name": "d", "big": "x" * 9000}])
    result = get({"path": "pool/dataset"}, budget=4000)
    assert result["items"] == [] and "fields" in result["hint"]

"""grafana_get against a local HTTP server that answers like Grafana."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services import grafana_reads
from clanker_on_call.services.observability import GRAFANA_READS, GrafanaReader
from clanker_on_call.tools.observability import GrafanaGetArguments, GrafanaGetTool

TOKEN = "glsa_0123456789abcdef"


class Grafana(BaseHTTPRequestHandler):
    requests: list = []

    def log_message(self, format, *args):
        """Keep test output quiet."""

    def reply(self, body, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        Grafana.requests.append((self.command, url.path, params, self.headers.get("Authorization")))
        if url.path == "/api/prometheus/grafana/api/v1/rules":
            return self.reply({"status": "success", "data": {"groups": [{"name": "disk", "rules": [
                {"name": "Root filesystem full", "state": "firing", "health": "ok"}]}]}})
        if url.path == "/api/datasources":
            return self.reply([{"uid": "a", "name": "loki", "type": "loki", "url": "",
                                "secureJsonFields": {"basicAuthPassword": True}, "basicAuthPassword": "x"},
                               {"uid": "b", "name": "loki-1", "type": "loki", "url": "http://loki:3100"}])
        if url.path == "/api/admin/settings":
            return self.reply({"message": "You'll need additional permissions to perform this action."}, 403)
        self.reply({"message": "Not found"}, 404)

    def do_POST(self):
        Grafana.requests.append((self.command, self.path, {}, None))
        self.reply({}, 405)


@pytest.fixture
def grafana():
    Grafana.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Grafana)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield GrafanaReader(f"http://127.0.0.1:{server.server_port}", TOKEN)
    server.shutdown()


def get(reader, **arguments):
    return asyncio.run(GrafanaGetTool(reader, 30000).execute(GrafanaGetArguments(**arguments)))


def test_alert_rule_state_is_read_with_get_and_the_token(grafana):
    result = get(grafana, path="/prometheus/grafana/api/v1/rules", params={"state": "firing"})
    assert result["result"]["data"]["groups"][0]["rules"][0]["state"] == "firing"
    method, path, params, auth = Grafana.requests[-1]
    assert method == "GET" and path == "/api/prometheus/grafana/api/v1/rules" and params == {"state": "firing"}
    assert auth == f"Bearer {TOKEN}"


def test_lists_page_and_secrets_are_hidden(grafana):
    result = get(grafana, path="/datasources", fields=["name", "url", "basicAuthPassword"])
    assert result["total"] == 2 and result["items"][0] == {"name": "loki", "url": "", "basicAuthPassword": "[redacted]"}


def test_permission_refusals_carry_grafanas_reason(grafana):
    result = get(grafana, path="/admin/settings")
    assert "403" in result["error"] and "additional permissions" in result["reason"]


@pytest.mark.parametrize("path, params, reason", [
    ("/snapshots-delete/abc", {}, "deletes a snapshot"),
    ("/user/email/update", {}, "email address change"),
    ("/datasources/proxy/uid/b/loki/api/v1/labels", {}, "proxies"),
    ("/datasources/uid/b/resources/labels", {}, "proxies"),
    ("/v1/provisioning/contact-points/export", {}, "decrypt"),
    ("/v1/provisioning/contact-points", {"decrypt": True}, "does not take decrypt"),
    ("/serviceaccounts/1/tokens", {}, "tokens"),
    ("/admin/ldap/status", {}, "LDAP"),
    ("/dashboards/db", {}, "Reads under /dashboards"),
])
def test_refused_reads_never_reach_grafana(grafana, path, params, reason):
    assert reason in (GRAFANA_READS.refusal(path, params) or "")
    assert "error" in grafana.read(path, params)
    assert Grafana.requests == []


def test_lists_are_disjoint_and_alert_state_is_added():
    allowed = set(grafana_reads.ALLOWED)
    assert not allowed & (set(grafana_reads.ACTIONS) | set(grafana_reads.CREDENTIALS) | grafana_reads.MEDIA)
    assert grafana_reads.ADDED <= allowed and len(allowed) == 119
    assert not any("decrypt" in params for params in grafana_reads.ALLOWED.values())
    assert "grafana_get" in GuideReads.names

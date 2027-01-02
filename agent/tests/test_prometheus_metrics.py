"""Prometheus readers against a local HTTP server that answers in Prometheus's wire format."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import ValidationError

from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services.observability import PrometheusReader
from clanker_on_call.tools.observability import (PrometheusMetricsArguments, PrometheusMetricsTool,
                                                 PrometheusQueryArguments, PrometheusQueryTool, step_seconds)

T0 = 1798846800


def ok(data):
    return {"status": "success", "data": data}


class Prometheus(BaseHTTPRequestHandler):
    requests: list = []

    def log_message(self, format, *args):
        """Keep test output quiet."""

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        Prometheus.requests.append((self.command, url.path, params))
        if url.path == "/api/v1/label/__name__/values":
            return self.reply(200, ok(["node_memory_MemAvailable_bytes", "node_systemd_unit_state", "up"]))
        if url.path == "/api/v1/metadata":
            return self.reply(200, ok({"node_memory_MemAvailable_bytes": [
                {"type": "gauge", "help": "Memory information field MemAvailable_bytes."}]}))
        if url.path == "/api/v1/labels":
            return self.reply(200, ok(["__name__", "host", "state"]))
        if url.path == "/api/v1/label/host/values":
            return self.reply(200, ok(["ubuntu-vm"]))
        if url.path == "/api/v1/label/state/values":
            return self.reply(200, ok(["active", "failed"]))
        if url.path in ("/api/v1/query", "/api/v1/query_range"):
            query = params["query"]
            if "bad" in query:
                return self.reply(400, {"status": "error", "errorType": "bad_data",
                                        "error": "1:5: parse error: unexpected identifier \"bad\""})
            if url.path == "/api/v1/query":
                return self.reply(200, ok({"resultType": "vector", "result": [
                    {"metric": {"name": "nessus-exporter.service", "state": "failed"}, "value": [T0, "1"]}]}))
            return self.reply(200, ok({"resultType": "matrix", "result": [
                {"metric": {"host": "ubuntu-vm"}, "values": [[T0, "5000000000"], [T0 + 60, "4000000000"]]}]}))
        self.reply(404, {"status": "error", "error": "not found"})

    def do_POST(self):
        Prometheus.requests.append((self.command, self.path, {}))
        self.reply(405, {"status": "error"})


@pytest.fixture
def prometheus():
    Prometheus.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Prometheus)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield PrometheusReader(f"http://127.0.0.1:{server.server_port}")
    server.shutdown()


def run(tool, arguments):
    return asyncio.run(tool.execute(arguments))


def test_metrics_lists_names_help_and_labels(prometheus):
    result = run(PrometheusMetricsTool(prometheus, 30000), PrometheusMetricsArguments(search="memory"))
    assert result["metrics"] == [{"name": "node_memory_MemAvailable_bytes", "type": "gauge",
                                  "help": "Memory information field MemAvailable_bytes."}]
    assert result["matched"] == 1 and result["total_metrics"] == 3
    assert result["labels"] == {"host": {"values": ["ubuntu-vm"], "count": 1},
                                "state": {"values": ["active", "failed"], "count": 2}}
    assert all(method == "GET" for method, _, _ in Prometheus.requests)


def test_range_queries_return_chronological_series(prometheus):
    result = run(PrometheusQueryTool(prometheus, 30000),
                 PrometheusQueryArguments(query="node_memory_MemAvailable_bytes", since="6h"))
    assert result["type"] == "range" and result["step_seconds"] == 180
    assert result["series"][0]["values"][0] == ["2027-01-01T23:40:00+00:00", "5000000000"]
    method, path, params = Prometheus.requests[-1]
    assert method == "GET" and path == "/api/v1/query_range" and params["step"] == "180"


def test_instant_queries_return_current_values(prometheus):
    result = run(PrometheusQueryTool(prometheus, 30000),
                 PrometheusQueryArguments(query='node_systemd_unit_state{state="failed"} == 1'))
    assert result["type"] == "instant" and result["series"][0]["metric"]["name"] == "nessus-exporter.service"
    assert Prometheus.requests[-1][1] == "/api/v1/query"


def test_promql_errors_reach_the_model_with_prometheus_reason(prometheus):
    result = run(PrometheusQueryTool(prometheus, 30000), PrometheusQueryArguments(query="bad query", since="1h"))
    assert "parse error" in result["reason"]


def test_ranges_and_steps_are_bounded():
    assert step_seconds("", 0, 3600) == 30 and step_seconds("5m", 0, 86400) == 300
    with pytest.raises(ValueError, match="more than 1000 points"):
        step_seconds("1s", 0, 86400)
    with pytest.raises(ValueError):
        step_seconds("5 minutes", 0, 3600)
    result = asyncio.run(PrometheusQueryTool(None, 30000).execute(
        PrometheusQueryArguments(query="up", since="40d")))
    assert "at most 30 days" in result["error"]


def test_large_results_keep_the_first_series():
    class Reader:
        def query(self, *args):
            return {"type": "range", "series": [{"metric": {"n": str(i)}, "values": [["t", "1"]] * 50}
                                                for i in range(100)], "count": 100}

    result = asyncio.run(PrometheusQueryTool(Reader(), 4000).execute(PrometheusQueryArguments(query="up", since="1h")))
    assert result["series"][0]["metric"] == {"n": "0"} and result["omitted"] > 0


def test_tools_are_permitted_and_arguments_validated():
    assert {"prometheus_metrics", "prometheus_query"} <= GuideReads.names
    with pytest.raises(ValidationError):
        PrometheusMetricsArguments(search="x; drop")
    with pytest.raises(ValidationError):
        PrometheusQueryArguments(query="")

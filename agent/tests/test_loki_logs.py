"""Loki readers against a local HTTP server that answers in Loki's wire format."""

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import ValidationError

from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services.observability import LokiReader
from clanker_on_call.tools.observability import (LokiLabelsArguments, LokiLabelsTool, LokiQueryArguments,
                                                 LokiQueryTool, window)

NOW_NS = int(datetime(2026, 12, 31, 21, 40, tzinfo=UTC).timestamp() * 1e9)


class Loki(BaseHTTPRequestHandler):
    requests: list = []

    def log_message(self, format, *args):
        """Keep test output quiet."""

    def reply(self, code, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        Loki.requests.append((self.command, url.path, params))
        if url.path == "/loki/api/v1/labels":
            return self.reply(200, {"status": "success", "data": ["filename", "job"]})
        if url.path == "/loki/api/v1/label/job/values":
            return self.reply(200, {"status": "success", "data": ["nginx"]})
        if url.path == "/loki/api/v1/label/filename/values":
            return self.reply(200, {"status": "success", "data": ["/var/log/nginx/error.log"]})
        if url.path == "/loki/api/v1/query_range":
            query = params["query"]
            if query.startswith("sum"):
                return self.reply(200, {"status": "success", "data": {"resultType": "matrix", "result": [
                    {"metric": {"status": "502"}, "values": [[NOW_NS / 1e9, "14"]]}]}})
            if "bad" in query:
                return self.reply(400, b"parse error at line 1, col 8: syntax error: unexpected IDENTIFIER")
            newer, older = str(NOW_NS), str(NOW_NS - 60_000_000_000)
            return self.reply(200, {"status": "success", "data": {"resultType": "streams", "result": [
                {"stream": {"job": "nginx"}, "values": [
                    [newer, "upstream timed out, Authorization: Bearer abcdefghijklmnop"],
                    [older, "connect() failed (111: Connection refused) while connecting to upstream"]]}]}})
        self.reply(404, b"not found")

    def do_POST(self):
        Loki.requests.append((self.command, self.path, {}))
        self.reply(405, b"no")


@pytest.fixture
def loki():
    Loki.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Loki)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield LokiReader(f"http://127.0.0.1:{server.server_port}")
    server.shutdown()


def run(tool, arguments):
    return asyncio.run(tool.execute(arguments))


def test_labels_show_what_loki_holds(loki):
    result = run(LokiLabelsTool(loki, 30000), LokiLabelsArguments(since="7d"))
    assert result["labels"]["job"] == {"values": ["nginx"], "count": 1}
    assert result["labels"]["filename"]["values"] == ["/var/log/nginx/error.log"]
    assert all(method == "GET" for method, _, _ in Loki.requests)


def test_log_query_is_chronological_labelled_and_redacted(loki):
    result = run(LokiQueryTool(loki, 30000), LokiQueryArguments(query='{job="nginx"} |= "upstream"', since="6h"))
    assert result["type"] == "logs" and result["streams"] == [{"job": "nginx"}]
    assert [entry["line"][:9] for entry in result["entries"]] == ["connect()", "upstream "]
    assert result["entries"][1]["time"].startswith("2026-12-31T21:40:00")
    assert "abcdefghijklmnop" not in json.dumps(result)
    _, path, params = Loki.requests[-1]
    assert path == "/loki/api/v1/query_range" and params["direction"] == "backward" and params["limit"] == "200"


def test_metric_query_returns_series(loki):
    query = 'sum by (status) (count_over_time({job="nginx"} | json [5m]))'
    result = run(LokiQueryTool(loki, 30000), LokiQueryArguments(query=query, step="5m"))
    assert result["type"] == "metric" and result["series"][0]["metric"] == {"status": "502"}
    assert result["series"][0]["values"][0][1] == "14" and Loki.requests[-1][2]["step"] == "5m"


def test_loki_explains_rejected_logql(loki):
    result = run(LokiQueryTool(loki, 30000), LokiQueryArguments(query="{job=bad}"))
    assert "HTTP 400" in result["error"] and "syntax error" in result["reason"]


def test_large_results_keep_the_newest_lines(loki, monkeypatch):
    entries = [{"time": f"2026-12-31T00:{n // 60:02}:{n % 60:02}", "stream": 0, "line": "x" * 80}
               for n in range(1000)]
    monkeypatch.setattr(loki, "query_range", lambda *args: {"type": "logs", "streams": [{}], "entries": entries})
    result = run(LokiQueryTool(loki, 8000), LokiQueryArguments(query="{job=\"x\"}"))
    assert len(json.dumps(result)) <= 8000 and result["entries"][-1] == entries[-1] and result["omitted"]


def test_unreachable_loki_is_an_error_not_an_exception():
    result = run(LokiQueryTool(LokiReader("http://127.0.0.1:9"), 30000), LokiQueryArguments(query="{a=\"b\"}"))
    assert "error" in result


def test_time_windows():
    start, end = window("2026-12-31T20:00:00-06:00", "2026-12-31T21:00:00-06:00")
    assert (end - start) == 3600 * 10**9
    for since, until, message in (("31d", "", "30 days"), ("1h", "2h", "before"), ("yesterday", "", "Unrecognized"),
                                  ("2026-12-31T20:00:00", "", "UTC offset")):
        with pytest.raises(ValueError, match=message):
            window(since, until)
    start, end = window("15m", "")
    assert round((end - start) / 1e9) == timedelta(minutes=15).total_seconds()


@pytest.mark.parametrize("arguments", [dict(query=""), dict(query="x" * 3000), dict(query="{}", limit=5000),
                                       dict(query="{}", direction="sideways"), dict(query="{}", step="1; drop")])
def test_malformed_queries_never_leave_the_agent(arguments):
    with pytest.raises(ValidationError):
        LokiQueryArguments.model_validate(arguments)


def test_loki_readers_are_permitted():
    assert {"loki_labels", "loki_query"} <= GuideReads.names


def test_parsed_json_logs_keep_only_the_streams_their_lines_use():
    from clanker_on_call.tools.sanitize import clean, fit

    # | json makes every line its own stream, with all its fields, cookie included, as labels.
    streams = [{"job": "nginx-proxy-manager", "request_uri": f"/p{n}", "http_cookie": "cf_clearance=secret",
                "http_user_agent": "Mozilla/5.0 " * 20} for n in range(500)]
    entries = [{"time": f"2027-01-02T00:{n // 60:02d}:{n % 60:02d}", "stream": n, "line": f"line {n}"} for n in range(500)]
    result = fit(clean({"type": "logs", "streams": streams, "entries": entries, "count": 500}, ()), 8000, keep_end=True)
    assert result["entries"][-1] == {"time": "2027-01-02T00:08:19", "stream": len(result["streams"]) - 1, "line": "line 499"}
    assert len(result["streams"]) == len(result["entries"]) and result["omitted"] > 0
    assert "secret" not in json.dumps(result) and result["streams"][0]["http_cookie"] == "[redacted]"

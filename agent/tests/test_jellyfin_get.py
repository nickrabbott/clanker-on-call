"""jellyfin_get against a local HTTP server that answers like Jellyfin."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import ValidationError

from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services import jellyfin_reads
from clanker_on_call.services.jellyfin import JellyfinClient, read_template, refused_read
from clanker_on_call.tools.jellyfin import JELLYFIN_GET, JellyfinGetArguments, JellyfinGetTool

KEY = "jellyfin-key-0123456789abcdef"
LOG = "".join(f"[2027-01-01 00:00:{n:02d}] [INF] line {n}\n" for n in range(50)) + \
      f"[2027-01-01 00:01:00] [ERR] Tuner failed, api_key={KEY}\n"


class Jellyfin(BaseHTTPRequestHandler):
    requests: list = []

    def log_message(self, format, *args):
        """Keep test output quiet."""

    def reply(self, body, kind="application/json; charset=utf-8", code=200):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        Jellyfin.requests.append((self.command, url.path, params, self.headers.get("Authorization")))
        if url.path == "/System/Info":
            return self.reply({"Version": "12.4.0", "HasPendingRestart": False})
        if url.path == "/System/Logs/Log":
            return self.reply(LOG, kind="text/plain")
        if url.path == "/Items":
            return self.reply({"Items": [{"Name": f"Movie {n}", "Id": f"{n:032x}"} for n in range(30)],
                               "TotalRecordCount": 30})
        if url.path == "/Users":
            return self.reply([{"Name": "nick", "HasPassword": True, "Policy": {"IsAdministrator": True},
                                "AccessToken": "secret-token"}])
        if url.path == "/System/ActivityLog/Entries":
            return self.reply({"Items": [], "TotalRecordCount": 0})
        self.reply({"error": "not found"}, code=404)

    def do_POST(self):
        Jellyfin.requests.append((self.command, self.path, {}, None))
        self.reply({}, code=405)


@pytest.fixture
def jellyfin():
    Jellyfin.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Jellyfin)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield JellyfinClient("127.0.0.1", server.server_port, KEY)
    server.shutdown()


def get(client, budget=30000, **arguments):
    tool = JellyfinGetTool(client.read, budget, (KEY,))
    return asyncio.run(tool.execute(JellyfinGetArguments(**arguments)))


def test_reads_json_with_get_and_the_api_key(jellyfin):
    assert get(jellyfin, path="/System/Info") == {"path": "/System/Info",
                                                  "result": {"Version": "12.4.0", "HasPendingRestart": False}}
    method, path, _, auth = Jellyfin.requests[-1]
    assert method == "GET" and path == "/System/Info" and KEY in auth


def test_logs_return_the_last_matching_lines_redacted(jellyfin):
    result = get(jellyfin, path="/System/Logs/Log", params={"name": "log_20270101.log"}, limit=5)
    assert result["total_lines"] == 51 and len(result["lines"]) == 5
    assert "Tuner failed" in result["lines"][-1] and KEY not in json.dumps(result)
    assert Jellyfin.requests[-1][2] == {"name": "log_20270101.log"}
    errors = get(jellyfin, path="/System/Logs/Log", params={"name": "x.log"}, grep=r"\[ERR\]")
    assert errors["matched_lines"] == 1 and len(errors["lines"]) == 1


def test_query_results_are_paged_and_projected(jellyfin):
    result = get(jellyfin, path="/Items", params={"searchTerm": "Movie", "recursive": True}, limit=10, offset=20,
                 fields=["Name"])
    assert result["total"] == 30 and result["items"][0] == {"Name": "Movie 20"} and result["more"] is False
    assert Jellyfin.requests[-1][2] == {"searchTerm": "Movie", "recursive": "true"}


def test_secret_fields_are_hidden(jellyfin):
    user = get(jellyfin, path="/Users")["items"][0]
    assert user["AccessToken"] == "[redacted]" and user["HasPassword"] is True


@pytest.mark.parametrize("path, params, reason", [
    ("/Auth/Keys", {}, "API keys"),
    ("/QuickConnect/Connect", {}, "authentication"),
    ("/LiveTv/Tuners/Discover", {}, "broadcasts"),
    ("/Playback/BitrateTest", {}, "bandwidth"),
    ("/Items/0123/RemoteSearch/Subtitles/eng", {}, "third-party"),
    ("/Videos/0123/stream", {}, "media"),
    ("/Items/0123/Download", {}, "media"),
    ("/Library/Refresh", {}, "Not a reviewed read"),
    ("/System/Restart", {}, "Reads under /System"),
    ("/System/Logs/Log", {"path": "/etc/passwd"}, "does not take path. It accepts: name"),
    ("/System/../Auth/Keys", {}, "API path"),
])
def test_refused_reads_never_reach_jellyfin(jellyfin, path, params, reason):
    assert reason in (refused_read(path, params) or "")
    assert "error" in jellyfin.read(path, params)
    assert Jellyfin.requests == []


def test_templates_prefer_literal_paths():
    assert read_template("/Artists/AlbumArtists") == "/Artists/AlbumArtists"
    assert read_template("/Artists/Some Band") == "/Artists/{name}"
    assert read_template("/Items/0123/Ancestors") == "/Items/{itemId}/Ancestors"


def test_lists_are_disjoint_and_registered():
    allowed = set(jellyfin_reads.ALLOWED)
    assert not allowed & (set(jellyfin_reads.ACTIONS) | set(jellyfin_reads.CREDENTIALS) | jellyfin_reads.MEDIA)
    assert len(allowed) == 131 and JELLYFIN_GET.name in GuideReads.names


def test_arguments_are_validated():
    for bad in ({"path": "System/Info"}, {"path": "/x", "params": {"bad key": 1}},
                {"path": "/x", "grep": "("}, {"path": "/x", "limit": 5000}):
        with pytest.raises(ValidationError):
            JellyfinGetArguments(**bad)

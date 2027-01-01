import asyncio
import json

import pytest
from mcp import types
from pydantic import ValidationError

from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services.vm import McpReadError, McpToolError, UbuntuMcpClient, reader_payload
from clanker_on_call.tools.sanitize import fit
from clanker_on_call.tools.ubuntu import READERS, JournalArguments, ReadFileArguments, UbuntuReader

TOKEN = "t" * 40


def reader(name, answer, budget=30000):
    client = UbuntuMcpClient("http://vm.invalid/mcp", TOKEN)
    calls = []

    async def call(self, tool, arguments, timeout):
        calls.append((tool, arguments))
        if isinstance(answer, Exception):
            raise answer
        return answer

    client._call = call.__get__(client)
    return UbuntuReader(client, name, budget), calls


def test_every_reader_is_permitted_and_named_for_the_vm():
    assert {spec.name for spec in READERS.values()} <= GuideReads.names
    assert all(spec.name.startswith("ubuntu_") for spec in READERS.values())


def test_client_refuses_anything_but_readers():
    client = UbuntuMcpClient("http://vm.invalid/mcp", TOKEN)
    with pytest.raises(PermissionError):
        asyncio.run(client.investigate("tvguide_rerun_export", {}))


def test_reader_sends_validated_arguments():
    tool, calls = reader("journal", {"entries": ["2021-03-01 nessus-exporter failed"], "count": 1})
    result = asyncio.run(tool.execute(JournalArguments(unit="nessus-exporter.service", since="-3y")))
    assert calls[0][0] == "journal" and calls[0][1]["unit"] == "nessus-exporter.service"
    assert result["entries"] == ["2021-03-01 nessus-exporter failed"]


def test_server_refusals_reach_the_model_without_the_token():
    tool, _ = reader("read_file", McpToolError(f"/home/nick: home directories are not readable {TOKEN}"))
    result = asyncio.run(tool.execute(ReadFileArguments(path="/home/nick")))
    assert "home directories" in result["error"] and TOKEN not in result["error"]


def test_transport_failures_are_reported_as_errors():
    tool, _ = reader("list_units", McpReadError("MCP connection failed"))
    assert asyncio.run(tool.execute(READERS["list_units"].input_model()))["code"] == "mcp_read"


def test_results_are_redacted_per_value():
    tool, _ = reader("read_file", {"path": "/etc/app.conf", "lines": ["password = hunter2", f"key {TOKEN}"]})
    result = asyncio.run(tool.execute(ReadFileArguments(path="/etc/app.conf")))
    assert "hunter2" not in json.dumps(result) and TOKEN not in json.dumps(result)
    assert result["path"] == "/etc/app.conf"


@pytest.mark.parametrize("arguments", [
    dict(lines=5000), dict(unit="x" * 300), dict(extra="nope"), dict(lines="10"),
])
def test_malformed_journal_requests_never_leave_the_agent(arguments):
    with pytest.raises(ValidationError):
        JournalArguments.model_validate(arguments)


def test_paths_must_be_absolute():
    with pytest.raises(ValidationError):
        ReadFileArguments.model_validate({"path": "etc/passwd"})


def test_fit_keeps_the_newest_log_lines():
    result = {"entries": [f"line {n:04}" for n in range(2000)], "count": 2000}
    fitted = fit(result, 4000, keep_end=True)
    assert len(json.dumps(fitted)) <= 4000
    assert fitted["entries"][-1] == "line 1999" and fitted["omitted"] > 0 and "hint" in fitted


def test_fit_keeps_the_first_lines_of_a_file_page():
    result = {"lines": [f"line {n:04}" for n in range(2000)], "count": 2000}
    fitted = fit(result, 4000, keep_end=False)
    assert fitted["lines"][0] == "line 0000"


def test_fit_leaves_small_results_alone():
    assert fit({"entries": ["a"]}, 4000, keep_end=True) == {"entries": ["a"]}


def test_readers_fit_the_observation_limit():
    tool, _ = reader("journal", {"entries": ["x" * 100] * 1000, "count": 1000}, budget=8000)
    result = asyncio.run(tool.execute(JournalArguments()))
    assert len(json.dumps(result).encode()) <= 8000 and result["omitted"] > 900


def text_result(text, error=False):
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=error)


def test_reader_payload_accepts_json_text_and_structured_content():
    assert reader_payload(text_result('{"exists": true}')) == {"exists": True}
    structured = types.CallToolResult(content=[], structuredContent={"exists": False})
    assert reader_payload(structured) == {"exists": False}


def test_reader_payload_reports_refusals_and_rejects_other_shapes():
    with pytest.raises(McpToolError, match="outside readable roots"):
        reader_payload(text_result("/x: outside readable roots", error=True))
    for text in ("not json", "[1, 2]"):
        with pytest.raises(RuntimeError):
            reader_payload(text_result(text))


def test_ranked_lists_keep_their_top_when_trimmed():
    rows = [{"pid": n, "command": "x" * 200} for n in range(200)]
    tool, _ = reader("processes", {"processes": rows, "total_processes": 200}, budget=4000)
    result = asyncio.run(tool.execute(READERS["processes"].input_model()))
    assert result["processes"][0]["pid"] == 0 and result["omitted"] > 0
    tool, _ = reader("disk_usage", {"largest": [{"path": f"/d{n}", "gb": 200 - n} for n in range(500)]}, budget=2000)
    assert asyncio.run(tool.execute(READERS["disk_usage"].input_model()))["largest"][0]["gb"] == 200


def test_processes_arguments_are_bounded():
    model = READERS["processes"].input_model
    assert model(sort="memory", match="python3 worker").limit == 25
    for bad in ({"sort": "age"}, {"match": "$(reboot)"}, {"limit": 500}):
        with pytest.raises(ValidationError):
            model(**bad)


def test_resolve_accepts_host_names_only():
    model = READERS["resolve"].input_model
    assert model(name="nas.home.arpa").name == "nas.home.arpa"
    for bad in ("-x", "a b", "$(reboot)", ""):
        with pytest.raises(ValidationError):
            model(name=bad)

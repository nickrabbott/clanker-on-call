import asyncio

import pytest
from pydantic import ValidationError

from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.services.pihole import V5_READS, v5_query
from clanker_on_call.tools.pihole import PiholeReadArguments, PiholeReadTool, query_entry


class FakeApi:
    _password = None

    def __init__(self, answer):
        self.answer, self.queries = answer, []

    def read_v5(self, query):
        self.queries.append(query)
        return self.answer


def run(api, **arguments):
    return asyncio.run(PiholeReadTool(api, 30000).execute(PiholeReadArguments(**arguments)))


def test_query_strings_are_built_in_code():
    assert v5_query("summary") == "summary"
    assert v5_query("topItems", 5) == "topItems=5"
    assert v5_query("getAllQueries", 50, 100, 200, client="192.0.2.5", domain="example.com") == \
        "getAllQueries=50&from=100&until=200&client=192.0.2.5&domain=example.com"
    assert v5_query("list", domain_list="regex_black") == "list=regex_black"


@pytest.mark.parametrize("command", ["disable", "enable", "setTempUnit", "add"])
def test_actions_are_not_commands(command):
    with pytest.raises(ValueError, match="Not a reviewed read"):
        v5_query(command)
    with pytest.raises(ValidationError):
        PiholeReadArguments(command=command)


def test_no_read_can_carry_an_action_parameter():
    # Pi-hole v5 acts on ?disable, ?enable, add and sub anywhere in the query string.
    with pytest.raises(ValidationError):
        PiholeReadArguments(command="getAllQueries", client="x&disable=300")
    with pytest.raises(ValidationError):
        PiholeReadArguments(command="getAllQueries", domain="a.com&list=black&add=b.com")
    for command in V5_READS:
        query = v5_query(command, 10, 1, 2, "192.0.2.5", "example.com", "black")
        keys = {part.split("=")[0] for part in query.split("&")}
        assert not keys & {"disable", "enable", "add", "sub", "auth", "setTempUnit"}


def test_query_log_rows_are_decoded_newest_kept():
    rows = [[str(1798846800 + n), "A", f"d{n}.example", "192.0.2.5", "2" if n % 2 else "1", "0", "4", "212", "",
             "-1", "1.1.1.1#53", ""] for n in range(300)]
    api = FakeApi({"data": rows})
    result = asyncio.run(PiholeReadTool(api, 4000).execute(PiholeReadArguments(command="getAllQueries", count=300)))
    assert result["entries"][-1]["domain"] == "d299.example" and result["omitted"] > 0
    assert query_entry(rows[1]) == {"time": "2027-01-01T23:40:01+00:00", "type": "A", "domain": "d1.example",
                                    "client": "192.0.2.5", "status": "forwarded", "reply": "IP",
                                    "reply_ms": 21.2, "upstream": "1.1.1.1#53"}
    assert query_entry(rows[0])["status"] == "blocked (gravity)"


def test_time_range_becomes_epoch_seconds():
    api = FakeApi({"data": []})
    run(api, command="getAllQueries", since="1h", count=10)
    assert api.queries[0].startswith("getAllQueries=10&from=") and "&until=" in api.queries[0]
    assert "pihole_get" in GuideReads.names

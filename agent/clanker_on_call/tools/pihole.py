"""Read-only Pi-hole tools. No query logs, clients or top domains."""

import asyncio
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, JsonValue

from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.pihole import V5_READS, PiholeApi, PiholeDns, v5_query
from clanker_on_call.tools.observability import seconds_window
from clanker_on_call.tools.registry import Arguments, ToolSpec
from clanker_on_call.tools.sanitize import clean, fit, hide_secrets, shape


class PiholeDnsTool:
    spec = ToolSpec(
        name="get_pihole_dns",
        description=(
            "Query Pi-hole over DNS: pi.hole (answered locally by FTL), a test domain (upstream forwarding) "
            "and optionally a known-blocked domain (blocking effective). Null means unknown. "
            "If Pi-hole answers locally but not upstream, suspect upstream DNS or internet access."
        ),
    )

    def __init__(self, client: PiholeDns):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_dns)


class PiholeStatsTool:
    spec = ToolSpec(
        name="get_pihole_stats",
        description=(
            "Read Pi-hole blocking state, query and blocked counts (window is 'today' on v5, '24 h' on v6), "
            "blocklist domain count and blocklist age. Null means unknown. No query logs, clients or domains."
        ),
    )

    def __init__(self, client: PiholeApi):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.stats)


# Pi-hole v5 query log codes, so the model reads words instead of numbers.
STATUS = {"0": "unknown", "1": "blocked (gravity)", "2": "forwarded", "3": "cached", "4": "blocked (regex)",
          "5": "blocked (blacklist)", "6": "blocked (upstream, IP)", "7": "blocked (upstream, NULL)",
          "8": "blocked (upstream, NXDOMAIN)", "9": "blocked (gravity, CNAME)", "10": "blocked (regex, CNAME)",
          "11": "blocked (blacklist, CNAME)", "12": "retried", "13": "retried (ignored)",
          "14": "already forwarded", "15": "database busy", "16": "special domain", "17": "stale cache"}
REPLY = {"0": "unknown", "1": "NODATA", "2": "NXDOMAIN", "3": "CNAME", "4": "IP", "5": "DOMAIN", "6": "RRNAME",
         "7": "SERVFAIL", "8": "REFUSED", "9": "NOTIMP", "10": "OTHER", "11": "DNSSEC", "12": "NONE", "13": "BLOB"}


def query_entry(row: list) -> dict:
    """[time, type, domain, client, status, dnssec, reply, reply time in 0.1 ms, CNAME, regex, upstream, ...]."""
    stamp = str(row[0])
    reply_ms = str(row[7])
    return {
        "time": datetime.fromtimestamp(int(stamp), UTC).isoformat(timespec="seconds") if stamp.isdigit() else stamp,
        "type": row[1], "domain": row[2], "client": row[3],
        "status": STATUS.get(str(row[4]), str(row[4])), "reply": REPLY.get(str(row[6]), str(row[6])),
        "reply_ms": round(int(reply_ms) / 10, 1) if reply_ms.lstrip("-").isdigit() else None,
        "upstream": row[10] or None,
    }


class PiholeReadArguments(Arguments):
    command: Literal[tuple(V5_READS)] = Field(description="; ".join(f"{k}: {v}" for k, v in V5_READS.items()))
    count: int = Field(100, ge=1, le=1000, description="How many items for topItems, topClients or getAllQueries.")
    since: str = Field("", max_length=40, description="getAllQueries only: start, such as 2h or an ISO 8601 time.")
    until: str = Field("", max_length=40, description="getAllQueries only: end, in the same forms. Empty means now.")
    client: str = Field("", max_length=253, pattern=r"^[A-Za-z0-9_.:-]*$",
                        description="getAllQueries only: one client's IP address or name.")
    domain: str = Field("", max_length=253, pattern=r"^[A-Za-z0-9_.-]*$",
                        description="getAllQueries only: one queried domain.")
    domain_list: Literal["", "black", "white", "regex_black", "regex_white"] = Field(
        "", description="list only: which domain list to read.")


class PiholeReadTool:
    spec = ToolSpec(
        name="pihole_get",
        description=(
            "Read Pi-hole's DNS statistics and query log: totals, queries over time, top domains and clients, "
            "upstream servers, cache, individual queries with client, status and reply, and domain lists. "
            "Fixed read commands only; Pi-hole's enable, disable and list edits cannot be reached."
        ),
        input_model=PiholeReadArguments,
    )

    def __init__(self, api: PiholeApi, budget: int):
        self.api = api
        self.budget = budget

    async def execute(self, arguments: PiholeReadArguments) -> JsonValue:
        since = until = None
        try:
            if arguments.since:
                since, until = seconds_window(arguments.since, arguments.until)
            query = v5_query(arguments.command, arguments.count, since, until, arguments.client, arguments.domain,
                             arguments.domain_list)
            data = await asyncio.to_thread(self.api.read_v5, query)
        except ValueError as error:
            return {"error": str(error)}
        except ServiceError as error:
            return {"error": str(error), **error.details}
        data = clean(hide_secrets(data), (self.api._password or "",))
        if arguments.command == "getAllQueries" and isinstance(data, dict) and isinstance(data.get("data"), list):
            # Oldest first, so shortening keeps the newest queries.
            entries = [query_entry(row) for row in data["data"] if isinstance(row, list) and len(row) >= 11]
            return fit({"command": "getAllQueries", "entries": entries, "count": len(entries)}, self.budget,
                       keep_end=True)
        return shape(arguments.command, data, 1000, 0, [], self.budget)

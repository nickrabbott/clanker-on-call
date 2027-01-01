"""Read-only Grafana and Loki tools."""

import asyncio
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import Field, JsonValue

from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.observability import GrafanaClient, LokiClient, LokiReader
from clanker_on_call.tools.registry import Arguments, ToolSpec
from clanker_on_call.tools.sanitize import clean, fit

# Loki's default max_query_length is 721h. Stay inside it.
MAX_RANGE = timedelta(days=30)
AGO = re.compile(r"^(\d{1,5})(m|h|d)$")
TIME_HELP = "How long ago, such as 15m, 6h or 7d, or an ISO 8601 time such as 2026-12-31T21:40:00-06:00."


def instant(value: str, now: datetime) -> datetime:
    if match := AGO.fullmatch(value):
        amount, unit = int(match[1]), match[2]
        name = {"m": "minutes", "h": "hours", "d": "days"}[unit]
        return now - timedelta(**{name: amount})
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"Unrecognized time {value!r}. {TIME_HELP}") from None
    if moment.tzinfo is None:
        raise ValueError(f"Time {value!r} needs a UTC offset")
    return moment


def window(since: str, until: str) -> tuple[int, int]:
    now = datetime.now(UTC)
    start, end = instant(since, now), instant(until, now) if until else now
    if start >= end:
        raise ValueError("since must be before until")
    if end - start > MAX_RANGE:
        raise ValueError("The time range can be at most 30 days")
    return int(start.timestamp() * 1e9), int(end.timestamp() * 1e9)


class LokiLabelsArguments(Arguments):
    since: str = Field("24h", max_length=40, description=TIME_HELP)


class LokiQueryArguments(Arguments):
    query: str = Field(min_length=1, max_length=2000, description=(
        'LogQL, such as {job="nginx"} |= "error" for log lines, or '
        'sum by (status) (count_over_time({job="nginx"} | json [5m])) for a metric.'))
    since: str = Field("1h", max_length=40, description=TIME_HELP)
    until: str = Field("", max_length=40, description="End of the range, in the same forms. Empty means now.")
    limit: int = Field(200, ge=1, le=1000, description="Most log lines to return.")
    direction: Literal["backward", "forward"] = Field(
        "backward", description="backward returns the newest lines in the range, forward the oldest. "
                                "Results are always in chronological order.")
    step: str = Field("", max_length=10, pattern=r"^(\d{1,5}(s|m|h))?$",
                      description="Resolution for metric queries, such as 5m.")


class GrafanaHealthTool:
    spec = ToolSpec(
        name="get_grafana_health",
        description=(
            "Check Grafana's health endpoint, including whether its database is reachable. "
            "Null means unknown. This does not test dashboards, data sources or alerting."
        ),
    )

    def __init__(self, client: GrafanaClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_health)


class LokiReadyTool:
    spec = ToolSpec(
        name="get_loki_health",
        description=(
            "Check whether Loki reports itself ready to ingest and query logs. Null means unknown. "
            "This does not show whether log shippers are sending data."
        ),
    )

    def __init__(self, client: LokiClient):
        self.client = client

    async def execute(self, arguments: Arguments) -> JsonValue:
        return await asyncio.to_thread(self.client.probe_ready)


class LokiLabelsTool:
    spec = ToolSpec(
        name="loki_labels",
        description=(
            "List the labels and label values of log streams Loki received in a time range. Use it first to learn "
            "which hosts, jobs and files ship logs to Loki, then build loki_query selectors from them."
        ),
        input_model=LokiLabelsArguments,
    )

    def __init__(self, reader: LokiReader, budget: int):
        self.reader = reader
        self.budget = budget

    async def execute(self, arguments: LokiLabelsArguments) -> JsonValue:
        try:
            start, end = window(arguments.since, "")
            result = await asyncio.to_thread(self.reader.labels, start, end)
        except ValueError as error:
            return {"error": str(error)}
        except ServiceError as error:
            return {"error": str(error), **error.details}
        return fit(clean(result, ()), self.budget, keep_end=False)


class LokiQueryTool:
    spec = ToolSpec(
        name="loki_query",
        description=(
            "Run a read-only LogQL query over Loki for a time range of up to 30 days. Log queries return matching "
            "lines with their stream labels in chronological order. Metric queries return time series, for "
            "counting errors or requests over time. Secret-looking values are redacted."
        ),
        input_model=LokiQueryArguments,
    )

    def __init__(self, reader: LokiReader, budget: int):
        self.reader = reader
        self.budget = budget

    async def execute(self, arguments: LokiQueryArguments) -> JsonValue:
        began = time.monotonic()
        try:
            start, end = window(arguments.since, arguments.until)
            result = await asyncio.to_thread(self.reader.query_range, arguments.query, start, end,
                                             arguments.limit, arguments.direction, arguments.step)
        except ValueError as error:
            return {"error": str(error)}
        except ServiceError as error:
            return {"error": str(error), **error.details}
        result["duration_ms"] = round((time.monotonic() - began) * 1000)
        # Keep the newest lines when shortening: they are closest to the incident.
        return fit(clean(result, ()), self.budget, keep_end=True)

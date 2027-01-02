"""Read-only Grafana, Loki and Prometheus tools."""

import asyncio
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import Field, JsonValue

from clanker_on_call.services.errors import ServiceError
from clanker_on_call.services.observability import GrafanaClient, GrafanaReader, LokiClient, LokiReader, PrometheusReader
from clanker_on_call.tools.registry import Arguments, ToolSpec
from clanker_on_call.tools.sanitize import clean, fit, shape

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


STEP = re.compile(r"^(\d{1,5})(s|m|h)$")
MAX_POINTS = 1000


def seconds_window(since: str, until: str) -> tuple[int, int]:
    start, end = window(since, until)
    return start // 10**9, end // 10**9


def step_seconds(step: str, start: int, end: int) -> int:
    if step:
        match = STEP.fullmatch(step)
        if not match:
            raise ValueError("step must look like 30s, 5m or 1h")
        seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2]]
        if seconds < 1:
            raise ValueError("step must be at least 1s")
    else:
        # About 120 points per series: enough to see a trend, small enough to read.
        seconds = max(30, -(-(end - start) // 120))
    if (end - start) // seconds > MAX_POINTS:
        raise ValueError(f"That step gives more than {MAX_POINTS} points per series; use a larger step")
    return seconds


class PrometheusMetricsArguments(Arguments):
    search: str = Field("", max_length=100, pattern=r"^[A-Za-z0-9_:]*$",
                        description="Text the metric name must contain, such as memory, systemd or filesystem. "
                                    "Empty lists the first 200.")
    since: str = Field("24h", max_length=40, description=TIME_HELP)


class PrometheusQueryArguments(Arguments):
    query: str = Field(min_length=1, max_length=2000, description=(
        'PromQL, such as node_memory_MemAvailable_bytes{host="ubuntu-vm"}, '
        'rate(node_cpu_seconds_total{mode="iowait"}[5m]) or node_systemd_unit_state{state="failed"} == 1.'))
    since: str = Field("", max_length=40, description=(
        "Start of a range query: " + TIME_HELP + " Empty runs an instant query at until, or now."))
    until: str = Field("", max_length=40, description="End of the range, or the instant, in the same forms. "
                                                       "Empty means now.")
    step: str = Field("", max_length=10, description="Resolution of a range query, such as 1m or 1h. "
                                                     "Empty picks about 120 points.")


class PrometheusMetricsTool:
    spec = ToolSpec(
        name="prometheus_metrics",
        description=(
            "List metric names in Prometheus containing a search text, with type and help, and the labels that "
            "tell series apart, such as host, job and groupname. Use it first to learn what is measured, then "
            "write prometheus_query expressions from it."
        ),
        input_model=PrometheusMetricsArguments,
    )

    def __init__(self, reader: PrometheusReader, budget: int):
        self.reader = reader
        self.budget = budget

    async def execute(self, arguments: PrometheusMetricsArguments) -> JsonValue:
        try:
            start, end = seconds_window(arguments.since, "")
            result = await asyncio.to_thread(self.reader.metrics, arguments.search, start, end)
        except ValueError as error:
            return {"error": str(error)}
        except ServiceError as error:
            return {"error": str(error), **error.details}
        return fit(clean(result, ()), self.budget, keep_end=False)


class PrometheusQueryTool:
    spec = ToolSpec(
        name="prometheus_query",
        description=(
            "Run a read-only PromQL query over Prometheus metric history, up to 30 days. With since, returns time "
            "series in chronological order, for seeing when memory, CPU, disk, pressure or unit state changed. "
            "Without since, returns current values."
        ),
        input_model=PrometheusQueryArguments,
    )

    def __init__(self, reader: PrometheusReader, budget: int):
        self.reader = reader
        self.budget = budget

    async def execute(self, arguments: PrometheusQueryArguments) -> JsonValue:
        began = time.monotonic()
        try:
            if arguments.since:
                start, end = seconds_window(arguments.since, arguments.until)
                step = step_seconds(arguments.step, start, end)
            else:
                start, step = None, 0
                end = int(instant(arguments.until, datetime.now(UTC)).timestamp()) if arguments.until \
                    else int(time.time())
            result = await asyncio.to_thread(self.reader.query, arguments.query, start, end, step)
        except ValueError as error:
            return {"error": str(error)}
        except ServiceError as error:
            return {"error": str(error), **error.details}
        result["duration_ms"] = round((time.monotonic() - began) * 1000)
        return fit(clean(result, ()), self.budget, keep_end=False)


class GrafanaGetArguments(Arguments):
    path: str = Field(min_length=2, max_length=400, pattern=r"^(?:/[A-Za-z0-9 _.,:@'()&!+-]{1,200}){1,12}$",
                      description="Path under /api, such as /prometheus/grafana/api/v1/rules (alert rules and "
                                  "their state), /alertmanager/grafana/api/v2/alerts (firing alerts), /datasources, "
                                  "/datasources/uid/{uid}/health, /search, /dashboards/uid/{uid} or /annotations.")
    params: dict[Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")], str | int | bool] = Field(
        default_factory=dict, max_length=12,
        description="Query parameters the endpoint declares, such as {\"state\": \"firing\"}. "
                    "A refused parameter lists the accepted ones.")
    limit: int = Field(200, ge=1, le=1000, description="Items of a list to return.")
    offset: int = Field(0, ge=0, description="Items of a list to skip, for paging.")
    fields: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,64}$")]] = Field(
        default_factory=list, max_length=30, description="Top-level fields to keep in each item.")


class GrafanaGetTool:
    spec = ToolSpec(
        name="grafana_get",
        description=(
            "Read Grafana's HTTP API with GET and a Viewer token: alert rules and their state, firing alerts and "
            "silences, contact points and notification policies, data sources and their health, dashboards, "
            "folders and annotations. Shows what is monitored and alerting, not the metrics or logs themselves: "
            "read those with prometheus_query and loki_query. Only reviewed reads are allowed; secrets are redacted."
        ),
        input_model=GrafanaGetArguments,
    )

    def __init__(self, reader: GrafanaReader, budget: int):
        self.reader = reader
        self.budget = budget

    async def execute(self, arguments: GrafanaGetArguments) -> JsonValue:
        try:
            result = await asyncio.to_thread(self.reader.read, arguments.path, arguments.params)
        except ServiceError as error:
            return clean({"error": str(error), **error.details}, (self.reader.token,))
        if "error" in result:
            return result
        data = clean(result["data"], (self.reader.token,))
        return shape(arguments.path, data, arguments.limit, arguments.offset, arguments.fields, self.budget)

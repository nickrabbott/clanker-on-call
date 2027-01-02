from clanker_on_call.monitoring.checks.health import LogsFreshProbe, MetricsFreshProbe, PrometheusProbe
from clanker_on_call.monitoring.checks.runner import Status, run_check
from clanker_on_call.services.errors import ServiceError


class Metrics:
    def __init__(self, ages=None, error=None, ready=True):
        self.ages, self.error, self.ready = ages or {}, error, ready

    def query(self, promql, start, end, step):
        if self.error:
            raise ServiceError(self.error)
        return {"type": "instant", "series": [{"metric": {"host": h}, "time": "t", "value": str(a)}
                                              for h, a in self.ages.items()]}

    def probe_ready(self):
        return {"healthy": self.ready, "duration_ms": 5.0}


class Logs:
    def __init__(self, jobs, active):
        self.jobs, self.active = jobs, active

    def labels(self, start, end):
        return {"labels": {"job": {"values": self.jobs, "count": len(self.jobs)}}}

    def query_range(self, query, start, end, limit, direction, step):
        return {"type": "metric", "series": [{"metric": {"job": j}, "values": [["t", "12"]]} for j in self.active]}


def test_fresh_metrics_pass_and_a_stale_host_fails():
    assert run_check(MetricsFreshProbe(Metrics({"ubuntu-vm": 35}))).status is Status.OK
    result = run_check(MetricsFreshProbe(Metrics({"ubuntu-vm": 35, "truenas": 1200})))
    assert result.status is Status.FAILING and "Stale: truenas" in result.summary


def test_no_metrics_at_all_fails_and_query_errors_are_unknown():
    assert run_check(MetricsFreshProbe(Metrics({}))).status is Status.FAILING
    assert run_check(MetricsFreshProbe(Metrics(error="Prometheus HTTP 503"))).status is Status.UNKNOWN


def test_a_job_quiet_for_an_hour_fails():
    assert run_check(LogsFreshProbe(Logs(["containers", "nginx-proxy-manager"],
                                         ["containers", "nginx-proxy-manager"]))).status is Status.OK
    result = run_check(LogsFreshProbe(Logs(["containers", "nginx-proxy-manager"], ["nginx-proxy-manager"])))
    assert result.status is Status.FAILING and "Quiet for an hour: containers" in result.summary
    assert run_check(LogsFreshProbe(Logs([], []))).status is Status.FAILING


def test_prometheus_readiness():
    assert run_check(PrometheusProbe(Metrics(ready=True))).status is Status.OK
    assert run_check(PrometheusProbe(Metrics(ready=False))).status is Status.FAILING

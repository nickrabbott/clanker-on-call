"""Private manual investigations and the optional monitor-driven workflow."""

import asyncio
import logging
import time
from dataclasses import replace
from functools import partial

import httpx2 as httpx

from anthropic import AsyncAnthropic
from pydantic import PositiveInt, TypeAdapter

from clanker_on_call.agent.loop import investigate
from clanker_on_call.agent.models import StopReason
from clanker_on_call.config import Limits, SettingError, get_setting, investigation_tools, load_checks, model_provider
from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.notifications.incidents import deliver_pending
from clanker_on_call.notifications.slack import SlackWebhook
from clanker_on_call.monitoring.checks.runner import Status, run_check
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.providers.anthropic import AnthropicModel
from clanker_on_call.tools.sanitize import redact


def positive(key, default):
    return TypeAdapter(PositiveInt).validate_python(get_setting(key, default))


class Runtime:
    def __init__(self):
        self.history = History(get_setting("CLANKER_DATA", "./data"), positive("CLANKER_HISTORY_DAYS", "30"))
        self.interval = positive("CHECK_INTERVAL", "3600")
        self.auto = get_setting("CLANKER_AUTO", "false").lower() == "true"
        self.limits = Limits.from_env()
        self.daily = positive("CLANKER_DAILY_RUNS", "3")
        self.checks = load_checks()
        self.service_secrets = (get_setting("JELLYFIN_API_KEY"), get_setting("VM_MCP_TOKEN"))
        self.tools = investigation_tools()
        self.provider = model_provider()
        if self.auto:
            self.credentials()

    def credentials(self):
        return get_setting("ANTHROPIC_MODEL"), get_setting("ANTHROPIC_API_KEY")

    async def run(self, incident, fingerprint="", *, guidance: str = ""):
        if self.provider == "openai":
            from clanker_on_call.providers.chatgpt import access_token, USAGE
            from clanker_on_call.providers.openai import OpenAIModel

            model = get_setting("OPENAI_MODEL")
            key = await asyncio.to_thread(access_token)
            logging.info(USAGE)
            adapter = OpenAIModel
            connect = partial(httpx.AsyncClient, headers={"Authorization": "Bearer " + key}, timeout=60)
        else:
            model, key = self.credentials()
            adapter = AnthropicModel
            connect = partial(AsyncAnthropic, api_key=key, max_retries=0, timeout=60)
        secrets = (key, *self.service_secrets)
        incident = replace(incident, summary=redact(incident.summary[:2048], secrets))
        blocked = self.history.reserve(incident, fingerprint, self.daily, self.limits.deadline_seconds)
        if blocked:
            logging.info("Skipped investigation (%s)", blocked)
            return {"reason": blocked}
        events = []

        def trace(event):
            if event.get("turn") == 1:
                event["model"] = redact(model, secrets)[:80]
            events.append({"at": time.time(), **event})
            self.history.update(incident, events)

        try:
            async with connect() as client:
                outcome = await investigate(
                    incident, model=adapter(client, model, secrets), registry=self.tools,
                    policy=GuideReads(), limits=self.limits, trace=trace, secrets=secrets,
                    guidance=redact(guidance[:1024], secrets) if incident.source == "manual" else "",
                )
            report = outcome.report.model_dump() if outcome.report else None
            if report:
                for field in ("summary", "hypothesis", "recommendation"):
                    if report[field]:
                        report[field] = redact(report[field], secrets)
            state = outcome.reason.value
        except Exception as error:
            logging.error("Run failed (%s)", type(error).__name__)
            state, report = StopReason.ERROR.value, None
        self.history.update(incident, events, state, report)
        logging.info("Investigation %s %s", incident.id, state)
        return {"reason": state, "report": report, "events": events}

    async def poll(self):
        policies = {}
        for check in self.checks:
            key = "CLANKER_PRIORITY_" + check.name.upper().replace("-", "_")
            try:
                policies[check.name] = resolve_policy(get_setting(key, "medium").lower())
            except ValueError:
                raise SettingError(f"{key} must be low, medium or high") from None
        enabled = get_setting("CLANKER_SLACK_ALERTS", "false").lower()
        if enabled not in ("true", "false"):
            raise SettingError("CLANKER_SLACK_ALERTS must be true or false")
        provider = SlackWebhook(get_setting("SLACK_WEBHOOK_URL")) if enabled == "true" else None
        delivery = None
        # Keep sampling while one model investigation is waiting for I/O.
        active = None
        async with asyncio.TaskGroup() as tasks:
            while True:
                results = []
                for check in self.checks:
                    result = await asyncio.to_thread(run_check, check)
                    logging.info("%s %s", result.check, result.status.value)
                    results.append(result)
                checks = [{"name": r.check, "status": r.status.value,
                           "detail": "Check unavailable" if r.status == Status.UNKNOWN else redact(r.summary, self.service_secrets)[:512]}
                          for r in results]
                failures = [f"{r.check} {r.status.value}" for r in results if r.status != Status.OK]
                fingerprint = ", ".join(failures)
                self.history.record(checks, fingerprint, policies=policies, notify=provider is not None)
                if provider and (delivery is None or delivery.done()):
                    delivery = tasks.create_task(deliver_pending(self.history, provider, set(policies)))
                if self.auto and failures and (active is None or active.done()):
                    incident = Incident("monitor", "tv-guide", fingerprint, tuple(results))
                    active = tasks.create_task(self.run(incident, fingerprint))
                await asyncio.sleep(self.interval)

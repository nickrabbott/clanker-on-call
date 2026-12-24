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
from clanker_on_call.config import (
    DEFAULT_DAILY_RUNS, Limits, SettingError, dashboard_url, get_setting,
    investigation_tools, load_checks, load_schedule, model_provider,
)
from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident, IncidentState
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.notifications import NotificationProvider
from clanker_on_call.notifications.messages import investigation_notice
from clanker_on_call.notifications.incidents import deliver_pending
from clanker_on_call.notifications.slack import SlackWebhook
from clanker_on_call.monitoring.checks.runner import Status
from clanker_on_call.monitoring.scheduler import Scheduler
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.providers.anthropic import AnthropicModel
from clanker_on_call.tools.sanitize import redact


def positive(key, default):
    return TypeAdapter(PositiveInt).validate_python(get_setting(key, default))


class Runtime:
    suppress_notifications = False
    webhook_setting = "SLACK_WEBHOOK_URL"

    def __init__(self):
        self.history = History(get_setting("CLANKER_DATA", "./data"), positive("CLANKER_HISTORY_DAYS", "30"))
        self.interval = positive("CHECK_INTERVAL", "3600")
        self.auto = get_setting("CLANKER_AUTO", "false").lower() == "true"
        self.limits = Limits.from_env()
        self.daily = positive("CLANKER_DAILY_RUNS", DEFAULT_DAILY_RUNS)
        self.checks = load_checks()
        self.service_secrets = (get_setting("JELLYFIN_API_KEY"), get_setting("VM_MCP_TOKEN"))
        if get_setting("TRUENAS_URL", ""):
            self.service_secrets += (get_setting("TRUENAS_API_KEY"),)
        self.tools = investigation_tools()
        self.provider = model_provider()
        if self.auto:
            if self.provider == "openai":
                get_setting("OPENAI_MODEL")
            else:
                self.credentials()

    def credentials(self):
        return get_setting("ANTHROPIC_MODEL"), get_setting("ANTHROPIC_API_KEY")

    async def run(self, incident, fingerprint="", *, guidance: str = "", incident_id=None):
        return await self._execute(incident, guidance, fingerprint, incident_id)

    async def finish_reserved(self, incident, guidance: str, incident_id):
        """Complete a dashboard or automatic reservation even if provider setup fails."""
        try:
            await self._execute(incident, guidance, incident_id=incident_id, reserved=True)
        except Exception as error:
            logging.error("Investigation setup failed (%s)", type(error).__name__)
            self.history.update(incident, [], StopReason.ERROR.value)

    async def _execute(self, incident, guidance, fingerprint="", incident_id=None, *, reserved=False):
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
        if not reserved:
            blocked = self.history.reserve(incident, fingerprint, self.daily, self.limits.deadline_seconds,
                                           incident_id=incident_id)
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
        if state == StopReason.COMPLETED and report:
            await self._notify_completion(incident.id, incident_id, report)
        return {"reason": state, "report": report, "events": events}

    def notification_provider(self) -> NotificationProvider | None:
        if self.suppress_notifications:
            return None
        enabled = get_setting("CLANKER_SLACK_ALERTS", "false").lower()
        if enabled not in ("true", "false"):
            raise SettingError("CLANKER_SLACK_ALERTS must be true or false")
        return SlackWebhook(get_setting(self.webhook_setting)) if enabled == "true" else None

    async def _notify_completion(self, run_id, incident_id, report):
        """Attempt once after saving. Delivery cannot change the investigation outcome."""
        try:
            provider = self.notification_provider()
            if not provider:
                return
            await provider.send(investigation_notice(run_id, incident_id, report, dashboard_url()))
        except Exception as error:
            logging.warning("Investigation %s notification unconfirmed (%s)", run_id, type(error).__name__)
        else:
            logging.info("Investigation %s notification accepted", run_id)

    async def poll(self):
        policies = {}
        for check in self.checks:
            key = "CLANKER_PRIORITY_" + check.name.upper().replace("-", "_")
            try:
                policies[check.name] = resolve_policy(get_setting(key, "medium").lower())
            except ValueError:
                raise SettingError(f"{key} must be low, medium or high") from None
        provider = self.notification_provider()
        origin = dashboard_url()
        self.schedules = {name: load_schedule(name, self.interval) for name in policies}
        scheduler = Scheduler(self.checks, self.schedules)
        latest = {}
        pending_delivery = set()
        ready = asyncio.Event()

        async def deliver():
            while True:
                await ready.wait()
                ready.clear()
                names = pending_delivery.copy()
                pending_delivery.clear()
                await deliver_pending(self.history, provider, names, origin)

        def record(result):
            name = result.check
            logging.info("%s %s", name, result.status.value)
            latest[name] = result
            # Keep partial startup snapshots distinct from complete observations.
            fingerprint = None
            if len(latest) == len(policies):
                fingerprint = ", ".join(f"{key} {latest[key].status.value}" for key in policies
                                        if latest[key].status != Status.OK)
            detail = ("Check unavailable" if result.status == Status.UNKNOWN
                      else redact(result.summary, self.service_secrets)[:512])
            if (name == "truenas" and result.status == Status.UNKNOWN
                    and "TrueNAS certificate fingerprint mismatch" in result.summary):
                detail = "TrueNAS certificate fingerprint mismatch"
            sample = {"name": name, "status": result.status.value, "detail": detail}
            states = self.history.record([sample], fingerprint, policies=policies, notify=provider is not None)
            if provider:
                pending_delivery.add(name)
                ready.set()
            if self.auto and states[name] == IncidentState.OPEN:
                # Reserve before refreshing OAuth. Busy checks retry on their next sample.
                incident = Incident("monitor", name, f"{name} {result.status.value}",
                                    (replace(result, summary=detail),))
                identifier = self.history.reserve_open(incident, self.daily, self.limits.deadline_seconds)
                if identifier:
                    tasks.create_task(self.finish_reserved(incident, "", identifier))
            return states[name]

        async with asyncio.TaskGroup() as tasks:
            if provider:
                tasks.create_task(deliver())
            await scheduler.run(record)

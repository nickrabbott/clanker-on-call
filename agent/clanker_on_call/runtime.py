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
    DEFAULT_DAILY_RUNS, Limits, SettingError, dashboard_url, get_setting, homelab_context,
    investigation_tools, load_checks, load_jellyfin, load_truenas, load_schedule, model_provider, vm_scope,
)
from clanker_on_call.history import History
from clanker_on_call.settings_file import file_reason
from clanker_on_call.maintenance import Maintenance
from clanker_on_call import approvals
from clanker_on_call.releases import ReleaseReview, assess
from clanker_on_call.incidents.models import Incident, IncidentState
from clanker_on_call.incidents.recurrence import with_history
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.notifications.maintenance_watch import MaintenanceWatch
from clanker_on_call.notifications import NotificationProvider, slack_approvals
from clanker_on_call.notifications.messages import investigation_notice
from clanker_on_call.notifications.incidents import deliver_pending
from clanker_on_call.notifications.operations import announce_deployment, deliver_remediations, release_version
from clanker_on_call.notifications.slack import SlackWebhook
from clanker_on_call.monitoring.checks.health import TrueNasVmsProbe
from clanker_on_call.monitoring.checks.runner import Status
from clanker_on_call.monitoring.measurements import encode
from clanker_on_call.monitoring.scheduler import Scheduler
from clanker_on_call.policies.permissions import GuideReads, RemediationPolicy
from clanker_on_call.tools.redeploy import RedeployJellyfin
from clanker_on_call.tools.vm import StartVm
from clanker_on_call.tools.refresh import RefreshGuide
from clanker_on_call.providers.anthropic import AnthropicModel
from clanker_on_call.tools.sanitize import redact


def positive(key, default):
    return TypeAdapter(PositiveInt).validate_python(get_setting(key, default))


class Runtime:
    maintenance = None
    approvals = None
    slack_gate = None
    allow_refresh = False
    allow_redeploy = False
    vm_starts = frozenset()
    suppress_notifications = False
    webhook_setting = "SLACK_WEBHOOK_URL"

    def __init__(self):
        data = get_setting("CLANKER_DATA", "./data")
        try:
            self.history = History(data, positive("CLANKER_HISTORY_DAYS", "30"))
        except OSError as error:
            raise SettingError(f"Cannot use CLANKER_DATA at {data}: {file_reason(error)}") from None
        self.interval = positive("CHECK_INTERVAL", "3600")
        self.auto = get_setting("CLANKER_AUTO", "false").lower() == "true"
        self.allow_redeploy = get_setting("CLANKER_ALLOW_JELLYFIN_REDEPLOY", "false").lower() == "true"
        if self.allow_redeploy and not get_setting("TRUENAS_URL", ""):
            raise SettingError("Jellyfin redeployment requires TRUENAS_URL")
        grants = get_setting("CLANKER_VM_START_NAMES", "")
        if grants:
            self.vm_starts = frozenset(name.strip() for name in grants.split(","))
            if any(not name or "*" in name for name in self.vm_starts) or not get_setting("TRUENAS_URL", ""):
                raise SettingError("VM startup requires exact guest names and TRUENAS_URL")
        self.allow_refresh = get_setting("CLANKER_ALLOW_GUIDE_REFRESH", "false").lower() == "true"
        self.limits = Limits.from_settings()
        self.daily = positive("CLANKER_DAILY_RUNS", DEFAULT_DAILY_RUNS)
        self.checks = load_checks()
        self.service_secrets = (get_setting("JELLYFIN_API_KEY"), get_setting("VM_MCP_TOKEN"))
        if get_setting("PIHOLE_IP", "") and (pihole_secret := get_setting("PIHOLE_PASSWORD", "")):
            self.service_secrets += (pihole_secret,)
        if get_setting("CLOUDFLARE_TUNNEL_ID", ""):
            self.service_secrets += (get_setting("CLOUDFLARE_API_TOKEN"),)
        if get_setting("TRUENAS_URL", ""):
            mode = get_setting("CLANKER_RELEASE_REVIEW", "off").lower()
            if mode not in ("off", "notes", "assess"):
                raise SettingError("CLANKER_RELEASE_REVIEW must be off, notes or assess")
            reviews = None
            if mode != "off":
                review_limit = positive("CLANKER_DAILY_RELEASE_REVIEWS", "8")
                try:
                    reviews = ReleaseReview(self.history, self.review_release if mode == "assess" else None,
                                            get_setting("CLANKER_RELEASE_REGISTRY_PATH", ""), review_limit)
                except OSError as error:
                    raise SettingError("Cannot read CLANKER_RELEASE_REGISTRY_PATH at "
                                       f"{get_setting('CLANKER_RELEASE_REGISTRY_PATH', '')}: {file_reason(error)}") from None
                except ValueError:
                    raise SettingError("CLANKER_RELEASE_REGISTRY_PATH has invalid TOML or repository mappings") from None
            self.maintenance = Maintenance(self.history, load_truenas(), reviews)
            self.service_secrets += (get_setting("TRUENAS_API_KEY"),)
        self.approvals = approvals.configured(self.history)
        if self.approvals and "redeploy" in self.approvals.scopes:
            self.allow_redeploy = False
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

    async def model_session(self):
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
        return adapter, connect, model, (key, *self.service_secrets)

    async def review_release(self, release):
        adapter, connect, model, secrets = await self.model_session()
        async with connect() as client:
            return await assess(adapter(client, model, secrets), release, self.limits.max_output_tokens)

    async def _execute(self, incident, guidance, fingerprint="", incident_id=None, *, reserved=False):
        adapter, connect, model, secrets = await self.model_session()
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
            tools, policy = self.tools, GuideReads()
            # Only automatic investigations of a monitored incident may receive an action tool. Manual
            # investigations, launched by a person from the dashboard or the command line, always stay
            # read-only, including once supervised actions arrive. test_manual_investigations_stay_read_only.
            if reserved and incident_id and incident.source == "monitor" and self.auto:
                action = None
                if self.allow_refresh and incident.resource == "jellyfin-guide":
                    action = RefreshGuide(load_jellyfin(), self.history, incident_id, str(incident.id))
                if self.allow_redeploy and incident.resource == "jellyfin":
                    action = RedeployJellyfin(load_jellyfin(), load_truenas(), self.history, incident_id, str(incident.id))
                if self.vm_starts and incident.resource == "truenas-vms":
                    action = StartVm(load_truenas(), self.history, incident_id, str(incident.id),
                                     incident.summary, self.vm_starts, *vm_scope())
                if action:
                    tools = {**tools, action.spec.name: action}
                    policy = RemediationPolicy(str(incident.id), incident.resource)
            # Keep the stored run and action preconditions tied to the original observation.
            if incident_id:
                summary = with_history(incident.summary, self.history.recurrence(incident_id))
                incident = replace(incident, summary=summary)
            async with connect() as client:
                outcome = await investigate(
                    incident, model=adapter(client, model, secrets), registry=tools,
                    policy=policy, limits=self.limits, trace=trace, secrets=secrets,
                    guidance=redact(guidance[:1024], secrets) if incident.source == "manual" else "",
                    # Read per run, so edits apply without a restart.
                    homelab=redact(homelab_context()[0], secrets),
                )
            report = outcome.report.model_dump() if outcome.report else None
            if report:
                for field in ("conclusion", "narrative", "remediation"):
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
            refresh = redeploy = vm_start = None
            if (self.allow_refresh or self.allow_redeploy or self.vm_starts) and incident_id:
                item = self.history.incident(incident_id)
                for event in item["events"] if item else ():
                    if event["detail"] == f"Run {run_id}" and event["event"].startswith("guide refresh "):
                        refresh = event["event"].removeprefix("guide refresh ")
                    if event["detail"].startswith(f"Run {run_id}") and event["event"].startswith("Jellyfin redeploy "):
                        redeploy = event["event"].removeprefix("Jellyfin redeploy ")
                    if event["detail"] == f"Run {run_id}" and event["event"].startswith("TrueNAS VM start "):
                        vm_start = event["event"].removeprefix("TrueNAS VM start ")
            await provider.send(investigation_notice(
                run_id, incident_id, report, dashboard_url(), refresh, redeploy, vm_start
            ))
        except Exception as error:
            logging.warning("Investigation %s notification unconfirmed (%s)", run_id, type(error).__name__)
        else:
            logging.info("Investigation %s notification accepted", run_id)

    async def poll(self):
        policies = {}
        for check in self.checks:
            if isinstance(check, TrueNasVmsProbe):
                check.verification = self.history.verification_for
            key = "CLANKER_PRIORITY_" + check.name.upper().replace("-", "_")
            try:
                policies[check.name] = resolve_policy(get_setting(key, "medium").lower())
            except ValueError:
                raise SettingError(f"{key} must be low, medium or high") from None
        provider = self.notification_provider()
        origin = dashboard_url()
        beta = self.webhook_setting == "BETA_SLACK_WEBHOOK_URL"
        self.slack_gate = slack_approvals.configured(self.approvals, beta=beta, muted=self.suppress_notifications)
        self.schedules = {name: load_schedule(name, self.interval) for name in policies}
        scheduler = self.scheduler = Scheduler(self.checks, self.schedules)
        watch = None
        if self.approvals:
            watch = self.slack_gate.watch if self.slack_gate else MaintenanceWatch(None, self.approvals)
        candidates = {}
        latest = {}
        pending_delivery = set()
        ready = asyncio.Event()

        announce = provider is not None and get_setting("CLANKER_NOTIFY_DEPLOY", "false").lower() == "true"

        async def deliver():
            nonlocal announce
            while True:
                await ready.wait()
                ready.clear()
                names = pending_delivery.copy()
                pending_delivery.clear()
                await deliver_pending(self.history, provider, names, origin)
                await deliver_remediations(self.history, provider, names, origin)
                # Announce after the first complete round, whatever it found. Unrelated service
                # health shouldn't delay confirming a release. The notice lists what's failing.
                if announce and latest.keys() == policies.keys():
                    announce = False
                    await announce_deployment(
                        self.history, provider, origin,
                        "Beta" if self.webhook_setting == "BETA_SLACK_WEBHOOK_URL" else "Production",
                        release_version(), auto=self.auto, refresh=self.allow_refresh, redeploy=self.allow_redeploy, vm_start=bool(self.vm_starts),
                        statuses={name: latest[name].status.value for name in policies},
                    )

        def coordinate(result, state):
            name = result.check
            verification = self.history.verification_for(name)
            if verification and verification.state == "pending":
                scheduler.verifying.add(name)
                return
            if not self.auto or state != IncidentState.OPEN:
                return
            if verification:
                if verification.state != "unverified":
                    return
                identifier = verification.incident
                summary = verification.summary(result.status.value, result.summary)
                incident = Incident("verification", name, summary, (result,))
                blocked = self.history.reserve(
                    incident, identifier, self.daily, self.limits.deadline_seconds,
                    incident_id=identifier, request_id=f"verification:{identifier}",
                )
                if blocked:
                    logging.info("Verification follow-up deferred (%s)", blocked)
                    if blocked == "busy":
                        scheduler.verifying.add(name)
                    return
            else:
                if name in candidates and not candidates[name].done():
                    scheduler.verifying.add(name)
                    return
                summary = f"{name} {result.status.value}. Latest check: {result.summary}"
                incident = Incident("monitor", name, summary, (result,))
                identifier = self.history.reserve_open(incident, self.daily, self.limits.deadline_seconds)
                if not identifier:
                    return
            logging.info("Starting %s investigation %s for incident %s", incident.source, incident.id, identifier)
            task = tasks.create_task(self.finish_reserved(incident, "", identifier))
            # Avoid sleeping through an action started just after this callback.
            if not verification and ((self.allow_refresh and name == "jellyfin-guide")
                                     or (self.allow_redeploy and name == "jellyfin")
                                     or (self.vm_starts and name == "truenas-vms")):
                candidates[name] = task
                scheduler.verifying.add(name)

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
            if result.status != Status.UNKNOWN and result.measurements:
                sample["measurements"] = encode(result.measurements)
            if result.status != Status.UNKNOWN and result.condition:
                sample["condition"] = result.condition
            states = self.history.record([sample], fingerprint, policies=policies, notify=provider is not None)
            if provider:
                pending_delivery.add(name)
                ready.set()
            if (name == "jellyfin" and states[name] == IncidentState.OPEN and watch
                    and "redeploy" in self.approvals.scopes):
                watch.recheck.set()
            scheduler.verifying.discard(name)
            if states[name] in (IncidentState.OPEN, IncidentState.RECOVERING):
                coordinate(replace(result, summary=detail), states[name])
            return states[name]

        async with asyncio.TaskGroup() as tasks:
            if provider:
                tasks.create_task(deliver())
            socket = tasks.create_task(self.slack_gate.run()) if self.slack_gate else None
            discovery = tasks.create_task(watch.run()) if watch and not self.slack_gate else None
            verifier = tasks.create_task(self.approvals.run()) if self.approvals else None
            worker = None
            if self.maintenance:
                updates = None
                if provider and get_setting("CLANKER_NOTIFY_APP_UPDATES", "false").lower() == "true":
                    updates = provider if beta else SlackWebhook(get_setting("APP_UPDATES_SLACK_WEBHOOK_URL"))
                worker = tasks.create_task(self.maintenance.run(updates, origin, beta))
            try:
                await scheduler.run(record)
            finally:
                if socket:
                    socket.cancel()
                if discovery:
                    discovery.cancel()
                if verifier:
                    verifier.cancel()
                if worker:
                    worker.cancel()

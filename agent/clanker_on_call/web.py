"""Private dashboard with explicitly authorized manual actions."""

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from starlette.applications import Starlette
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles


from clanker_on_call.config import SettingError, get_setting
from clanker_on_call.dashboard_access import DashboardAccess
from clanker_on_call.incidents.models import Incident
from clanker_on_call.monitoring.checks.runner import Result, Status


class Ask(BaseModel):
    """A free-form investigation from the dashboard, like investigate "..." on the command line."""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    question: str = Field(min_length=3, max_length=1000)


class Launch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    guidance: str = Field(default="", max_length=1024)


def dashboard(runtime, *, local=False):
    access = DashboardAccess(local=local)
    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    built = (dist / "index.html").is_file()
    index = dist / "index.html" if built else Path(__file__).with_name("dashboard.html")
    page = index.read_text()
    assets = "'self'" if built else "'unsafe-inline'"
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": (
            "default-src 'none'; connect-src 'self'; img-src 'self'; "
            f"script-src {assets}; style-src {assets}; frame-ancestors 'none'; base-uri 'none'"
        ),
    }

    @asynccontextmanager
    async def lifespan(app):
        async with asyncio.TaskGroup() as group:
            task = group.create_task(runtime.poll())
            try:
                yield
            finally:
                task.cancel()

    async def home(request):
        return HTMLResponse(page, headers=headers)

    def slack_status():
        gate = getattr(runtime, "slack_gate", None)
        if not gate:
            return "disabled"
        return "connected" if gate.online else "offline"

    def configuration(request):
        # Explicit public fields only. Never serialize clients, the environment or tool arguments.
        try:
            model = get_setting(f"{runtime.provider.upper()}_MODEL", "")
            slack = not runtime.suppress_notifications and get_setting("CLANKER_SLACK_ALERTS", "false").lower() == "true"
        except SettingError:
            return JSONResponse({"error": "Configuration unavailable"}, status_code=503, headers=headers)
        return JSONResponse({
            "provider": runtime.provider,
            "model": model or None,
            "slack": slack,
            "slack_approval": slack_status(),
            "daily": runtime.daily,
            "history_days": runtime.history.days,
            "turns": runtime.limits.max_turns,
            "calls": runtime.limits.max_calls,
            "deadline": runtime.limits.deadline_seconds,
            "tool_timeout": runtime.limits.tool_timeout_seconds,
            "tools": sorted(runtime.tools),
            # Whether a settings file is in use. Never its path or contents.
            "settings_file": bool(os.environ.get("CLANKER_CONFIG", "").strip()),
        }, headers=headers)

    def mark_interrupted(runs):
        now = time.time()
        for run in runs:
            if run["state"] == "running" and now - run["at"] > runtime.limits.deadline_seconds + 60:
                run["state"] = "interrupted"
        return now

    def status(request):
        snapshot = runtime.history.snapshot()
        now = mark_interrupted(snapshot["runs"])
        incidents = runtime.history.incidents()
        states = {i["check"]: i["state"] for i in incidents if i["state"] != "resolved"}
        schedules = getattr(runtime, "schedules", {})
        series = runtime.history.check_series(schedules)
        scheduler = getattr(runtime, "scheduler", None)
        cards = [{"name": name, "samples": series[name],
                  "verifying": bool(scheduler and name in scheduler.verifying),
                  "interval": scheduler.delay(name, states.get(name)) if scheduler else schedule.delay(states.get(name))}
                 for name, schedule in schedules.items()]
        return JSONResponse({**snapshot, "now": now, "incidents": incidents, "cards": cards,
                             "interval": runtime.interval, "auto": runtime.auto,
                             "vm_start": runtime.auto and bool(getattr(runtime, "vm_starts", ())),
                             "redeploy": runtime.auto and getattr(runtime, "allow_redeploy", False),
                             "guide_refresh": runtime.auto and getattr(runtime, "allow_refresh", False),
                             "deadline": runtime.limits.deadline_seconds,
                             "can_ask": access.available(request)}, headers=headers)

    def incident(request):
        item = runtime.history.incident(str(request.path_params["identifier"]))
        if item is None:
            return PlainTextResponse("Incident unavailable or expired", status_code=404, headers=headers)
        if request.url.path.startswith("/api/"):
            mark_interrupted(item["runs"])
            item["can_launch"] = bool(item["opened_at"] and access.available(request))
            return JSONResponse(item, headers=headers)
        return HTMLResponse(page, headers=headers)

    def investigation(request):
        runs = runtime.history.investigations(str(request.path_params["identifier"]))
        if not runs:
            return PlainTextResponse("Investigation unavailable or expired", status_code=404, headers=headers)
        if request.url.path.startswith("/api/"):
            mark_interrupted(runs)
            return JSONResponse(runs[0], headers=headers)
        return HTMLResponse(page, headers=headers)

    async def launch(request):
        def reject(message, status):
            return JSONResponse({"error": message}, status_code=status, headers=headers)

        if request.headers.get("content-type") != "application/json" or not await access.permits(request):
            return reject("Launch not authorized. Check your login and dashboard configuration.", 403)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8192:
                return reject("Request too large", 413)
            body.extend(chunk)
        try:
            data = Launch.model_validate_json(body)
        except ValueError:
            return reject("Invalid request", 400)
        identifier = str(request.path_params["identifier"])
        item = runtime.history.incident(identifier)
        if not item or not item["opened_at"]:
            return reject("Incident unavailable", 404)
        check = item["check"]
        evidence = Result(check, Status(item["last_status"]), "")
        summary = (f"Investigate {check}. Incident {item['state']}, opened at {item['opened_at']} "
                   f"for {item['opening_reason']}. Last observation at {item['last_observed_at']}.")
        opening = next((e for e in item["events"] if e["event"].startswith("open · ")), None)
        if opening:
            summary += f" Opening evidence: {opening['detail']}"
        run = Incident("manual", check, summary, (evidence,))
        blocked = runtime.history.reserve(run, "", runtime.daily, runtime.limits.deadline_seconds,
                                          incident_id=identifier, request_id=str(data.request_id))
        if blocked:
            return reject(blocked, 429 if blocked == "daily limit" else 409)
        return JSONResponse({"id": str(run.id)}, status_code=202, headers=headers,
                            background=BackgroundTask(runtime.finish_reserved, run, data.guidance, identifier))

    async def ask(request):
        def reject(message, status):
            return JSONResponse({"error": message}, status_code=status, headers=headers)

        # The same gate as launching from an incident: loopback or Cloudflare Access, and a matching origin.
        if request.headers.get("content-type") != "application/json" or not await access.permits(request):
            return reject("Launch not authorized. Check your login and dashboard configuration.", 403)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8192:
                return reject("Request too large", 413)
            body.extend(chunk)
        try:
            data = Ask.model_validate_json(body)
        except ValueError:
            return reject("Describe what to investigate in 3 to 1,000 characters.", 400)
        run = Incident("manual", "homelab", data.question.strip())
        blocked = runtime.history.reserve(run, "", runtime.daily, runtime.limits.deadline_seconds,
                                          request_id=str(data.request_id))
        if blocked:
            message = {"busy": "Another investigation is running. Try again when it finishes.",
                       "daily limit": "The daily investigation limit is reached."}.get(blocked, blocked)
            return reject(message, 429 if blocked == "daily limit" else 409)
        return JSONResponse({"id": str(run.id)}, status_code=202, headers=headers,
                            background=BackgroundTask(runtime.finish_reserved, run, "", None))

    def maintenance(request):
        service = getattr(runtime, "maintenance", None)
        data = service.snapshot() if service else {"enabled": False}
        actions = getattr(runtime, "approvals", None)
        if access.available(request):
            if actions:
                data = {**data, "actions": sorted(actions.scopes), "activity": actions.activity(),
                        "availability": actions.availability.copy()}
            if getattr(runtime, "slack_gate", None):
                data = {**data, "actions": data.get("actions", []), "slack_approval": slack_status()}
        return JSONResponse(data, headers=headers)

    async def decision(request):
        actions = getattr(runtime, "approvals", None)
        actor = await access.identity(request)
        if not actions or not actor or request.headers.get("content-type") != "application/json":
            return JSONResponse({}, status_code=403, headers=headers)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 512:
                return JSONResponse({}, status_code=413, headers=headers)
            body.extend(chunk)
        try:
            data = json.loads(body)
            if data.keys() == {"op", "scope"} and data["op"] == "preview":
                result = await actions.preview(actor, data["scope"])
            elif (data.keys() == {"op", "scope", "incident"} and data["op"] == "preview"
                  and data["scope"] == "redeploy"):
                result = await actions.preview(actor, "redeploy", data["incident"])
            elif data.keys() == {"op", "id"} and data["op"] == "slack":
                if not runtime.slack_gate:
                    raise ValueError
                await runtime.slack_gate.send(actor, str(UUID(data["id"])))
                result = {"state": "sent"}
            elif data.keys() == {"op", "id"} and data["op"] in ("approve", "reject"):
                state = await actions.decide(actor, str(UUID(data["id"])), data["op"] == "approve")
                result = {"state": state}
            else:
                raise ValueError
        except Exception:
            return JSONResponse({}, status_code=409, headers=headers)
        return JSONResponse(result, headers=headers)

    def health(request):
        return PlainTextResponse("OK", headers=headers)

    routes = [
        Route("/", home),
        Route("/api/status", status),
        Route("/api/maintenance", maintenance),
        Route("/api/maintenance/decision", decision, methods=["POST"]),
        Route("/api/configuration", configuration),
        Route("/incidents/{identifier:uuid}", incident),
        Route("/api/incidents/{identifier:uuid}", incident),
        Route("/api/incidents/{identifier:uuid}/investigations", launch, methods=["POST"]),
        Route("/api/investigations", ask, methods=["POST"]),
        Route("/investigations/{identifier:uuid}", investigation),
        Route("/api/investigations/{identifier:uuid}", investigation),
        Route("/healthz", health),
    ]
    if built:
        routes.extend(Route(path, home) for path in ("/services", "/maintenance", "/incidents", "/investigations", "/configuration"))
        routes.append(Mount("/assets", app=StaticFiles(directory=dist / "assets")))
    return Starlette(routes=routes, lifespan=lifespan)

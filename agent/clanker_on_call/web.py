"""Private dashboard with one explicitly authorized manual action."""

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from starlette.applications import Starlette
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route


from clanker_on_call.dashboard_access import DashboardAccess
from clanker_on_call.incidents.models import Incident
from clanker_on_call.monitoring.checks.runner import Result, Status


class Launch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    guidance: str = Field(default="", max_length=1024)


def dashboard(runtime, *, local=False):
    access = DashboardAccess(local=local)
    page = Path(__file__).with_name("dashboard.html").read_text()
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'"}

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
                             "redeploy": runtime.auto and getattr(runtime, "allow_redeploy", False),
                             "guide_refresh": runtime.auto and getattr(runtime, "allow_refresh", False),
                             "deadline": runtime.limits.deadline_seconds}, headers=headers)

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

    def health(request):
        return PlainTextResponse("OK", headers=headers)

    return Starlette(routes=[Route("/", home), Route("/api/status", status),
                             Route("/incidents/{identifier:uuid}", incident),
                             Route("/api/incidents/{identifier:uuid}", incident),
                             Route("/api/incidents/{identifier:uuid}/investigations", launch, methods=["POST"]),
                             Route("/investigations/{identifier:uuid}", investigation),
                             Route("/api/investigations/{identifier:uuid}", investigation),
                             Route("/healthz", health)], lifespan=lifespan)

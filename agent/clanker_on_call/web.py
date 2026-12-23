"""Read-only dashboard. Authentication is the responsibility of the private ingress."""

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route


def dashboard(runtime):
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

    def status(request):
        snapshot = runtime.history.snapshot()
        now = time.time()
        for run in snapshot["runs"]:
            if run["state"] == "running" and now - run["at"] > runtime.limits.deadline_seconds + 60:
                run["state"] = "interrupted"
        return JSONResponse({**snapshot, "now": now,
                             "interval": runtime.interval, "auto": runtime.auto,
                             "deadline": runtime.limits.deadline_seconds}, headers=headers)

    def health(request):
        return PlainTextResponse("OK", headers=headers)

    return Starlette(routes=[Route("/", home), Route("/api/status", status),
                             Route("/healthz", health)], lifespan=lifespan)

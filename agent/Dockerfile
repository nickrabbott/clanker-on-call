FROM --platform=$BUILDPLATFORM node:24-slim AS frontend
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /bin/uv

WORKDIR /app
COPY agent/pyproject.toml agent/uv.lock ./
RUN uv sync --locked --no-dev --no-cache

COPY agent/clanker_on_call ./clanker_on_call
COPY --from=frontend /ui/dist /frontend/dist
ENV CLANKER_NOTIFY_DEPLOY=true
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
CMD ["python", "-m", "clanker_on_call"]

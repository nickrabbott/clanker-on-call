FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache

COPY clanker_on_call ./clanker_on_call
ENV CLANKER_NOTIFY_DEPLOY=true
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
CMD ["python", "-m", "clanker_on_call"]

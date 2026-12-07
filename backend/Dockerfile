FROM python:3.12-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app/backend

COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app
COPY data/synthetic_policies /app/data/synthetic_policies

RUN uv sync --locked --no-dev && mkdir -p /var/lib/intake-weave

ENV PATH="/app/backend/.venv/bin:${PATH}" \
    INTAKE_DATA_DIR=/var/lib/intake-weave

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

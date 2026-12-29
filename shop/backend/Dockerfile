FROM ghcr.io/astral-sh/uv:0.12.23 AS uv
FROM python:3.12-slim AS builder

COPY --from=uv /uv /uvx /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim AS runtime
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home shop
COPY --from=builder --chown=shop:shop /app/.venv /app/.venv
COPY --chown=shop:shop app ./app
COPY --chown=shop:shop alembic ./alembic
COPY --chown=shop:shop alembic.ini ./alembic.ini
USER shop
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

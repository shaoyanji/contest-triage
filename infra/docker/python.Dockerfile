# One image for the API and the worker: both import the engine as a library.
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 ct

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY apps/api ./apps/api
COPY apps/worker ./apps/worker
COPY infra/alembic.ini ./infra/alembic.ini
COPY infra/migrations ./infra/migrations

RUN pip install --no-cache-dir ".[parse]" ./apps/api ./apps/worker

USER ct
ENV PYTHONUNBUFFERED=1 SCRATCH_DIR=/tmp/ct-scans
EXPOSE 8000
CMD ["uvicorn", "ct_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

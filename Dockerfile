# syntax=docker/dockerfile:1.4

ARG PYTHON_VERSION=3.13-slim-bookworm

# ---- Build stage: resolve and install dependencies with Poetry ----
FROM python:${PYTHON_VERSION} AS builder

ARG POETRY_VERSION=2.2.1
ENV POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=1 \
    POETRY_VIRTUALENVS_CREATE=1 \
    POETRY_CACHE_DIR=/tmp/poetry_cache

RUN pip install --no-cache-dir "poetry==${POETRY_VERSION}"

WORKDIR /app

# Copy dependency manifests first for better layer caching
COPY pyproject.toml poetry.lock ./

RUN poetry install --only main --no-root && rm -rf "$POETRY_CACHE_DIR"

# ---- Runtime stage ----
FROM python:${PYTHON_VERSION} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

# Runtime system dependencies (netcat is used by the boot script's DB wait loop). `upgrade` pulls the Debian security fixes
# published after the base image was built (the image scan fails the build on any HIGH/CRITICAL OS package with a fix).
RUN apt-get update && apt-get -y --no-install-recommends upgrade && apt-get install -y --no-install-recommends \
    netcat-traditional \
    libpq5 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv

# The running app never calls pip, and pip bundles its own copies of msgpack, urllib3 and setuptools that image scanners
# flag (CVEs we cannot upgrade from the app's lock file). Remove pip, both the base image's and the virtualenv's, instead of
# carrying it. Dependencies are installed in the builder stage; nothing here installs packages.
RUN rm -rf /usr/local/lib/python3*/site-packages/pip /usr/local/lib/python3*/site-packages/pip-*.dist-info \
           /usr/local/bin/pip /usr/local/bin/pip3* \
           /app/.venv/lib/python3*/site-packages/pip /app/.venv/lib/python3*/site-packages/pip-*.dist-info \
           /app/.venv/bin/pip*

# Copy application code
RUN mkdir -p /app/private_uploads /app/uploads /app/uploaded_notes

COPY ./app /app/app

# Copy alembic configuration
COPY ./alembic.ini /app/alembic.ini

# Operational scripts (dev DB bootstrap, health-data re-encryption)
COPY ./scripts /app/scripts

# Copy run script
COPY ./boot/docker-run.sh /opt/run.sh
RUN chmod +x /opt/run.sh

# Create non-root user for security
RUN useradd --create-home --shell /bin/bash app && \
    chown -R app:app /app
# Private upload volume mount point (owned by the app user so a fresh named volume is writable)

USER app

EXPOSE 8000

CMD ["/opt/run.sh"]

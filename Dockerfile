FROM node:26-slim AS frontend-builder

WORKDIR /frontend

ARG APP_VERSION=dev
ENV NEXT_PUBLIC_APP_VERSION=${APP_VERSION}

# Copy dependency manifests first for better layer caching.
COPY frontend/package*.json ./
RUN npm ci --no-audit

COPY frontend/ ./
RUN npm run build


FROM python:3.13-slim AS python-builder

WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential && \
  rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.13.16
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock LICENSE ./
COPY tg_signer/ tg_signer/
COPY tg_signer_contracts/ tg_signer_contracts/
COPY backend/ backend/

# Keep the existing architecture support boundary for tgcrypto.
ARG TARGETARCH
RUN if [ "${TARGETARCH}" = "amd64" ]; then set -- --extra speedup; fi && \
    uv sync --locked --no-dev --no-editable --no-cache "$@"

FROM python:3.13-slim AS app

ENV PYTHONUNBUFFERED=1 \
  PYTHONDONTWRITEBYTECODE=1 \
  PIP_DISABLE_PIP_VERSION_CHECK=1 \
  PIP_NO_CACHE_DIR=1 \
  PORT=8080 \
  TZ=Asia/Shanghai \
  MALLOC_ARENA_MAX=2

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends tzdata gosu && \
  rm -rf /var/lib/apt/lists/*
  

# Keep Komari in the default image; credentials control whether it starts.
COPY --from=ghcr.io/komari-monitor/komari-agent@sha256:d01d7610180baa53e7f5005d2638de99afe2e871cd22a2c514356047259a8823 /app/komari-agent /app/komari-agent

# Installed project and runtime dependencies; no compiler or source checkout.
COPY --from=python-builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

# Frontend static files served from /web.
RUN mkdir -p /web
COPY --from=frontend-builder /frontend/out /web

# Data dir (mapped via volume).
RUN mkdir -p /data

# Non-root user.
ARG APP_UID=10001
ARG APP_GID=10001
RUN groupadd -r -g ${APP_GID} app && \
  useradd -r -u ${APP_UID} -g app -d /app -s /usr/sbin/nologin app && \
  chown -R app:app /data

# Runtime entrypoint auto-adapts to mounted /data ownership.
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8080

# Healthcheck uses the PORT env var.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://localhost:{os.getenv(\"PORT\", \"8080\")}/healthz').read()"

# Start with env-driven PORT (Zeabur sets this automatically).
ENTRYPOINT ["/entrypoint.sh"]

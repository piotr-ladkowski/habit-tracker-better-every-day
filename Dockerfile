# syntax=docker/dockerfile:1.7
# Better Every Day: one container, one Uvicorn worker, UID 10001, port 8000.
# Build:  docker build -t better-every-day:dev .
# The base image is pinned by tag; pin by digest in your own registry mirror if you need
# bit-for-bit rebuilds (the CI workflow records the resulting image digest).
ARG PYTHON_IMAGE=python:3.13-slim-trixie

FROM ${PYTHON_IMAGE} AS build
ARG UV_VERSION=0.13.15
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install --no-cache-dir "uv==${UV_VERSION}"
WORKDIR /src
# Dependencies first: this layer is cached until the lock file changes.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
RUN python -m compileall -q -j 0 app migrations

FROM ${PYTHON_IMAGE} AS runtime
ARG APP_VERSION=dev
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="Better Every Day" \
      org.opencontainers.image.description="Private two-person habit, goal and recovery tracker" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="UNLICENSED"
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONHASHSEED=random \
    PATH=/opt/venv/bin:$PATH \
    DATABASE_PATH=/data/better-every-day.sqlite3 \
    TMPDIR=/tmp
# Apply pending Debian security updates on top of the pinned base tag. This makes the build
# depend on the package mirror, which is the usual trade-off: rebuild regularly for fresh fixes.
RUN apt-get update \
 && apt-get -y --no-install-recommends upgrade \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*
# A fixed numeric UID/GID so Kubernetes runAsNonRoot and volume ownership are verifiable.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin app \
 && mkdir -p /data /app \
 && chown 10001:10001 /data \
 && chmod 0750 /data
# No package manager at runtime: the app needs neither pip nor setuptools, and removing them also
# removes their vendored libraries from the attack surface and from vulnerability scans.
RUN python -m pip uninstall -y pip setuptools wheel >/dev/null 2>&1 || true \
 && rm -rf /usr/local/lib/python3*/site-packages/pip* /usr/local/lib/python3*/site-packages/setuptools* \
           /usr/local/lib/python3*/site-packages/wheel* /usr/local/lib/python3*/site-packages/_distutils_hack \
           /usr/local/lib/python3*/ensurepip/_bundled
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY --from=build --chown=0:0 /src/app ./app
COPY --from=build --chown=0:0 /src/migrations ./migrations
COPY --from=build --chown=0:0 /src/alembic.ini ./
USER 10001:10001
EXPOSE 8000
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=4s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
# Migrations run inside the application's startup (with a verified pre-upgrade snapshot).
# A single worker is required: SQLite has one writer and the JWKS/metrics state is per process.
CMD ["python", "-m", "uvicorn", "app.main:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--no-server-header", "--no-access-log", "--timeout-graceful-shutdown", "15"]

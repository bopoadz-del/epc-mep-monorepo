# syntax=docker/dockerfile:1
#
# Build context: the WORKSPACE ROOT, so the image installs from the workspace lock.
#   docker build -f packages/bim-manager-agent/Dockerfile -t mep-judge .
# What enters the context is limited by Dockerfile.dockerignore beside this file.
FROM python:3.12-slim AS base

# No apt packages: the ifcopenshell, trimesh, manifold3d, rtree and scipy wheels
# carry their own native libraries, and the IFC meshing + clash path runs on the
# bare slim image (verified by running the mep-judge suite inside it).

# Optional CA bundle for builds behind a TLS-intercepting proxy:
#   docker build --secret id=ca_bundle,src=/path/ca.crt ...
# Without the secret (plain CI) the system trust store is used. The secret is only
# mounted for the RUN steps that download; it is never written into a layer.

# The uv that reads uv.lock. Pinned so a lock written by one uv is read by the same one.
ARG UV_VERSION=0.11.32
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -s /run/secrets/ca_bundle ]; then export PIP_CERT=/run/secrets/ca_bundle; fi; \
    pip install --no-cache-dir "uv==${UV_VERSION}"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH

WORKDIR /workspace

# Dependencies first, from the lock alone, so a code change does not reinstall
# them. uv needs every workspace member's pyproject to read the workspace; only
# mep-judge's dependencies are installed.
COPY pyproject.toml uv.lock ./
COPY packages/threadforge/pyproject.toml packages/threadforge/pyproject.toml
COPY libs/common/pyproject.toml libs/common/pyproject.toml
COPY packages/bim-manager-agent/pyproject.toml packages/bim-manager-agent/pyproject.toml
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -s /run/secrets/ca_bundle ]; then export SSL_CERT_FILE=/run/secrets/ca_bundle UV_NATIVE_TLS=1; fi; \
    uv sync --frozen --package mep-judge --no-dev --no-install-workspace

# The shared library, then the service itself. The workspace installs both in
# editable mode, so `app` is imported from this directory and finds vendor/,
# VENDOR.lock and ui/ beside it.
COPY libs/common/src libs/common/src
COPY packages/bim-manager-agent/app packages/bim-manager-agent/app
COPY packages/bim-manager-agent/vendor packages/bim-manager-agent/vendor
COPY packages/bim-manager-agent/migrations packages/bim-manager-agent/migrations
COPY packages/bim-manager-agent/scripts packages/bim-manager-agent/scripts
COPY packages/bim-manager-agent/ui packages/bim-manager-agent/ui
COPY packages/bim-manager-agent/alembic.ini packages/bim-manager-agent/VENDOR.lock packages/bim-manager-agent/
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -s /run/secrets/ca_bundle ]; then export SSL_CERT_FILE=/run/secrets/ca_bundle UV_NATIVE_TLS=1; fi; \
    uv sync --frozen --package mep-judge --no-dev

WORKDIR /workspace/packages/bim-manager-agent

# The pin is verified at build time. An image whose vendored kit does not match
# VENDOR.lock is an image nobody can say what judged their model.
RUN python scripts/vendor_kit.py --check

# The build sha is baked in so /health can report exactly what is deployed.
ARG BUILD_SHA=unknown
ENV MEPJ_BUILD_SHA=${BUILD_SHA}

# The service runs as "app"; the entry point gives it its data directories first.
COPY scripts/run_as_app.sh /usr/local/bin/run-as-app
RUN useradd --create-home --uid 10001 app
ENTRYPOINT ["run-as-app"]

ENV MEPJ_ARTIFACTS_DIR=/data/artifacts \
    MEPJ_UPLOAD_DIR=/data/uploads \
    MEPJ_DATABASE_DIR=/data/db \
    MEPJ_DATABASE_URL=sqlite+pysqlite:////data/db/mep_judge.db \
    DATA_DIRS="MEPJ_ARTIFACTS_DIR MEPJ_UPLOAD_DIR MEPJ_DATABASE_DIR"

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8000'), timeout=4)" || exit 1

# Migrations ship with the code and run on boot. A revision the code does not
# carry fails the deploy loudly instead of quietly serving the wrong schema.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]

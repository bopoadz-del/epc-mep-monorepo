# syntax=docker/dockerfile:1
#
# Build context: the WORKSPACE ROOT, so the image installs from the workspace lock
# and gets the shared eng-common library (libs/common) that threadforge depends on.
#   docker build -f packages/threadforge/Dockerfile -t threadforge .
# What enters the context is limited by Dockerfile.dockerignore beside this file.
# Pin: python:3.12-slim (bookworm). Digest recorded in CI buildx provenance.
FROM python:3.12-slim
LABEL org.opencontainers.image.source="threadforge" \
      threadforge.python_base="python:3.12-slim"

# No apt packages: every runtime dependency (ifcopenshell, lxml, psycopg[binary],
# reportlab, ...) installs from a manylinux wheel that carries its own libraries.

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

# The server's runtime install set: the HTTP API and its job store (server, which
# also carries the MCP server), and the exporters/validators its tools call (ifc,
# dxf, xsd, pdf; xlsx is in the core dependencies). No dev tooling.
ARG TF_EXTRAS="--extra server --extra ifc --extra dxf --extra xsd --extra pdf"

WORKDIR /workspace

# Dependencies first, from the lock alone, so a code change does not reinstall
# them. uv needs every workspace member's pyproject to read the workspace; only
# ThreadForge's dependencies are installed.
COPY pyproject.toml uv.lock ./
COPY packages/bim-manager-agent/pyproject.toml packages/bim-manager-agent/pyproject.toml
COPY libs/common/pyproject.toml libs/common/pyproject.toml
COPY packages/threadforge/pyproject.toml packages/threadforge/pyproject.toml
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -s /run/secrets/ca_bundle ]; then export SSL_CERT_FILE=/run/secrets/ca_bundle UV_NATIVE_TLS=1; fi; \
    uv sync --frozen --package threadforge --no-dev ${TF_EXTRAS} --no-install-workspace

# The package and the data it reads at runtime. The workspace installs it in
# editable mode, so threadforge._paths finds fixtures/, alembic/ and alembic.ini
# beside packages/threadforge/pyproject.toml (the source-checkout layout).
COPY libs/common/src libs/common/src
COPY packages/threadforge/README.md packages/threadforge/LICENSE packages/threadforge/
COPY packages/threadforge/src packages/threadforge/src
COPY packages/threadforge/fixtures packages/threadforge/fixtures
COPY packages/threadforge/alembic packages/threadforge/alembic
COPY packages/threadforge/alembic.ini packages/threadforge/openapi.json packages/threadforge/
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -s /run/secrets/ca_bundle ]; then export SSL_CERT_FILE=/run/secrets/ca_bundle UV_NATIVE_TLS=1; fi; \
    uv sync --frozen --package threadforge --no-dev ${TF_EXTRAS} \
 && python -c "import threadforge, threadforge.server, threadforge.mcp_server, eng_common; print(threadforge.__file__)"

WORKDIR /workspace/packages/threadforge

# The service runs as "app"; the entry point gives it its data directories first.
COPY scripts/run_as_app.sh /usr/local/bin/run-as-app
RUN useradd --create-home --uid 10001 app
ENTRYPOINT ["run-as-app"]

ENV TF_DATA=/data \
    DATA_DIRS=TF_DATA
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" || exit 1

CMD ["uvicorn", "threadforge.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

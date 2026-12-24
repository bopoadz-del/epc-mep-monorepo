# CI

One workflow, `.github/workflows/ci.yml`, runs on every pull request, on pushes to
`main` and on demand. A newer push to the same branch or pull request cancels the
run in flight. Every job has a timeout, reads the repository only
(`permissions: contents: read`), installs from `uv.lock` with `uv sync --frozen`
(uv 0.11.32, Python 3.12, uv cache keyed on `uv.lock`), and runs in parallel with
the others: no job waits on another.

| Job | Services | What must hold |
|---|---|---|
| `lint` | none | lock matches every pyproject; `ruff check .`; mypy over ThreadForge, eng-common and mep-judge; README reference tables (endpoints, CLI, MCP tools) match the code (`scripts/readme_reference.py --check`); no TODO/FIXME/NotImplementedError in first-party code; no secret pattern in tracked files |
| `test-common` | none | eng-common suite; workspace smoke test |
| `test-threadforge` | Postgres 16 | full suite against Postgres, in parallel (`-n auto`), no skipped test; committed `openapi.json` equals the live schema; mutation probes all killed; the golden baseline PCF still fails the contiguity reader |
| `test-mep-judge` | Postgres 16, Redis 7, Speckle server 2.25.4 | vendored kit matches `VENDOR.lock`; Alembic upgrade, downgrade, upgrade; public fixtures fetched and checked against the sha256 in `tests/fixtures/models/README.md`; full suite, no skipped test; coverage of `app/agents` and `app/monitors` at least 85 %; mutation probes all killed; committed `openapi.json` equals the live schema |
| `audit` | none | `scripts/audit.py` runs `pip-audit` (PyPI advisory service) over the locked set exported from `uv.lock`: no advisory, except one that has no fixed release yet and is assessed in that script; it fails again the day a fix is published |
| `build-images` | Postgres 16, Redis 7 | both images build from the repository root; ThreadForge's container answers `/health` 200 and `/tools` 401 without a token, 401 with a wrong one, 200 with the configured one; mep-judge's container runs its migrations on boot against Postgres and Redis, answers `/health` with status `ok`, database `ok`, the build sha and a pinned vendored kit |

## Run a job locally

From the repository root, after `uv sync --frozen`. Services as in
[DEPENDENCIES.md](../DEPENDENCIES.md): ThreadForge's Postgres on `localhost:5432`
(`tf`/`tf`/`threadforge`), mep-judge's on `localhost:5433` (`mepj`/`mepj`/`mepj`),
Redis on `localhost:6379`. The suites run separately, each from its own directory,
because both packages have top-level `tests` and `scripts` modules.

```sh
# lint
uv lock --check
uv run ruff check .
uv run mypy --config-file mypy.ini packages/threadforge/src libs/common/src packages/bim-manager-agent/app
uv run python scripts/readme_reference.py --check

# test-common
(cd libs/common && uv run pytest -q tests)
uv run pytest -q tests

# test-threadforge
export TF_POSTGRES_URL=postgresql+psycopg://tf:tf@localhost:5432/threadforge
cd packages/threadforge
uv run pytest -q -n auto
uv run python scripts/dump_openapi.py /tmp/oa.json && diff -u openapi.json /tmp/oa.json
uv run python scripts/mutation_probes.py
cd ../..

# test-mep-judge (alembic downgrade empties the database: use a scratch one)
export PYTHONPATH=. MEPJ_DATABASE_URL=postgresql+psycopg://mepj:mepj@localhost:5433/mepj MEPJ_REDIS_URL=redis://localhost:6379
cd packages/bim-manager-agent
uv run python scripts/vendor_kit.py --check
uv run alembic upgrade head && uv run alembic downgrade base && uv run alembic upgrade head
bash scripts/fetch_fixtures.sh
docker compose -f docker-compose.speckle.yml up -d --wait
export MEPJ_TEST_SPECKLE_HOST=http://127.0.0.1:3000
uv run pytest tests -q -n auto --cov=app --cov=app/agents --cov=app/monitors --cov-branch --cov-report=xml
uv run python scripts/check_coverage.py --min 85 app/agents app/monitors
uv run python scripts/mutation_probes.py
uv run python scripts/dump_openapi.py /tmp/oa.json && diff -u openapi.json /tmp/oa.json
cd ../..

# audit
uv run python scripts/audit.py

# build-images
docker build -f packages/threadforge/Dockerfile -t threadforge:ci .
docker build -f packages/bim-manager-agent/Dockerfile --build-arg BUILD_SHA="$(git rev-parse HEAD)" -t mep-judge:ci .
docker run -d --name threadforge-ci -p 127.0.0.1:8000:8000 -e TF_API_TOKENS=engineer:local-token:write threadforge:ci
curl -s localhost:8000/health
curl -s -o /dev/null -w '%{http_code}\n' localhost:8000/tools                                       # 401
curl -s -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer local-token' localhost:8000/tools # 200
docker run -d --name mep-judge-ci --network host -e PORT=8001 \
  -e MEPJ_DATABASE_URL=postgresql+psycopg://mepj:mepj@localhost:5433/mepj \
  -e MEPJ_REDIS_URL=redis://localhost:6379 -e MEPJ_BOOTSTRAP_API_KEY=local-key mep-judge:ci
curl -s localhost:8001/health
docker rm -f threadforge-ci mep-judge-ci
```

Behind a TLS-intercepting proxy, add `--network host --secret id=ca_bundle,src=/path/to/ca.crt`
to `docker build`; the Dockerfiles read that secret only when it is given.

## Known gaps

- `Infra-Plumbing.ifc`, the second public model `scripts/fetch_fixtures.sh` asks
  for, answers HTTP 404 upstream. No test uses it; the job says so in a warning and
  fails if a test ever starts to depend on it. `scripts/acceptance.py` A13 of
  mep-judge needs it and is not run in CI.
- ThreadForge's `scripts/acceptance.py` is not a CI job. A01–A26 and A29 pass
  locally; A27, A28, A30, B01–B04 and B40 need a pushed repository (Actions run
  history for `HEAD^`, a committed `artifacts/ci/docker_health.json` naming
  `HEAD^`, the `v1.0.1`/`v2.0.0` tags on `origin`, GHCR images and a GitHub
  Release) and cannot be green in a run of this workflow.
- The audit queries the PyPI advisory service only; OSV is not queried.

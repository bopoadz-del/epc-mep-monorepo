# EPC / MEP monorepo

One [uv](https://docs.astral.sh/uv/) workspace holding two engineering services, for piping design
data and for MEP clash resolution, and the small library they share:

- **ThreadForge** (`packages/threadforge`): turns a P&ID (DEXPI/Proteus-shaped XML) into a topology
  graph, pipe routes, a clash check, PCF/ISO/GA/IFC/DXF exports, AWP work packages and a 4D
  schedule. Driven from a CLI, an HTTP API and an MCP stdio server.
- **mep-judge** (`packages/bim-manager-agent`): takes an IFC model, finds clashes and clearance
  violations, proposes moves that cite a clause, checks each proposal with three monitors and
  gives a reviewer a change set (JSON + BCF). HTTP API, background worker and a review UI.
- **eng-common** (`libs/common`): the engineering code both services perform the same way (file
  hashing, opening IFC and world bounding boxes, refused proprietary CAD formats, pipe sizes).
  See [MIGRATION.md](MIGRATION.md).

| Path | Distribution | Import name |
| --- | --- | --- |
| `packages/threadforge/` | `threadforge` | `threadforge` (src layout) |
| `packages/bim-manager-agent/` | `mep-judge` | `app`, `vendor` |
| `libs/common/` | `eng-common` | `eng_common` (src layout) |

The two services stay separately deployable: each has its own Dockerfile, its own Render
blueprint, its own database and its own test suite. They share only `eng_common` and the one
lock file (`uv.lock`), so both always run against the same resolved library versions
(see [DEPENDENCIES.md](DEPENDENCIES.md)). Neither service calls the other.

ThreadForge and mep-judge were two separate repositories, ThreadForge and bim-manager-agent, until
24 December 2026. This repository replaces both. What moved into the shared library is in
[MIGRATION.md](MIGRATION.md).

What only the owner can do (choose a licence, provision Render,
Postgres, Redis and Speckle, add secrets) is in [HANDOFF.md](HANDOFF.md).

## Status

**Working in CI, not deployed, with known limits in the output.** Checked on 1 January 2027 at commit
`aa3808a`.

- **CI**: all six jobs passed on `main` at that commit. They ran the three package test suites and the
  workspace tests with no failures. The two service suites also fail the run if any test is skipped.
- **Deployment**: none. Both services have a Render blueprint, but [HANDOFF.md](HANDOFF.md) records
  that nothing is deployed, and this repository names no live address. CI builds both images and
  publishes neither.
- **Release**: no tags and no GitHub releases at that commit.
- **Last activity**: 26 December 2026. mep-judge now judges accepted moves together, and ThreadForge
  runs pipes squarely to every nozzle and writes the true bend angle.

### What works

Covered by the test suites that CI runs:

- ThreadForge: reading DEXPI/Proteus P&ID files, the topology graph, routing and clash checks,
  PCF/isometric/IFC/DXF/PDF/XLSX/MTO/weld and schedule exports, work packages, test packs, maturity
  gates, the HTTP API with keys and roles, and the MCP server.
- mep-judge: IFC upload (inline or through the worker), clash detection, zoning, proposed moves,
  the three monitors, review decisions, change set and BCF, version diff, the rule approval flow,
  and the local and Speckle model stores. Accepted moves are judged on top of each other. A move that
  a reviewer edits or rejects is taken back, and the accepted moves it could affect are judged again.
- Both images build, start and answer `/health` in the `build-images` job. The ThreadForge container
  also refuses `/tools` without the right token.
- `scripts/mutation_probes.py` in each package breaks the code on purpose and checks that the tests
  notice. CI requires every probe to be caught.

### Known faults and limits

Do not apply either service's output to real work without an engineer checking it.

mep-judge:

- A zone is approved on its own, and its moves may depend on moves in a neighbouring zone that nobody
  has approved yet. If that zone is rejected later, merged moves that no longer hold are
  reported, not undone: their entries in the change set say `no_longer_holds`.
- The change set also lists clashes without an accepted move. Their `verification` is `none`. Read
  that field on each entry before applying a move.
- No clearance rule has fired on a real building model yet. Both public models used here lack the
  systems the rules name. The figures transcribed from public standards are marked as unverified
  in `packages/bim-manager-agent/app/rules/public_seed_rules.json`; no engineer has checked them.
- Reading rules from a specification has never been run against the real language model, only in
  tests. The Speckle store has been run against a self-hosted server only.
- The compose `worker` container can show as `unhealthy` while it works: it inherits a health check
  meant for the API.
- When the vendored clash kit looks for a free place for a move, it skips any neighbour whose check
  raises an error, without reporting it.

ThreadForge:

- When the router finds no clear path for a line, it draws a plain right-angled route that is not kept
  clear of equipment or other lines. The route is marked `manhattan_fallback`.
- Where there is no room for a long-radius elbow, the PCF has a tighter one, and its header says how
  many. A designer has to look at those corners.
- Isometrics and plot plans are marked "heuristic, not for construction". The PCF is not certified by
  Autodesk ISOGEN. A line with an end that has no coordinates in the P&ID gets an
  invented end. It is marked as such and left out of the clash check.
- It has no 3D viewer or Gantt screen, and reads no RVT, NWD, NWC, DWG or DGN files
  ([WALLS.md](packages/threadforge/WALLS.md)).
- `scripts/acceptance.py` is not a CI job. Some of its checks need tags, a published image and a
  GitHub release that do not exist in this repository ([HANDOFF.md](HANDOFF.md)).

## Layout

```
.
├── pyproject.toml           workspace root (virtual project: all three members + dev tools)
├── uv.lock                  the one lock for every member
├── ruff.toml  mypy.ini      lint and type-check settings for the whole workspace
├── DEPENDENCIES.md          system prerequisites, install sets, version decisions, audit
├── MIGRATION.md             what moved into eng_common and why
├── HANDOFF.md               steps only the owner can take
├── docs/CI.md               what each CI job checks and how to run it locally
├── scripts/
│   ├── readme_reference.py  regenerates and checks the reference tables in this README
│   ├── audit.py             dependency audit of the locked set (pip-audit)
│   ├── mutation.py          the mutation probe runner both packages use
│   └── run_as_app.sh        entry point of both images
├── tests/                   workspace smoke test and the tests of scripts/audit.py
├── libs/
│   └── common/              eng-common: src/eng_common/, tests/
└── packages/
    ├── threadforge/         ThreadForge: src/threadforge/, tests/, fixtures/, alembic/, scripts/,
    │                        agent/, docs/, openapi.json, Dockerfile, docker-compose.yml,
    │                        render.yaml, .env.example, LICENSE (MIT)
    └── bim-manager-agent/   mep-judge: app/, vendor/ (pinned kit, VENDOR.lock), migrations/,
                             ui/static/, tests/, scripts/, docs/, openapi.json, Dockerfile,
                             docker-compose.yml, render.yaml, .env.example
```

Each package keeps its own README with the product detail:
[packages/threadforge/README.md](packages/threadforge/README.md) and
[packages/bim-manager-agent/README.md](packages/bim-manager-agent/README.md).

## Requirements

- uv 0.11.32 (the version that wrote `uv.lock`; both Dockerfiles pin it).
- Python 3.12. uv installs it: `uv python install 3.12`.
- Docker, for the local PostgreSQL and Redis containers below and for the images.
- `git` (mep-judge's vendor-sync test drives it).
- No system (apt) packages: every native library comes inside a wheel.

## Install

```sh
git clone https://github.com/bopoadz-del/epc-mep-monorepo.git
cd epc-mep-monorepo
uv python install 3.12
uv sync --frozen --all-packages --all-extras
```

This creates `.venv/` with all three members installed editable, every optional extra and the
dev tools (pytest, ruff, mypy, pip-audit). `--frozen` installs exactly what `uv.lock` records;
`uv lock --check` confirms the lock still matches every `pyproject.toml`.

## Local services

| Who needs it | Service | Address used below |
| --- | --- | --- |
| ThreadForge test suite (registry tests) | PostgreSQL, user `tf`, password `tf`, database `threadforge` | `localhost:5432` |
| mep-judge API and worker, when not on SQLite | PostgreSQL, user `mepj`, password `mepj`, database `mepj` | `localhost:5433` |
| mep-judge worker, and the API for background uploads | Redis | `localhost:6379` |

One container each:

```sh
docker run -d --name tf-postgres   -e POSTGRES_USER=tf   -e POSTGRES_PASSWORD=tf   -e POSTGRES_DB=threadforge -p 5432:5432 postgres:16-alpine
docker run -d --name mepj-postgres -e POSTGRES_USER=mepj -e POSTGRES_PASSWORD=mepj -e POSTGRES_DB=mepj        -p 5433:5432 postgres:16-alpine
docker run -d --name mepj-redis    -p 6379:6379 redis:7-alpine
```

The mep-judge test suite needs no PostgreSQL: every test builds its own SQLite database. The
tests of the job queue and of the worker's events use the Redis at `MEPJ_REDIS_URL` (default
`redis://localhost:6379`), under a prefix of their own, and skip when none answers. ThreadForge's
registry test needs a PostgreSQL URL in `TF_POSTGRES_URL`; without one it tries to start a
throw-away PostgreSQL from local `initdb`/`pg_ctl` binaries, so point it at the container.

## Environment files

Each service has its own example file. Copy it and put in your own values; `.env` is ignored by
git everywhere in the repository.

```sh
cp packages/threadforge/.env.example       packages/threadforge/.env
cp packages/bim-manager-agent/.env.example packages/bim-manager-agent/.env
```

- **ThreadForge** reads process environment variables only, not the file. Load it into the shell
  from the package directory with `set -a; . ./.env; set +a` (its `docker-compose.yml` reads it
  by itself). Set `TF_API_TOKENS` to your own `role:token:access` pairs before starting the API.
- **mep-judge** reads `.env` from the directory it is started in, so start it from
  `packages/bim-manager-agent`. Replace `MEPJ_BOOTSTRAP_API_KEY=change-me` with your own value.

The variables the services, their tests and maintainer scripts read:

| Service | Variable | Meaning |
| --- | --- | --- |
| ThreadForge | `TF_API_TOKENS` | `role:token:access,...`; roles `engineer`, `reviewer`, `admin`; access `write`, `read`, `admin`. With no key configured every route except `/health` answers 401. Keys are stored as salted hashes in the registry on first start. |
| ThreadForge | `TF_ALLOW_ANONYMOUS_WRITE` | `1` lets requests without a token act as `engineer` while no key is configured. Local development only. |
| ThreadForge | `TF_DATA` | data directory for the SQLite registry and run data (image: `/data`). |
| ThreadForge | `TF_DATABASE_URL` (or `DATABASE_URL`) | registry database URL; unset means SQLite under `TF_DATA`. |
| ThreadForge | `TF_POSTGRES_URL` | tests only: PostgreSQL for the registry tests. |
| ThreadForge | `TF_PGPORT` | tests only: port of the throw-away PostgreSQL used when no URL is set. |
| mep-judge | `MEPJ_DATABASE_URL` | SQLAlchemy URL (PostgreSQL, or SQLite for a quick start). |
| mep-judge | `MEPJ_REDIS_URL` | Redis for background uploads: the arq job queue and the worker's progress events. The API starts and serves without it. |
| mep-judge | `MEPJ_REDIS_PREFIX` | names the job queue and the event channel (default `mepj`); give each installation sharing one Redis its own. |
| mep-judge | `MEPJ_BOOTSTRAP_API_KEY` | operator key that creates the first project and issues real keys. |
| mep-judge | `MEPJ_ARTIFACTS_DIR`, `MEPJ_UPLOAD_DIR` | where review packages, the mesh cache and uploads are written. |
| mep-judge | `MEPJ_BUILD_SHA` | build identity reported at `/health`. |
| mep-judge | `MEPJ_MAX_ELEMENTS_PER_ZONE`, `MEPJ_GRID_FALLBACK_M`, `MEPJ_ZONE_BUFFER_M` | zoning. |
| mep-judge | `MEPJ_MAX_ATTEMPTS_PER_CLASH`, `MEPJ_WORKER_CONCURRENCY` | resolver. |
| mep-judge | `MEPJ_SPECKLE_HOST`, `MEPJ_SPECKLE_TOKEN` | Keep accepted moves on a Speckle server, one private project per run. Without a token, or when the server does not answer, a new run uses the local store and `/health` says why. |
| mep-judge | `ANTHROPIC_API_KEY` | only for `POST /projects/{project_id}/rules/extract`, which reads clearance rules out of a specification with a language model; without it that route answers 503 and everything else works. Never used by clash or merge decisions. Each extraction is a paid call. |
| mep-judge | `MEPJ_LLM_MODEL` | model id for that call (default `claude-sonnet-5`). |
| mep-judge | `MEPJ_MAX_SPEC_BYTES`, `MEPJ_MAX_SPEC_CHARS` | largest specification accepted: file size (default 20 MB) and characters of text (default 400000, sent to the model in parts of 12000). |
| mep-judge | `PORT` | API port in the image and in `scripts/run_service.py` (default 8000). |
| mep-judge | `MEPJ_TEST_SPECKLE_HOST` | tests only: Speckle server for the model store tests; without it they skip. |
| mep-judge | `KIT_UPSTREAM_REPO` | maintainer task only: upstream git URL for `scripts/vendor_kit.py --sync`. |

## Run ThreadForge

From `packages/threadforge`, after loading its `.env`:

```sh
cd packages/threadforge
set -a; . ./.env; set +a
```

**CLI** (no token needed; works on the bundled fixtures):

```sh
uv run threadforge --help
uv run threadforge demo                  # full demo sequence, writes under output/
uv run threadforge ingest && uv run threadforge query --summary
```

**HTTP API** (needs `TF_API_TOKENS`):

```sh
uv run uvicorn threadforge.server:create_app --factory --host 127.0.0.1 --port 8000
curl -s localhost:8000/health
curl -s localhost:8000/tools -H "Authorization: Bearer <your engineer token>"
```

**MCP stdio server**: line-delimited JSON-RPC 2.0 on stdin/stdout. It implements the MCP lifecycle:
`initialize` (echoes the client's `protocolVersion` when it is one of `2024-11-05`, `2025-03-26`,
`2025-06-18`, otherwise answers with `2025-06-18`; advertises the `tools` and `resources` capabilities and
`serverInfo` name `threadforge` with the package version), the `notifications/initialized` notification
and `ping`. Then `tools/list`, `tools/call`, `resources/list` and `resources/read` (resources are
`threadforge://job/{id}/{kind}`). Messages without an `id` are notifications and get no reply.

Results use the MCP 2025-06-18 shapes (the older revisions ignore the extra fields):

- `tools/list`: each tool has `name`, `description` and an `inputSchema` JSON Schema built from the
  tool function's signature (required parameters, types, defaults); `tools/call` validates against it.
- `tools/call`: `{"content": [{"type": "text", "text": "<tool output as JSON>"}], "structuredContent":
  {...}, "isError": false}`. Invalid arguments or a tool that raises give `"isError": true` with the
  message as text content. An unknown tool or malformed params is a JSON-RPC error `-32602`.
- `resources/list`: `{"resources": [{"uri", "name", "mimeType"}]}`; `params.job_id` narrows to one job.
- `resources/read`: `{"contents": [{"uri", "mimeType", "text"}]}` for JSON manifests and
  `{"uri", "mimeType", "blob": "<base64>"}` for single files; each item's `_meta` holds `sha256` and
  `size` of the bytes (the same sha256 as the HTTP `X-Content-SHA256` header). An unknown resource
  is `-32002`, a URI that is not `threadforge://job/{id}/{kind}` is `-32602`.

```sh
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"sh","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | uv run threadforge-mcp
# the same server: uv run python -m threadforge.mcp_server
```

The CLI, the MCP server and the agent REPL (`uv run python agent/run_repl.py agent/demo_turns.jsonl`)
call the Python tools directly and need no token.

## Run mep-judge

From `packages/bim-manager-agent`, which holds its `.env`:

```sh
cd packages/bim-manager-agent
uv run alembic upgrade head                                  # migrations (version table mepj_alembic_version)
uv run uvicorn app.main:app --host 127.0.0.1 --port 8001     # API
uv run arq app.worker.tasks.WorkerSettings                   # worker, in a second shell (needs Redis)
curl -s localhost:8001/health
```

- **UI**: `http://localhost:8001/ui/`. Paste an API key and a model version id, pick a zone, read
  the monitor verdicts, approve or reject.
- **Keys**: `X-API-Key: <MEPJ_BOOTSTRAP_API_KEY>` creates a project (`POST /projects`) and issues
  per-project keys (`POST /projects/{project_id}/keys`).
- **Uploads**: `POST /projects/{project_id}/models` runs the pipeline inside the request and answers
  201 with the result. With the form field `background=true` it stores and checks the file, queues
  the job `ingest_and_resolve` and answers 202; the worker runs the same pipeline, and
  `GET /models/{version_id}` shows `waiting`, `ingesting` and then `reviewed` or `failed`. Without
  Redis a background upload is refused with 503 and nothing is kept.
- **API and worker in one service**: `uv run python scripts/run_service.py` migrates, starts both and
  ends as soon as either ends. The Render blueprint uses it, because the two must share a disk.
- **Project rules**: `POST /projects/{project_id}/rules/extract` reads clearance requirements out of
  a specification (.pdf with text, .txt, .md) as candidates; a person approves each one with
  `POST /projects/{project_id}/rules/{candidate_id}/decision`, and the next model upload is judged
  with the approved ones. Extraction needs `ANTHROPIC_API_KEY`. See the package README.
- **Docker Compose** with Postgres, Redis, API and worker: `docker compose up --build` in the same
  directory. `docker-compose.speckle.yml` there runs a Speckle server for development, and
  `uv run python scripts/speckle_dev_token.py` makes a token on it.

## Tests

Run each suite from its own directory; the environment from `uv sync` serves all of them.

```sh
# workspace smoke test (repository root)
uv run pytest -q

# shared library
cd libs/common && uv run pytest -q

# ThreadForge (needs the tf PostgreSQL)
cd packages/threadforge
TF_POSTGRES_URL=postgresql+psycopg://tf:tf@localhost:5432/threadforge uv run pytest -q

# mep-judge (per-test SQLite; the queue and event tests need Redis, those of the Speckle
# store a Speckle server, and skip without them)
cd packages/bim-manager-agent
docker compose -f docker-compose.speckle.yml up -d --wait
MEPJ_TEST_SPECKLE_HOST=http://127.0.0.1:3000 uv run pytest -q -n auto
```

mep-judge's large public IFC models are not committed. `scripts/fetch_fixtures.sh` downloads
`schependomlaan_design.ifc` (47 MB). The second one it asks for, `Infra-Plumbing.ifc`, now answers
404 upstream; no test uses it. The test that needs the 47 MB model skips while the file is absent;
it is marked `slow`, so `uv run pytest -q -m "not slow"` deselects it.

Lint and type-check from the repository root:

```sh
uv run ruff check .
uv run mypy libs/common/src packages/threadforge/src packages/bim-manager-agent/app
```

Further gates live in each package: ThreadForge's `make gate` (ruff, mypy, pytest, OpenAPI diff,
mutation probes) and `scripts/acceptance.py`; mep-judge's `scripts/mutation_probes.py`,
`scripts/check_coverage.py` and `scripts/vendor_kit.py --check`. See the package READMEs.

## Continuous integration

One workflow, `.github/workflows/ci.yml`, with the jobs `lint`, `test-common`,
`test-threadforge`, `test-mep-judge`, `audit` and `build-images`. What each checks and how to
run it locally: [docs/CI.md](docs/CI.md).

## Docker images

Both images build from the repository root, so both install from the one lock:

```sh
docker build -f packages/threadforge/Dockerfile       -t threadforge .
docker build -f packages/bim-manager-agent/Dockerfile -t mep-judge .
```

Each has a `HEALTHCHECK` on `/health` and runs its service as the unprivileged user `app`
(`scripts/run_as_app.sh`). Behind a TLS-intercepting proxy, pass its CA certificate
as the optional BuildKit secret `ca_bundle` (`--secret id=ca_bundle,src=/path/to/ca.crt`);
without it the system trust store is used. Render blueprints: `packages/threadforge/render.yaml`
and `packages/bim-manager-agent/render.yaml`.

## Reference

The tables below are generated from the code and the committed `openapi.json` files. After an
API, CLI or tool change, regenerate and check them:

```sh
uv run python scripts/readme_reference.py --write
uv run python scripts/readme_reference.py --check
```

### ThreadForge HTTP endpoints (`packages/threadforge/openapi.json`)

Every route except `GET /health` needs `Authorization: Bearer <token>`.

<!-- generated:threadforge-endpoints -->
| Method | Path | Summary |
| --- | --- | --- |
| `GET` | `/health` | Health |
| `POST` | `/jobs` | Create Job |
| `GET` | `/jobs/{job_id}` | Get Job Http |
| `GET` | `/jobs/{job_id}/artefacts/{kind}` | Get Artefact |
| `GET` | `/jobs/{job_id}/events` | Job Events Sse |
| `GET` | `/tools` | Tools |
| `POST` | `/tools/{name}` | Call Tool |
| `POST` | `/upload` | Upload Xml |
<!-- /generated:threadforge-endpoints -->

### mep-judge HTTP endpoints (`packages/bim-manager-agent/openapi.json`)

Every route except `GET /health` needs `X-API-Key: <key>`. The review UI is a static mount at
`/ui/` and is not part of the OpenAPI schema.

<!-- generated:mep-judge-endpoints -->
| Method | Path | Summary |
| --- | --- | --- |
| `GET` | `/events/{topic}` | Event Stream |
| `GET` | `/health` | Health |
| `GET` | `/models/{version_id}` | Get Model |
| `GET` | `/models/{version_id}/diff/{previous_id}` | Diff Models |
| `GET` | `/models/{version_id}/zones` | List Zones |
| `POST` | `/projects` | Create Project |
| `POST` | `/projects/{project_id}/keys` | Create Key |
| `POST` | `/projects/{project_id}/models` | Upload Model |
| `GET` | `/projects/{project_id}/rules` | List Rules |
| `POST` | `/projects/{project_id}/rules/extract` | Extract Rules |
| `POST` | `/projects/{project_id}/rules/{candidate_id}/decision` | Decide Rule |
| `GET` | `/zones/{zone_id}/bcf.zip` | Get Bcf |
| `GET` | `/zones/{zone_id}/change_set.json` | Get Change Set |
| `GET` | `/zones/{zone_id}/clashes` | List Clashes |
| `GET` | `/zones/{zone_id}/proposals` | List Proposals |
| `POST` | `/zones/{zone_id}/review` | Review Zone |
<!-- /generated:mep-judge-endpoints -->

### ThreadForge CLI subcommands (`threadforge --help`)

<!-- generated:threadforge-cli -->
| Command | Purpose |
| --- | --- |
| `threadforge ingest` | Ingest DEXPI/Proteus XML |
| `threadforge query` | Query topology graph |
| `threadforge revise` | Revise a tag or line |
| `threadforge cascade` | Re-run dirty generators |
| `threadforge test-packs` | Build test packs |
| `threadforge work-packages` | Build work packages |
| `threadforge schedule` | Attach schedule JSON/CSV |
| `threadforge look-ahead` | Look-ahead window |
| `threadforge co-activity` | Co-activity check |
| `threadforge maturity` | Maturity gate check |
| `threadforge pipeline` | Run pipeline stage(s) |
| `threadforge export` | Write IFC, DXF, PDF, XLSX, MTO, weld/NDT and schedule |
| `threadforge demo` | Run full demo sequence |
| `threadforge tools` | List agent tools |
<!-- /generated:threadforge-cli -->

### ThreadForge MCP tools (`threadforge-mcp`, `tools/list`)

<!-- generated:threadforge-mcp-tools -->
| Tool | Description |
| --- | --- |
| `attach_obstacles` | Load existing steel and equipment from an IFC file, and route every line again to clear them. |
| `attach_schedule` | Import schedule JSON/CSV and attach dates to work packages. |
| `build_test_packs` | Build test packs from system boundary tags. |
| `build_work_packages` | Build CWP/IWP work packages from design volumes + tags. |
| `cascade_rerun` | Re-run generators for artefacts dirtied by the last change. |
| `clash_check` | Run capsule clash detection; write output/clash/clash_report.json. |
| `co_activity_check` | Flag work packages that overlap in time and share a design volume. |
| `dexpi_coverage` | Report supported DEXPI-shaped elements vs known gaps (WALL). |
| `export_artefacts` | Write PCF, ISO, GA, routes, quantities under output/. |
| `export_documents` | Write IFC, DXF, PDF, XLSX, MTO, weld/NDT and schedule (XER + MS Project) files; all of them by default. |
| `ingest_dexpi` | Parse Proteus/DEXPI-shaped XML (or default fixture) into the topology graph. |
| `look_ahead` | List WPs/activities in the look-ahead window (by discipline, or only the released IWPs; optional CSV). |
| `maturity_check` | Refuse IFC-grade export when current maturity is below the gate. |
| `query_graph` | Query tags, lines, neighbors, volumes, or full summary. |
| `release_iwps` | Record what is ready per IWP (materials_on_site, drawings_ifc, scaffold, permit) and list the released ones. |
| `revise_pid` | Revise a tag or pipeline; records change and marks dirty artefacts. |
| `run_pipeline_stage` | Run one (or all) Pid-to-3d pipeline stages. |
<!-- /generated:threadforge-mcp-tools -->

## Licence

ThreadForge is MIT-licensed (`packages/threadforge/LICENSE`). mep-judge carries no licence and
the repository root has none; that decision is the owner's (see [HANDOFF.md](HANDOFF.md)).

# Dependencies

One uv workspace, one lock (`uv.lock`), one resolved version of every library.
Members: `packages/threadforge` (dist `threadforge`), `packages/bim-manager-agent`
(dist `mep-judge`), `libs/common` (dist `eng-common`). The root is a virtual
project that installs all three plus the `dev` group.

```sh
uv lock --check                     # the lock matches every pyproject
uv sync --all-extras --python 3.12  # full development environment in .venv
```

## System prerequisites

- Python 3.12 (every member declares `requires-python = ">=3.12"`).
- uv 0.11.32 — the version the lock was written with; both Dockerfiles pin it
  (`ARG UV_VERSION=0.11.32`).
- No system (apt) packages. Both images are `python:3.12-slim` with nothing added:
  ifcopenshell, trimesh, manifold3d, rtree, scipy, lxml, psycopg[binary] and
  reportlab install from wheels that carry their own native libraries. Checked by
  running `ldd` over every shared object in the mep-judge image (none missing) and
  by running both test suites inside the images.
- `git` on the machine that runs mep-judge's `tests/unit/test_vendor_sync.py`
  (it drives `scripts/vendor_kit.py sync`, a maintainer task). The service image
  does not contain git and does not need it.
- Docker with BuildKit for the images. Both build from the repository root:

  ```sh
  docker build -f packages/threadforge/Dockerfile -t threadforge .
  docker build -f packages/bim-manager-agent/Dockerfile -t mep-judge .
  ```

  Behind a TLS-intercepting proxy, pass its CA as an optional BuildKit secret
  (`--secret id=ca_bundle,src=/path/to/ca.crt`); it is used only by the download
  steps and is not stored in the image. Without the secret the system trust store
  is used.

## Services the tests need

| Suite | Variables | Example |
|---|---|---|
| ThreadForge | `TF_POSTGRES_URL` | `postgresql+psycopg://tf:tf@localhost:5432/threadforge` |
| mep-judge | `MEPJ_DATABASE_URL`, `MEPJ_REDIS_URL` | `postgresql+psycopg://mepj:mepj@localhost:5433/mepj`, `redis://localhost:6379` |

```sh
TF_POSTGRES_URL=postgresql+psycopg://tf:tf@localhost:5432/threadforge \
  uv run pytest -q packages/threadforge/tests
MEPJ_DATABASE_URL=postgresql+psycopg://mepj:mepj@localhost:5433/mepj \
MEPJ_REDIS_URL=redis://localhost:6379 \
  uv run pytest -q packages/bim-manager-agent/tests
```

Running the images: mep-judge needs `MEPJ_DATABASE_URL` (a SQLite URL such as
`sqlite+pysqlite:////tmp/mepj.db` is enough to boot) and `MEPJ_BOOTSTRAP_API_KEY`;
ThreadForge needs `TF_API_TOKENS` (`role:token:scope,...`, no default is shipped).

## Install sets

| Member | Install | Provides |
|---|---|---|
| threadforge | core | pydantic, openpyxl, defusedxml: graph, ingest, routing, PCF/ISO/CSV/XLSX export, CLI |
| threadforge | `[server]` | HTTP API (`threadforge.server`) and its job store: fastapi, uvicorn, sqlalchemy, alembic, psycopg |
| threadforge | `[db]` | the job store alone (`threadforge.persist`) |
| threadforge | `[mcp]` | MCP stdio server (`threadforge-mcp`, `python -m threadforge.mcp_server`); same as `[server]` |
| threadforge | `[ifc]` `[dxf]` `[xsd]` `[pdf]` `[xlsx]` | exporters/validators: ifcopenshell, ezdxf, lxml + xmlschema, reportlab + pypdf, openpyxl |
| threadforge | `[dev]` | pytest, hypothesis, httpx, ruff, mypy, coverage, pip-audit, bandit, cyclonedx-bom, pyyaml (`scripts/acceptance.py` reads the CI job names from `.github/workflows/ci.yml`) |
| threadforge | `[all]` | everything above |
| mep-judge | core | the whole service, including `anthropic` (imported by `app/llm/client.py`) |
| mep-judge | `[dev]` | pytest, pytest-asyncio, pytest-cov, httpx, ruff, mypy, types-PyYAML, quickjs, reportlab |
| eng-common | core | no third-party dependencies |

Every module of each package imports under its install set: all 41 `threadforge`
modules with `[server]` (or `[mcp]`); the 38 that need no database with core alone
(`persist`, `server` and `mcp_server` then raise an ImportError naming the extra);
every `app` and `vendor` module of mep-judge with its core dependencies;
`eng_common` with none. `deptry` reports no missing or transitive-only imports in
any member.

The ThreadForge image installs `[server,ifc,dxf,xsd,pdf]` (xlsx is core, `[db]`
and `[mcp]` are inside `[server]`), no dev tooling. The mep-judge image installs
its core dependencies, no dev tooling.

## Version-constraint decisions

| Library | Constraint | Where | Why |
|---|---|---|---|
| ifcopenshell | `==0.9.0.post1` (was `==0.8.5`) | mep-judge | one exact build judges the geometry. 0.8.5 ended the whole process on some cut-off IFC files; 0.9.0.post1 does not. The full suite, the 47 MB public model included, gives the same results on both |
| ifcopenshell | `>=0.9.0.post1` (was `>=0.8.1`) | threadforge `[ifc]`, eng-common `[ifc]` | the version this workspace locks and tests; a lower floor would advertise an untested range |
| fastapi | `>=0.115` (was `>=0.110`) | threadforge `[server]` | one range in both members (mep-judge's floor) |
| uvicorn | `>=0.32` (was `>=0.27`) | threadforge `[server]` | same |
| sqlalchemy | `>=2.0.36` (was `>=2.0`) | threadforge `[server]`, `[db]` | same |
| alembic | `>=1.14` (was `>=1.13`) | threadforge `[server]`, `[db]` | same |
| psycopg[binary] | `>=3.2` (was `>=3.1`) | threadforge `[server]`, `[db]` | same |
| pydantic | `>=2.9` (was `>=2.0`) | threadforge core | same |
| anthropic | `>=2.20` (was `>=0.40`) | mep-judge core | imported by `app/llm/client.py`; the version this workspace locks and tests. The call uses structured outputs, which old releases do not have |
| pypdf | `>=7.3` (new) | mep-judge core | reads the text of a specification uploaded as PDF (`app/specification.py`); already in the lock through threadforge `[pdf]` |
| reportlab | `>=4.0` (new) | mep-judge `[dev]` | writes the PDFs the specification tests read; already in the lock |
| (new) `[mcp]` extra | `threadforge[server]` | threadforge | the MCP server imports `persist` (sqlalchemy) and reads the database URL from `server` (fastapi); it had no extra and no console script |
| pyyaml | `>=6.0` (new) | threadforge `[dev]` | `scripts/acceptance.py` (A28/B02) parses `.github/workflows/ci.yml`; already in the lock through mep-judge and bandit, so the lock gained no distribution |

Resolved by the lock (one version each): fastapi 0.167.0, starlette 1.10.0,
pydantic 2.14.4, sqlalchemy 2.1.10, alembic 1.20.1, psycopg 3.3.10,
uvicorn 0.56.0, ifcopenshell 0.9.0.post1, numpy 2.5.5, anthropic 2.20.0.

fastapi 0.167 adds `"format": "binary"` to the two upload fields of mep-judge's
OpenAPI schema; `packages/bim-manager-agent/openapi.json` is regenerated from it.
ThreadForge's committed `openapi.json` is unchanged under the same version.

## Security audit

```sh
uv run python scripts/audit.py
```

It exports the whole locked set and runs `pip-audit` over it (PyPI advisory
service; OSV is not queried). Any advisory fails, unless no fixed release exists
and `scripts/audit.py` records why the workspace is not exposed. Such an entry
stops counting the day a fix is published.

One entry today: CVE-2026-137940 in pillow 13.0.0 (the newest release), a crash
in `ImageMath` on a crafted 32-bit image. pillow is here because reportlab, the
PDF writer, imports it. No code in the workspace calls `ImageMath` or opens an
uploaded image.

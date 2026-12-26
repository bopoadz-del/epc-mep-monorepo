# Changelog

## Unreleased (monorepo import)

- New tools `export_documents`, `release_iwps` and `attach_obstacles`, the `threadforge export` command and the
  `documents` field of a job: the IFC, DXF, PDF, XLSX, MTO, weld/NDT and schedule exporters, the IWP release and the
  IFC obstacles could only be reached from Python code before. `POST /upload` also takes an IFC file.
- Schedules may name the `predecessors` of an activity. The XER and MS Project files carry those links; they used to
  chain every task to the one before it and to fill a missing date with a fixed one.
- Pipe walls by schedule (40, 80, 160, STD, XS, 10S) up to NPS 48; flange bolts by class; support spans per MSS SP-58;
  the B31.3 319.4.1 limit is computed from the material's S_A and E_a at the design temperature. A size or class the
  tables do not hold is said to be so in the output instead of being read as another one.
- Clash check measures insulated lines from the insulation. A PCF that does not read back is marked `degraded`.
- Supports at a regular interval are called `interval` (was `placeholder`).
- Package moved to `packages/threadforge/` of the EPC/MEP uv workspace; Python >= 3.12; build backend hatchling.
- Data paths resolve from the package location (`threadforge._paths`): a source checkout uses `fixtures/`, `alembic/`
  and `output/` beside `pyproject.toml`; a wheel ships `fixtures/` + Alembic files under `threadforge/_data/` and
  writes run output to `./output`.
- `threadforge demo [--output DIR]` runs `threadforge.demo` (packaged), so it works from an installed wheel.
- Fix: the `clash_check` agent/MCP/HTTP tool now applies its `clearance` argument (it was echoed but ignored).
- GitHub/GHCR acceptance checks (A28, B02, B04, B40) read the repository and registry owner from
  `GITHUB_REPOSITORY` / `GITHUB_REPOSITORY_OWNER` only and fail with the reason when unset.
- `make release TAG=…` gates and tags locally, then prints the push commands; it no longer pushes.
- `ifc` extra requires `ifcopenshell>=0.8.1` (first release with CPython 3.12 wheels).
- Security: the HTTP server fails closed. With no API key configured (`TF_API_TOKENS` unset and no hashed
  keys in the registry) every route except `/health` returns 401 (`{"detail": …, "ok": false}` +
  `WWW-Authenticate: Bearer`); it previously granted anonymous engineer write. Hashed registry keys are enforced
  even when `TF_API_TOKENS` is later unset. Anonymous write is only available through the explicit development
  opt-in `TF_ALLOW_ANONYMOUS_WRITE=1`, which logs a startup warning and is ignored once any key exists.
- Alembic `env.py` keeps existing loggers enabled, so the server's auth-mode warnings are not silenced by migrations.
- Fix: `load_ifc_obstacles` raises `IncompleteModel` for an IFC file that shows damage between its two ends (the signs
  are in `eng_common.ifc.require_whole_model`), and `UnreadableModel` for one ifcopenshell refuses. The obstacles a
  damaged file had lost were missing without a word, and lines could be routed through them.
- Fix: the HTTP server gives every API key a session of its own and runs every job in another. All callers shared one,
  so loading a plant replaced everybody's, and a tool call after somebody's job wrote its files over that finished job.
  Exports are registered under the session (`artefacts_id` in the answer) instead of under the one id `local`.
- Security: over HTTP, input files are limited to uploads and bundled fixtures and `output_dir` to the key's own
  folder; other paths answer 403. The CLI, MCP and Python tools are unchanged.
- Security: a key with `read` access can no longer upload, create jobs or run a tool that writes files, whatever its role.
- Fix: a route to a nozzle off the 0.5 m grid ran its first or last leg at a slant, and the PCF called the bends there
  90 degrees. The grid now has a line through both ends and through an enforced rack tier, so every leg runs along an
  axis, and `ANGLE` is always computed from the route. The PCF reader and the spools measure elbows of any angle.
- Fix: a route is kept clear of the lines routed before it all along each step, not only at the grid points.
- An elbow may take the whole of a leg that ends the line, and half of one between two corners; it was 45% of either. The
  PCF header says how many elbows are still tighter than long radius (`ATTRIBUTE8`). No pipe of no length is written.
- MCP stdio server answers in MCP result shapes: `tools/call` returns `content` (JSON text) +
  `structuredContent` + `isError`, with invalid arguments and tool exceptions as `isError: true` results
  (unknown tool / malformed params stay `-32602`); `tools/list` input schemas are derived from the tool
  signatures and enforced; `resources/read` returns `contents` with `text` (JSON manifests) or base64 `blob`
  and the sha256/size in `_meta` (was `sha256`/`bytes`/`blob_hex`); unknown resources are `-32002`; a server-side
  failure (e.g. an unmigrated registry) is `-32603` and the server keeps serving. `resources/list` reports each
  kind's real media type.

## Unreleased (M7 B04+B40 — tagging v2.0.0)

- B04: registry `v2.0.0` + `sha-<12>` manifest digests must equal `docker_health.image_digest`.
- B40: GitHub Release v2.0.0 with wheel + CycloneDX SBOM + acceptance table; tag ancestor of main.
- CI publish pushes `:v2.0.0` and `:sha-<12>`; docker job pulls the published image and records RepoDigest.
- Package version 2.0.0.

## Unreleased (M6 B36–B39 — not v2.0.0)

- B36: `coverage.py --branch` official `percent_covered` ≥ 85% (measured json totals).
- B37: ten killed-mutation probes (P01–P10) in `scripts/mutation_probes.py`.
- B38: `pip-audit` + `bandit -ll` clean; CycloneDX SBOM via `scripts/write_sbom.py`.
- B39: 500-line synthetic bench < 120 s; generated `docs/tools.md`, exports stamp, README REAL/STUB, ARCHITECTURE DAG SVG.
- Ingest/schedule XML parse uses `defusedxml` so bandit B314 is not raised.

## Unreleased (M5 B29–B35 — not v2.0.0)

- B29: Alembic `0001_m5` applied to SQLite and Postgres; same revision + table set (artefacts, api_keys, audit_events, jobs, job_events).
- B30: RBAC roles admin/engineer/reviewer; keys stored as PBKDF2-HMAC-SHA256 (`tfk1$`); audit ledger UPDATE/DELETE aborted by trigger.
- B31: `GET /jobs/{id}/artefacts/{kind}` ETag = sha256; If-None-Match → 304.
- B32: `GET /jobs/{id}/events` SSE (`queued` / `running` / `done`).
- B33: MCP `threadforge://job/{id}/{kind}` sha256 equals HTTP artefact GET.
- B34: upload > 2 MiB → 413; `<!DOCTYPE`/`<!ENTITY` XML bomb → 400; rate-limit → 429.
- B35: two OS processes export identical artefact sha256 maps.

## Unreleased (M4 B22–B28 — not v2.0.0)

- B22: hydrotest packs stop at isolation/blind/spec-break; \(P_T=1.5\times P\times S_T/S\) (B31.3 345.4.2) capped by B16.5 Table 2-1.1; water from service table; vents/drains from route Z; C01 pin.
- B23: spec-break validation on each edge; crafted 150# into 300# → `spec_break_violation`.
- B24: IWP release constraints (MTO on site, drawings IFC, scaffold, permit); look-ahead lists only `release_ready` IWPs.
- B25: Primavera XER (`%T TASK`/`TASKPRED`) + MSPDI (vendored XSD); reparsed task counts = IWPs.
- B26: 4D co-activity + craft density + crane/laydown zones; conflicts by day pinned on `sample_schedule.json`.
- B27: cascade on all 12 artefact kinds; revise one line → dirty set exact; untouched hashes byte-identical.
- B28: FEED→DD→IFC from data (fabricated/OPC/spec-break/clash/flex/pressure); IFC issue refused otherwise.

## Unreleased (M3 B16–B21 — not v2.0.0)

- B16: shop-spool PCF split ≤12 m / ≤2 t / ISO 668 1AA 12.0×2.4×2.4 m envelope; field welds `W-<line>-<n>`; `SPOOL-IDENTIFIER`; rich pins.
- B17: one 30° iso SVG sheet per spool (n/N, weld symbols, spool tag, cut lengths, BOM); dim_sum = spool developed length.
- B18: iso + GA PDF via reportlab; page count = sheet count; pypdf extractable line number + NOT FOR CONSTRUCTION.
- B19: IFC4 Axis polyline + IfcRelConnectsPorts; ifcopenshell.validate schema+express 0 errors; axis vs route ±0.5%.
- B20: weld map / NDT schedule — B31.3 341.4.1 Normal Fluid Service 5% RT; .csv + .xlsx; counts = B16.
- B21: MTO per spool / line / IWP / WP; pipe m+kg, fittings, flanges/bolts/gaskets, MSS supports, paint/insulation m²; ±0.1%.

## Unreleased (M2 B10–B15 — not v2.0.0)

- B10: `exporters/ifc_in.py` reads IFC4 structure/equipment → AABB/capsule; vendored ifcopenshell rack; 4 lines A* with zero penetration.
- B11: rack tier table (process high / utility mid / drains low) in `docs/rack_tiers.md`; A* preferred Z; rich pin; no capsule overlap.
- B12: MSS SP-58 kinematic supports (Type 40 anchor, 42 guide, 1 shoe, 51 spring hanger); pinned on rich fixture.
- B13: ASME B31.3 §319.4.1 flexibility screen (SI K=208000; Y from Table C-1); U-loop heuristic on crafted 200 °C line.
- B14: clash categories pipe-vs-structure, insulation OD, 600 mm valve-handwheel hemisphere (PIP PNF0200); rich+IFC hard 0.
- B15: hypothesis properties — A* never penetrates random AABBs; `segment_distance` symmetric, ≥0, brute-sample ±1 mm.

## Unreleased (M1 B05–B09 — not v2.0.0)

- B05: vendor all 35 DEXPI 1.3 TrainingTestCases example P&IDs (CC-BY-4.0) with sha manifest + `pins.json`.
- B06: every vendor PID validates via xmlschema against SchemaVersion-matched XSD; `known_deltas` only per file.
- B07: `DEXPI_COVERAGE_GAPS == []`; 1.3 core parsed; remaining items in `VENDOR_ONLY_GAPS` with vendor names.
- B08: tees/crosses → branched graph; C03 Equinor branch count pinned; branch routes start at tee stub.
- B09: line/valve/instrument/tie-in `.xlsx` (openpyxl); C01 row counts pinned; columns in `docs/exports.md`.

## Unreleased (M0 / K6 — not v2.0.0)

- K6 standing gate: `dump_openapi.py` + `diff` + `mutation_probes.py` (killed-mutation, not no-ops).
- B01: `main` is the only origin head; tags v1.0.0 / v1.0.1 must sit on it (owner-gated collapse documented).
- B02 / A28: HEAD^ Actions `conclusion == "success"` with jobs `test`, `docker`, `acceptance`, `probes`, `publish`; token/network absent → FAIL.
- B03 / A27: `docker_health.json` for HEAD^ must carry health_status 200, health_body, tools_unauth 401, tools_auth 200, image_digest `sha256:…`.
- CI jobs `probes` and `publish` (container registry) added so B02's job list is honest.

## v1.0.1 — 2026-09-07

- K1: Docker CI job writes `artifacts/ci/docker_health.json`; A27 requires that committed file and HEAD evidence must name the parent sha.
- K2: Acceptance CI job; A28 reads GitHub Actions API or committed `artifacts/ci/ci_run.json` (no fabricated evidence).
- K3: A30 requires `v1.0.1` locally and on origin at the same peeled commit sha (no CHANGELOG fallback); `release_gate.py --tag` refuses unless A01–A29 PASS.
- K4: A22 unknown 404 / typed 422 / dup job 409; A23 MCP vs HTTP export hash parity.
- K5: Version bump to 1.0.1; A27/A28/A30 asserted → measured from real CI artifacts; `make release` tags and pushes `v1.0.1`.

## v1.0.0 — 2026-09-07

- Acceptance harness `scripts/acceptance.py` (A01–A30) gates the release.
- DEXPI public fixtures + xmlschema XSD path; C08 cross-file OPC joins.
- Nozzle tag/size/drawing_xy; B16.5 Table 8 flanges; independent `pcf_strict`.
- Iso 30° / IFC Psets / DXF layers; CWA→CWP→IWP; test-pack pressures.
- FastAPI bearer auth, jobs worker, MCP stdio, Docker/Render/compose, CI acceptance.

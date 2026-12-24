# ThreadForge

**Agent-native EPC piping digital thread** (geometrically correct routes/PCF/clash; externally driven via FastAPI/MCP) — P&ID (Proteus/DEXPI-shaped XML) → topology graph → layout / design volumes → piping artefacts → AWP work packages → 4D schedule (co-activity + look-ahead), with maturity gates.

Inspired by public industrial digital-twin UI *patterns* (P&ID selection, Pid-to-3d pipeline, work packages, 4D planning). **Not** a brand or UI clone.

Hard limits (proprietary CAD, full DEXPI XSD, etc.) are documented in **[WALLS.md](WALLS.md)**.

## Architecture

```mermaid
flowchart LR
  subgraph ingest [Upload]
    XML[DEXPI/Proteus XML]
    SVG[SVG optional]
  end
  subgraph topo [Topology]
    G[TopologyGraph]
    T[Tags / Lines / FromTo]
    BL[Battery Limits]
  end
  subgraph layout [Layout]
    DV[Design Volumes]
    WP[Work Packages CWP/IWP]
  end
  subgraph piping [Piping / Outputs]
    GEN[Generators]
    ISO[Isos JSON+SVG]
    PCF[PCF text]
    GA[GA plot SVG]
    QTY[Quantities / CSV]
    TP[Test Packs]
  end
  subgraph fourd [4D / Maturity]
    SCH[Schedule4D]
    CO[Co-activity]
    LA[Look-ahead]
    MAT[Maturity Gates]
  end
  XML --> G
  SVG -.-> G
  G --> T --> BL
  G --> DV --> WP
  T --> GEN --> ISO
  GEN --> PCF
  GEN --> GA
  GEN --> QTY
  G --> TP
  WP --> SCH
  SCH --> CO
  SCH --> LA
  G --> MAT
  Cascade[CascadeEngine] -.dirty.-> GEN
  Cascade -.dirty.-> WP
  Cascade -.dirty.-> TP
```

## Acceptance (AUTO-GENERATED from scripts/acceptance.py)

Do not hand-edit the table below — regenerate via `python scripts/acceptance.py`.

Last run: before publication, with `TF_POSTGRES_URL` set. A27/A28/A30 need CI
evidence (`artifacts/ci/docker_health.json`), `GITHUB_REPOSITORY`/`GITHUB_TOKEN` and a pushed tag.

```
A01 PASS status=validated engine=xmlschema errors=0
A02 PASS seg=23 eq=21 nz=21 sized=19 pif=6 dn_ok=True
A03 PASS xmls=2 joins=1 pinned=1
A04 PASS errors=none gaps=0
A05 PASS fabricated_lines=['LINE-120-P-1002'] flagged=2 refuses_ifc=True
A06 PASS mismatches=none lines=4
A07 PASS max_bends=2 min_equipment_gap_mm=6494.2 drains_fall=True
A08 PASS rich_hard=0 crafted_hard=1 excluded_keys=True
A09 PASS supports_per_line={'LINE-200-P-1001': 6, 'LINE-200-P-1002': 15, 'LINE-210-G-2001': 8, 'LINE-200-D-1010': 7} expected={'LINE-200-P-1001': 6, 'LINE-200-P-1002': 15, 'LINE-210-G-2001': 8, 'LINE-200-D-1010': 7} types_ok=True
A10 PASS problems=none files=4
A11 PASS parsed=4
A12 PASS checks=[True, True, True, True, True, True] cited=True keys=[0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0, 24.0]
A13 PASS svg30=True bom=True nfc=True
A14 PASS segments=9 fittings=5 pset=True
A15 PASS entities=21 layers=['0', 'Defpoints', 'VOL_VOL-200', 'VOL_VOL-210', 'VOL_VOL-220', 'VOL_VOL-RACK', 'EQP', 'PIP'] has_vol=True has_disc=True art=ready
A16 PASS rows=4 keys_ok=True recon=True
A17 PASS packs=6 with_pressure=6 sample={'boundary': ['FlowInPipeOffPageConnector-1', 'Nozzle-1', 'Nozzle-2', 'Nozzle-3', 'Nozzle-4', 'Nozzle-5'], 'boundary_stops': [], 'member_lines': ['PipingNetworkSegment-1', 'PipingNetworkSegment-2', 'PipingNetworkSegment-3'], 'citation': 'ASME B31.3 Process Piping, paragraph 345.4.2: hydrostatic test pressure P_T = 1.5 × P × S_T / S, not exceeding any component (flange) rating', 'pt_table': 'ASME B16.5 Pipe Flanges and Flanged Fittings, Table 2-1.1 (Group 1.1 pressure-temperature ratings, bar)', 'medium_cite': 'ASME B31.3 paragraph 345.4 hydrostatic test (liquid)', 'test_medium': 'water', 'vents': [], 'drains': [], 'route_points': [], 'elevation_status': 'unavailable', 'lines_without_elevation': ['PipingNetworkSegment-1', 'PipingNetworkSegment-2', 'PipingNetworkSegment-3'], 'design_pressure_barg': 60.0, 'design_temp_c': 100.0, 'test_temp_c': 21.0, 'S_mpa': 137.9, 'S_T_mpa': 137.9, 'St_over_S': 1.0, 'P_T_uncapped_barg': 90.0, 'flange_class': 400, 'flange_rating_barg': 68.1, 'test_pressure_barg': 68.1, 'capped': True, 'stress_table': 'ASME B31.3 Appendix A Table A-1 (A106 Gr.B)', 'service': 'MNb', 'flange_class_source': 'inferred_b16_5_pt'}
A18 PASS total=17 iwps=10 size_ok=True qty_ok=True crew_ok=True
A19 PASS hard=1 soft=6 keys=['adjacent_count', 'craft_warnings', 'crane_count', 'flagged', 'flagged_count', 'hard_count', 'laydown_count', 'message']
A20 PASS dirty={'dirty': True, 'change_id': 'CHG-62b0b5f1', 'artefact_kinds': ['isometric', 'quantities', 'test_pack', 'work_package', 'pcf', 'dlb', 'ga', 'csv', 'system', 'supports', 'routes', 'clash'], 'artefact_ids': ['ART-200-D-1010.pcf', 'ART-200-P-1001.pcf', 'ART-200-P-1002.pcf', 'ART-210-G-2001.pcf'], 'affected_wp_ids': [], 'affected_stages': ['topology', 'piping', 'outputs']} line=LINE-200-P-1001
A21 PASS level=L3_60 reasons={'fabricated_count': 0, 'unmatched_opc_count': 0, 'spec_break_violations': 0, 'clash_hard': 0, 'flex_screen_pass': False, 'design_pressure_present': False, 'factors': ['tags+sheets', 'topology', 'layout+equipment']}
A22 PASS unknown=404 typed=422 first=202 dup=409 openapi=True
A23 PASS common=32 mismatches=none
A24 PASS health=200 tools=401
A25 PASS status=202 body={"id":"job-dbd581e774","job_id":"job-dbd581e774","status":"queued"}
A26 PASS keys=['status', 'fail_closed', 'data_dir_writable', 'registry_schema', 'fixture_shas', 'schema_version']
A27 FAIL missing artifacts/ci/docker_health.json || TO DO after pushing: no job in .github/workflows/ci.yml writes artifacts/ci/docker_health.json. Build the ThreadForge image from commit <commit> (repo root: docker build -f packages/threadforge/Dockerfile .), run it, measure GET /health and GET /tools without and with a token, then from packages/threadforge run `uv run python scripts/ci_write_docker_health.py --sha <commit> --health-status <code> --health-body <file> --tools-unauth <code> --tools-auth <code> --image-digest <sha256:... of the pushed image>` and commit the file as the child of that commit
A28 FAIL GITHUB_REPOSITORY unset (set it to owner/name of the repository under test) || TO DO after pushing: push the repository to GitHub so .github/workflows/ci.yml runs on the parent of the commit under test and every job (lint, test-common, test-threadforge, test-mep-judge, audit, build-images) succeeds; then run this with GITHUB_REPOSITORY=<owner>/<repo> and GITHUB_TOKEN (actions:read) set
A29 PASS changelog=True regen=True tools_mapped=True
A30 FAIL tag=v1.0.1 remote=False local_sha=- remote_sha=- || TO DO after pushing: create tag v1.0.1 on a commit of main and push it: `git tag -a v1.0.1 -m 'v1.0.1' <commit on main>` then `git push origin v1.0.1` (the old ThreadForge repository's v1.0.1 is not in this history)
ACCEPTANCE: 27/30 PASS
```

## REAL vs STUB

| Capability | Status | Notes |
|---|---|---|
| DEXPI/Proteus-shaped XML parse | **REAL** | Lite + rich + TrainingTestCases; XSD via xmlschema |
| Topology graph | **REAL** | Tags / lines / from-to / BL |
| A* routing + clash | **REAL** | Capsule math; IFC-in AABB |
| PCF writer | **REAL** | Contiguous PIPE/ELBOW; ISOGEN cert WALL |
| Iso SVG/PDF + GA | **REAL** | 30° heuristic — not ISOGEN stamped |
| Hydrotest B31.3 345.4.2 | **REAL** | Capped by B16.5 Table 2-1.1 |
| AWP IWP release + XER/MSPDI | **REAL** | Vendored MSPDI XSD |
| FastAPI + MCP + Alembic registry | **REAL** | SQLite+Postgres; RBAC 3 roles |
| Vendor DEXPI extensions / live APIs | **WALL** | See WALLS.md |
| Web 3D viewer / Gantt UI | **OUT OF SCOPE** | Data + tools only |

## Package layout

ThreadForge lives at `packages/threadforge/` in the EPC/MEP uv workspace.

```
packages/threadforge/
  pyproject.toml  README.md  WALLS.md  ROADMAP.md  CHANGELOG.md  LICENSE
  src/threadforge/
    models.py  graph.py  ingest_dexpi.py  cascade.py
    generators.py  routing.py  schedule_4d.py  maturity.py
    agent_tools.py  cli.py  demo.py  _paths.py
  fixtures/          # sample_pid.xml, sample_pid_rich.xml, schedule, public DEXPI/IFC/MSPDI
  alembic/           # registry migrations (alembic.ini beside it)
  output/            # demo PCF / ISO / GA / routes (generated)
  agent/             # SYSTEM.md, run_repl.py, demo_turns.jsonl
  tests/
  demos/run_demo.py
```

Data files are found from the package location (`threadforge._paths`): in a source checkout
they are the directories above; an installed wheel carries `fixtures/` and the Alembic files
under `threadforge/_data/` and writes run output to `./output`.

## Install & run

Install once from the workspace root (see the root `README.md` for the PostgreSQL container the
registry tests use):

```bash
uv sync --frozen --all-packages --all-extras
```

Then from `packages/threadforge/`:

```bash
cd packages/threadforge
TF_POSTGRES_URL=postgresql+psycopg://tf:tf@localhost:5432/threadforge uv run pytest -q
uv run threadforge demo            # or: uv run python demos/run_demo.py
uv run threadforge ingest && uv run threadforge query --summary
uv run threadforge export --path plant.xml --format ifc --format pdf --output out/   # no --format: all of them
uv run python agent/run_repl.py agent/demo_turns.jsonl
uv run threadforge-mcp             # MCP stdio server (line-delimited JSON-RPC; initialize, ping, tools/*, resources/*)
```

Also from `packages/threadforge/`: `make test`, `make lint`, `make typecheck`, `make gate`
(`make test` needs `TF_POSTGRES_URL` in the environment as above).

## HTTP API auth

`uvicorn threadforge.server:create_app --factory` (the Docker image's command) serves the agent tools, jobs,
artefacts and uploads over HTTP. Every route except `GET /health` needs `Authorization: Bearer <token>`.

- Configure keys with `TF_API_TOKENS=role:token:access,...`, e.g.
  `engineer:<secret>:write,reviewer:<secret>:read,admin:<secret>:admin`. On first start they are stored as salted
  PBKDF2 hashes in the registry (`api_keys`); stored keys stay valid after `TF_API_TOKENS` is unset.
- Roles: `engineer` and `admin` may call tools, create jobs and upload; `reviewer` may only read (`GET /tools`,
  `/jobs/...`) and gets 403 on every tool.
- Access: only `write` and `admin` write. An `engineer` key with `read` access may load a plant and question it;
  uploading, creating jobs, revising the plant and every call that writes a file answer 403.
- **One key, one session:** the plant a key loads, its revisions and its exports belong to that key alone, and every
  job runs in a session of its own. People who share one key share its plant, so give each person a key.
  A session lives as long as the server process; after a restart, call `ingest_dexpi` again.
- **Uploads:** a DEXPI XML file, or an IFC file for `attach_obstacles`, up to 2 MiB.
- **Jobs:** `POST /jobs` takes `documents` (`ifc`, `dxf`, `pdf`, `xlsx`, `mto`, `weld`, `schedule`) to write those too.
- **Files:** `path`, `fixture` and `schedule` take the path `POST /upload` answered with, or the name of a bundled
  fixture; `output_dir` takes a name inside the key's own folder (`$TF_DATA/sessions/...`). Anything else answers 403.
  `export_artefacts` and `export_documents` return `artefacts_id`; `GET /jobs/{artefacts_id}/artefacts/{kind}` serves those files.
- **Fail closed:** with no key configured, the server starts but answers 401 on every route except `/health`
  and logs a warning. There is no built-in or default token.
- Local development only: `TF_ALLOW_ANONYMOUS_WRITE=1` lets requests *without* a token act as `engineer`. It logs a
  loud warning at startup, is ignored as soon as any key is configured, and must never be set on an exposed server.

The CLI, the MCP stdio server and the agent REPL call the Python tools directly: they need no token, have one session
per process, and read and write wherever the user who started them may.

## Agent tools

| Tool | Purpose |
|---|---|
| `ingest_dexpi` | Parse XML → graph |
| `query_graph` | Tags / neighbors / summary |
| `revise_pid` | Change tag/line → dirty set |
| `cascade_rerun` | Re-generate dirty artefacts |
| `build_test_packs` | System-boundary test packs |
| `build_work_packages` | Volume × discipline WPs |
| `attach_schedule` | Load JSON/CSV schedule |
| `look_ahead` | Window + discipline filter, or only the released IWPs + optional CSV |
| `co_activity_check` | Time ∩ volume clashes, also per day + report |
| `maturity_check` | Gate IFC-grade export |
| `run_pipeline_stage` | Run upload…outputs stages |
| `export_artefacts` | Write PCF/ISO/GA/routes under `output/` |
| `export_documents` | Write IFC / DXF / PDF / XLSX / MTO / weld-NDT / schedule (XER + MS Project) files |
| `release_iwps` | Record materials, drawings, scaffold and permit per IWP → which IWPs are released |
| `attach_obstacles` | Read existing steel from an IFC file and route the lines around it |
| `dexpi_coverage` | Supported elements vs WALL gaps |
| `clash_check` | Capsule clash check (hard / soft within `clearance` m) → `clash/clash_report.json` |

## License

MIT — see `LICENSE`.

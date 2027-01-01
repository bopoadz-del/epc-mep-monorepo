# BIM Manager agent

*(package and image name: `mep-judge`)*

A service that takes an IFC model, finds MEP clashes and clearance violations,
proposes moves that cite a clause, checks each move with three monitors, and
gives a reviewer a change set.

**The model of record is never written to.** Proposals are vectors and clause
references, applied by an engineer in the authoring tool. The original file's
sha256 is reported before and after every run and shown in the review UI, so the
promise is evidence rather than a claim.

The clash judgement itself is the `mep_coordination` kit, vendored from its
upstream repository at a pinned commit and never reimplemented here. The upstream
location is configuration (`KIT_UPSTREAM_REPO`), not something this repository
records. See **Vendoring** below.

## Status

Checked on 1 January 2027 at commit `aa3808a`: working in CI, not deployed. The
`test-mep-judge` job passes on `main` with no skipped test, and the `build-images`
job builds the image and checks `/health` against PostgreSQL and Redis. The Render
blueprint has not been tried.

Known limits:

- A zone is approved on its own, and its moves may rest on moves of a zone beside it
  that nobody has approved yet. If that zone is rejected afterwards, merged
  moves that no longer hold are reported, not undone (`docs/FINDINGS.md` F19).
- When the vendored kit looks for a free place for a move, it skips any neighbour
  whose check raises an error, without reporting it (`vendor/mep_coordination/clash_resolver.py`).

Not proven yet:

- No clearance rule has fired on a real building model. The figures in
  `app/rules/public_seed_rules.json` were transcribed from public standards, are
  marked unverified there, and have not been checked by an engineer.
- Connectivity and access checks have answered only on constructed fixtures.
- Reading rules out of a specification has been tested without a real call to the
  language model.
- The Speckle store has run against a self-hosted server only.

---

## What it actually does

```
IFC upload
   ↓  mesh, hash, cache
Coordinator          full clash + distance pass, zoning, triage, priority queue
   ↓  dispatch top-N zones
ZoneResolver         per zone, on its own branch: candidate moves from B4
   ↓  every candidate
Monitors             geometry · boundary · integrity — all three must pass
   ↓  clean sweep
commit to zone branch → ledger
   ↓  boundary-owned proposals
Coordinator          re-runs BOTH zones; commits only on a double pass
   ↓
review package       change_set.json + BCF 2.1 + monitor evidence
```

### The three monitors

Every proposal runs all three. Not one, not the cheap two.

| monitor | asks |
|---|---|
| **geometry** | is the clash gone, and does the moved element fit where it now is? Re-judged by the same engine that condemned it, on the building as the moves accepted so far leave it. |
| **boundary** | does this push a problem into somebody else's zone? Judged against neighbours' **current branch heads**, not their as-loaded positions. |
| **integrity** | is it still a working part of a system — joints intact, fall preserved, clearances met, access kept? Names the pieces a move would leave behind. |

A monitor returns a result, never a bare boolean, and each sub-check is
three-valued: `pass`, `fail`, or **`unprovable`**. `unprovable` means the model
does not carry the data the check needs — no ports, no approved access rule, no clearance
rule for anything that is there. It is never
recorded as a pass, because "we checked and it is fine" and "we could not check"
are different sentences and only one of them is usually true.

A move can be of one element or of a joined run: the monitors judge all the elements
in `MonitorContext.with_gids` with the one the move is for, and a run that tears at a
joint the model records is refused. The service itself still proposes and stores moves
of one element. In a model without ports the pieces of the same system that the element
touches, and would leave behind, are named as possible joints, and the check stays
`unprovable`.

Accepted moves are made together, so they are judged together: each on top of the
ones before it, in its own zone and in the zones beside it. If an accepted move
has cleared another clash as well, that clash gets a zero move (`none`), not a
second one, also when nothing had solved it in its own turn.

When a reviewer edits or rejects a move, it is taken back, and the moves that
rested on it are judged again. `re_monitored` lists what is different after that:

- a move that no longer holds goes back to `proposed` (`reopened: true`);
- one that is already merged is left, with `reopened: false`, and its entry in the
  change set reads `no_longer_holds` until it does again;
- an escalated clash that the edit cleared is accepted with a zero move
  (`cleared_by_other_moves: true`).

One review of a model version runs at a time, and it changes the ledger, the
branches and the change sets together or not at all: a review that failed can be
sent again. If the database is held by another change, the answer is 503.

### What it refuses to do

- Propose a move with no cited clause behind the distance. Unsourced findings are
  **flagged**, never dressed up as proposals.
- Report an element with no geometry as clear. It is `unjudged`: counted and named in
  `stats.elements_unjudged`.
- Read a damaged IFC file in part. It is refused, because what a file has lost reads
  exactly like what was never there.
- Parse `.rvt`/`.nwd`/`.nwc`/`.dwg`/`.dgn` (the list in `eng_common.cad_formats`). It returns 422 with the export instruction.
- Let a language model near a clash verdict, a monitor result, or a merge
  decision. An LLM may read candidate clearance rules out of a specification, and
  a person approves each one before it applies. That boundary is enforced by a
  test that walks the imports of every decision module.

---

## Quick start

This package lives in a uv workspace. The image builds from the workspace root
so it installs from the workspace lock; compose already points there.

```bash
cd packages/bim-manager-agent
cp .env.example .env
docker compose up --build          # api on :8000, worker, postgres, redis
curl -s localhost:8000/health | jq
```

The `worker` container can show as `unhealthy` while it works: it inherits the
image's health check, which asks the API's `/health`.

Or, from the workspace root: `docker build -f packages/bim-manager-agent/Dockerfile -t mep-judge .`

Then, with the bootstrap key from `.env`:

```bash
KEY=change-me
PROJECT=$(curl -sX POST localhost:8000/projects -H "X-API-Key: $KEY" \
  -H 'content-type: application/json' -d '{"name":"my project"}' | jq -r .id)

curl -sX POST localhost:8000/projects/$PROJECT/models \
  -H "X-API-Key: $KEY" -F ifc=@model.ifc | jq
```

Open `http://localhost:8000/ui/` for the review UI: paste the key and the model
version id, pick a zone, read the monitor verdicts, approve or reject.

### Without Docker

```bash
uv sync --frozen --all-packages --all-extras   # from the workspace root; installs `app` editable
cd packages/bim-manager-agent
mkdir -p var
export MEPJ_DATABASE_URL="sqlite+pysqlite:///./var/mepj.db"
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

Settings are read from the environment and from `.env` in the directory the
process starts in, so start it from `packages/bim-manager-agent`.

The migration history uses its own version table, `mepj_alembic_version`, so it
can share a database with another service's Alembic history without colliding.

---

## Clearance rules from a project specification

The rule table starts with the kit's seed rules and a few public ones, whose figures
are unverified (see **Status**). A project
adds its own from its specification, in three steps:

```bash
# 1. read: an operator uploads the specification (.pdf with a text layer, .txt or .md)
curl -sX POST localhost:8000/projects/$PROJECT/rules/extract \
  -H "X-API-Key: $KEY" -F specification=@mep_spec.pdf | jq
# 2. decide: a person compares each figure with its quote and approves or rejects it
curl -sX POST localhost:8000/projects/$PROJECT/rules/$CANDIDATE/decision \
  -H "X-API-Key: $KEY" -H 'content-type: application/json' \
  -d '{"decision":"approve","reviewer":"your name","note":"checked against 4.2"}' | jq
# 3. use: the next model upload is judged with the approved rules
```

**Reading** is the one place the service calls a language model. It needs
`ANTHROPIC_API_KEY`, and every upload is a paid call per 12,000 characters of
text. The answer says what was *not* read as well as what was: `unread` names
pages with no text and parts the model gave no usable answer for, and `refused`
lists items that cannot be rules, such as one whose quoted sentence is not in the
document. If the call fails nothing is stored.

**Deciding** is one candidate at a time, by a named person, and each decision is a
ledger row. Reading the same file again brings back the same candidates with their
decisions. A second decision on a rule is refused with 409. To change one, send
`"overturns": "approved"` (or `"rejected"`, whichever stands) and a `note` saying
why; the ledger keeps both.

The person approving also says what the figure governs, with `"applies_to"`:

- `"clearance"` (the default): the distance two systems keep. A model is searched
  for places where they come closer, and each one is a clash.
- `"access"`: room somebody needs to reach a thing, such as free space in front of
  a panel. It finds no clashes; it is checked on every proposed move, and a move
  that takes the room away is refused. A project with no access rule gets
  `access_preserved: unprovable`, so its moves are verified conditionally at best.

**Using** happens at ingest. The rules approved by then are written to a file that
belongs to that model version, and everything that later judges the version reads
that file: the resolver, a rebase, a reviewer's edit. Approving another rule
changes the next upload, never a version already judged. `stats.project_rules`
lists the rules a version was judged with, and `stats.rules_never_applied` the
ones that could not fire on it: a system the model does not contain, or a rule
for vertical or horizontal separation only, because the kit measures gaps without
a direction. Among rules for the same pair of systems the strictest governs; a
rule for that exact pair is used before one for "any system", even a stricter one.

---

## API

| | |
|---|---|
| `POST /projects` | operator only |
| `POST /projects/{p}/keys` | issue a key; the plaintext is shown once |
| `POST /projects/{p}/models` | IFC upload + optional programme CSV (`programme`) and system alias table (`aliases`, JSON) → runs the pipeline and answers 201; with `background=true` answers 202 and leaves the run to the worker |
| `POST /projects/{p}/rules/extract` | operator only: read candidate rules out of a specification |
| `GET /projects/{p}/rules` | every candidate: status, clause, quote, figure, who decided |
| `POST /projects/{p}/rules/{c}/decision` | `approve` \| `reject` one candidate, by a named reviewer |
| `GET /models/{v}` | one model version: status, IFC sha256, element count, stats |
| `GET /models/{v}/zones` | zones, ordered by priority |
| `GET /zones/{z}/clashes` · `GET /zones/{z}/proposals` | with full monitor evidence |
| `POST /zones/{z}/review` | `approve` \| `reject` \| `edit`. An edit is re-monitored, and so is every accepted move that an edit or a rejection could matter to |
| `GET /zones/{z}/change_set.json` · `GET /zones/{z}/bcf.zip` | the deliverables |
| `GET /models/{v}/diff/{prev}` | resolved / regressed / new / persisting; 409 unless both versions are `reviewed` |
| `GET /events/{topic}` | SSE with heartbeat; the topic is a model version or zone id of the key's own project, or `*` with the bootstrap key |
| `GET /health` | build sha, database, store backend, kit pin — no key needed |

Every failure returns a typed `{code, message, detail}` with a real status code.
The one exception is a request body or parameter of the wrong type: FastAPI answers
those with 422 and a `detail` list that names each field.
Nothing returns 200 on failure. The committed `openapi.json` is diffed in CI, so
the contract cannot change unnoticed.

### Uploads and background runs

An upload is stored under a name the server makes, in a directory of its own, so
two files called `model.ifc` stay two files. The client's name is kept as
`stats.source_filename` and quoted in BCF issue titles. A file that is not a
whole IFC model, or a programme that is not a readable `.csv`, is refused with
422 before anything is recorded. Not whole means cut short, or damaged: it
refers to entries it does not contain, holds one twice, has a text or a comment
that never closes, zero bytes, a header without the name of its schema, text where
an entry should begin, or two values that visibly lack a comma between them. The
run itself refuses, with 422 too, a model the IFC library cannot read, whole or in
part, and one without a single element that has a shape to check: the version
reads `failed` with the reason, never `reviewed`. The library reads IFC2X3, IFC4
and IFC4X3 ADD2.

What a file cannot show is not claimed. An entry nothing else refers to can be
lost without a trace, a changed figure is still a figure, and an entry can lose a
bracket, the `#` of a reference or some of its commas and still read as an entry.

Rules speak of systems (`gas_main`, `electrical_lv`, `building`); models speak of
whatever the author typed. The shipped Dutch and English names are in
`app/kit/systems.py`. A project adds its own with `-F aliases=@aliases.json`:

```json
{"aliases": [{"pattern": "\\bgas\\b|gasleiding", "system": "gas_main", "note": "why"}]}
```

`stats.rules_never_applied` names every rule that found no such system in the
model, so a rule that is idle for want of a name is visible.

`stats.elements_unjudged` counts the elements of the types the kit judges that
have no shape it can judge: none in the file, only lines, or a body the geometry
library cannot build. `by_type` gives the numbers, `elements` names the first
100. No clash was looked for on them. An element that is only the sum of its
parts, such as a roof made of slabs, is judged through them and not counted, if
every part was judged.

A large model takes minutes. `-F background=true` answers 202 as soon as the
file is stored and checked:

```bash
curl -sX POST localhost:8000/projects/$PROJECT/models \
  -H "X-API-Key: $KEY" -F ifc=@model.ifc -F background=true | jq
# {"model_version": {"id": "...", "status": "waiting", ...}, "job_id": "ingest-..."}
curl -sN localhost:8000/events/$VERSION -H "X-API-Key: $KEY"
```

`GET /models/{v}` then reads `waiting`, `ingesting`, and `reviewed` or `failed`;
a failed version carries the reason in `stats.failure.reason`. A run is one
transaction: its zones can be read from the `run.complete` event on, and a failed
run leaves none. The worker (`arq app.worker.tasks.WorkerSettings`) runs the same
pipeline as the request does, in a process per job, so a model that crashes the
geometry libraries or exceeds an hour fails alone. A worker that is stopped puts
its models back to `waiting` and runs them again when it starts, three times at
most.

The worker's events reach the API over Redis pub/sub, which keeps nothing for a
listener that is away: after an interruption clients get a `stream.gap` event and
should fetch the model version again. Without Redis the API serves everything
except background uploads, which answer 503 and leave nothing behind.

The API and the worker must see the same `MEPJ_UPLOAD_DIR` and
`MEPJ_ARTIFACTS_DIR`. Compose shares a volume; `scripts/run_service.py` runs both
in one service where a disk cannot be shared, as on Render.

Two roles. `operator` ingests and reads specifications; `reviewer` reads and signs
off, zones and rules alike. Reviewer is the
default, because review is the narrower right and a key issued carelessly should
not be able to start new work.

---

## Vendoring

The kit is the product's judgement, and it is not reimplemented, wrapped in a
heuristic, or edited here.

```bash
# from packages/bim-manager-agent
uv run python scripts/vendor_kit.py --check      # offline: VENDOR.lock + vendor/ only
KIT_UPSTREAM_REPO=<upstream git url> uv run python scripts/vendor_kit.py --sync --sha <commit>
uv run python scripts/vendor_kit.py --sync --repo <upstream git url> --source <local clone> --sha <commit>
```

Re-vendoring needs the upstream repository as an explicit input, `--repo` or the
`KIT_UPSTREAM_REPO` environment variable; there is no default. Without `--source`
the upstream is cloned into a temporary directory. With `--source`, the clone must
have a remote pointing at the stated upstream, or the sync is refused.

`VENDOR.lock` records the commit, the kit path and a sha256 per file. `--check` fails if
anything under `vendor/` was edited in place, so a block is changed upstream and
re-pinned, or it is not changed at all. `/health` reports the live pin.

`app.blocks` mounts `vendor/mep_coordination/` by setting `__path__`, so the
kit's own internal imports resolve untouched.

**Currently pinned:** `f4f2bf1bd5bfaf61d06d97965511e9810d2f8205` (15 files).

---

## Testing

```bash
# from packages/bim-manager-agent
uv run pytest -q                            # per-test SQLite; queue and event tests need Redis, else skip
uv run pytest tests -m "not slow"           # skip the 47 MB fixture
uv run python scripts/mutation_probes.py    # every mutant must be killed
uv run python scripts/check_coverage.py --min 85 app/agents app/monitors
```

`scripts/mutation_probes.py` breaks one safety property at a time and requires
the suite to go red. Its first run had **three survivors**; `tests/unit/test_guards.py`
exists to close them, and each test there names the probe it answers.

The trap fixtures are real IFC files written by ifcopenshell and read back
through the production loader — the pipeline cannot tell them from a real model.
`scripts/fetch_fixtures.sh` downloads the 47 MB public model. The second model it
asks for, `Infra-Plumbing.ifc`, now answers 404 upstream; no test uses it.
`tests/ui/test_review_ui.py` runs the review page's own decision code (in an
embedded JavaScript engine) against the live API.

---

## Read these before trusting a report

- [`docs/ACCEPTANCE.md`](docs/ACCEPTANCE.md) — A1–A9 with measured evidence, and
  a closing section on what is *not* proven. The evidence JSON it quotes is
  regenerated under `artifacts/mep-judge/evidence/` by every run of
  `tests/acceptance`.
- [`docs/FINDINGS.md`](docs/FINDINGS.md) — the engineering findings, including
  the one that matters most: **the seed rule table cannot fire on either public
  model, and failed silently until it was made to report itself.**

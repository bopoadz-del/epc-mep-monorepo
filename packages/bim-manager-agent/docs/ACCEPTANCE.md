# mep-judge — acceptance

Every number below was produced by `pytest tests/acceptance` and written to
`artifacts/mep-judge/evidence/*.json` by the test that measured it. Nothing here
was typed by hand. Re-run the suite and the files regenerate; if a number in this
document and the matching JSON disagree, the JSON is right.

No mocks anywhere in this suite. The geometry engine, the three monitors and the
model store are the production ones, and every model is a real IFC file parsed by
the same loader production uses.

| | |
|---|---|
| tests | `uv run pytest tests -q`, all pass; CI fails on a skipped one |
| mutation probes | `scripts/mutation_probes.py`: **59 killed / 59**, 0 survivors (+1 control) |
| coverage, `app/agents` + `app/monitors` | **96.5%** statement (floor: 85%) |
| ruff, mypy | clean |
| placeholders | **0** |
| vendored kit | pinned at `f4f2bf1bd5bfaf61d06d97965511e9810d2f8205`, 15 files, verified |

---

## A1 — Schependomlaan through the full pipeline ✅

`schependomlaan_design.ifc`, 47 MB, IFC2X3, public. About 20 s end to end, meshing included; on the
same machine it took 166 s before F21.

| | |
|---|---|
| elements meshed | 1,437 |
| elements that could not be judged (`elements_unjudged`) | 55, all walls without a body that can be built |
| pairs possible | 1,031,766 |
| **pairs admitted by the pre-filter** | **80** |
| hard clashes | 7 |
| joints excluded by connectivity | 2 |
| zones created | 11 |
| zones reaching `awaiting_review` | 8 |
| proposals verified outright | 0 |
| **proposals no monitor objected to** (`verified_conditional`) | **4**: two moves, and two clashes those moves clear as well |
| clashes sent to a person (`escalated`) | 3: every move tried left the clash standing |
| checks this model could answer | 70% (`access_preserved`, `still_connected` and `clearances_satisfied` could not be) |
| pieces the accepted moves leave behind, named | 2 for each moved element |
| the same moves for the whole pipe of 7 pieces | one refused, it runs into the building; one clear of its wall with nothing left behind |
| boundary-owned clashes | 7 |

The queue was worked in priority order, congestion first:

| zone | priority | elements | status |
|---|---|---|---|
| `00 begane grond\|-1_2+16` | 0.671 | 359 | awaiting_review |
| `01 eerste verdieping\|-1_2+16` | 0.522 | 304 | awaiting_review |
| `02 tweede verdieping\|0_0+14` | 0.396 | 255 | awaiting_review |
| `03 derde verdieping\|0_0+11` | 0.178 | 178 | awaiting_review |

**Read the 80 honestly.** It is 80 and not 5,204 because a pair is only admitted
when at least one side is MEP: this model is 1,364 structural elements to 73 MEP,
and wall-meets-slab is a structural coordination question, not this product's.

**And read the zero clearance findings more honestly still.** The three seed
rules are gas rules and the two public rules that can be applied from an IFC are
sprinkler rules; this model contains neither, so **all five were never applied to
a single pair**. The run therefore reports hard clashes only. That is recorded in `model_version.stats.rules_never_applied` and
logged as a warning on every ingest, because a clean clearance report from a
check that never ran is the most dangerous output this system could produce. See
FINDINGS **F1**.

## A2 — boundary trap ✅

A duct interpenetrating a wall stub by 300 mm, in a zone whose every other
direction is filled by a lattice of duct. The only move that separates the pair
runs +X, into zone B.

| | |
|---|---|
| monitored attempts | 3 (the cap) |
| **BoundaryMonitor objections** | **1** |
| outcome | `escalated`, with all three attempts and their objections recorded |

> `nothing_pushed_into_neighbour: move creates 2 finding(s) in neighbouring zones Level 00|0_-1, Level 00|1_0`

The ledger holds the sequence: `open → escalated`, with each rejected vector and
the monitor that refused it stored as its own `proposal` row.

## A3 — gravity trap ✅

Two independent guards, tested separately, because a backstop nobody tests is a
comment.

| | |
|---|---|
| candidates B4 offered for a gravity element | 32 |
| **of those, with any vertical component** | **0** |
| IntegrityMonitor on a forced +250 mm vertical move | **FAIL** |
| the same 250 mm applied laterally | PASS |

> `move changes the invert of a gravity element by 250 mm; a drain that runs uphill does not drain`

## A4 — unsourced trap ✅

| | |
|---|---|
| with the full table | `MEP-GAS-LV-400`, clearance, 50 mm measured against 400 mm required |
| rules removed | `MEP-GAS-LV-400`, `MEP-GAS-ANY-300` |
| clearance findings after removal | **0** |
| resolver verdict on an unsourced clearance | **`flagged_unsourced`**, move vector `(0, 0, 0)` |

Removing only the 400 mm rule was not enough, and finding that out is part of the
result: the 300 mm gas-to-anything wildcard still governs the pair. A table with
one rule removed is not a table with no rule.

## A5 — rebase ✅

Zone `Level 00|1_0` verified a 375 mm move. Zone `Level 00|0_0` then committed a
move that walks its own element onto the space the first zone had claimed.

| | |
|---|---|
| clash state path | `open → verified_conditional → proposed` |
| verified move | `(-375, 0, 0)` mm |
| neighbour's commit | `(-1875, 0, 0)` mm |
| zones rebased | `Level 00|0_0` |

> `boundary: no_neighbour_finding_worsened: move tightens 1 finding(s) across the boundary`

The monitors were genuinely re-run against the new branch heads. A proposal that
still held would have kept its verdict; this one no longer holds, so it went back.

## A6 — the original model is never written to ✅

| | |
|---|---|
| sha256 before | `30cc8484c103c25f867b…` |
| sha256 after a full run | **identical** |
| file size | unchanged |
| shown in the review package | yes, and in the UI header |

## A7 — version diff ✅

Two versions of one model with the same GlobalIds, one planted fix and one
planted regression.

| | |
|---|---|
| resolved | **1** |
| regressed | **1** |
| new | 0 |
| persisting | 0 |
| proposal score | 1 proposed, 1 resolved, rate **1.0** |

`regressed` is the one that is hard to earn: the pair had to be *measured clear*
in v1, not merely absent. A pair nobody looked at is `new`, and the difference
between "we checked it and it was fine" and "we never checked" is the difference
this bucket exists to preserve.

## A8 — deployment ✅ (the Render deploy itself is still owner-gated)

| | |
|---|---|
| `/health` returns 200 with the build sha | ✅ verified locally |
| database, store backend and reason reported | ✅ `local`, "no Speckle token configured" |
| vendored kit pin reported at `/health` | ✅ `f4f2bf1b…`, 15 files |
| exact geometry backend reported | ✅ true |
| image builds from a clean checkout | ✅ **verified in CI** |
| container serves `/health` with `build_sha == GITHUB_SHA` | ✅ **verified in CI** |
| Render blueprint deploys | ⛔ **owner-gated — needs a Render account** |

The container half runs in the `build-images` job of `.github/workflows/ci.yml` on
every push. Everything except the Render deploy is proven.

## A9 — coverage and mutation ✅

| | |
|---|---|
| coverage, agents + monitors | **96.5%** statement (floor: 85%) |
| mutation probes | **59 / 59 killed**, 0 survivors |
| control probe | behaved (suite stayed green on an inert edit) |

The probes are not decoration. The first run had **three survivors** — the retry
cap, ledger ordering, and vendored-kit drift were all breakable without a single
test noticing. `tests/unit/test_guards.py` exists entirely to close them, and
each test there says which probe it answers.

---

## What is not proven

- **No clearance rule has ever fired on a real building model here.** Both public
  fixtures lack the systems the seed rules name. The clearance path is exercised
  by constructed fixtures only.
- **Connectivity is unprovable on every real model tested.** Neither public model
  carries `IfcDistributionPort`. `connected_trap.ifc` exists to exercise the code
  that runs when ports are present; no real export has yet exercised it.
- **No real project has approved an access rule yet**, so that check reports
  `unprovable` on every real model here. A rule approved with
  `applies_to: access` turns it on (`tests/acceptance/test_project_rules.py`);
  the table in `tests/fixtures/` is labelled as having no authority.
- **The Speckle store has run against a self-hosted server only** (2.25.4, in
  `docker-compose.speckle.yml`), where it gives the same outcome as the local
  store on the constructed fixtures. No hosted Speckle workspace has been tried,
  and every number above was produced with the local store.

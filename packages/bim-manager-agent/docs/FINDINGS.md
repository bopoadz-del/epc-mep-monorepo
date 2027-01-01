# mep-judge findings (F1-F22)

Engineering findings recorded while the service was built. Each one is a fault the code
now handles; the paragraph under it says what was found and what changed. Run
identifiers and account-specific links from the original run log are omitted.

---

## F1 — the seed rule table cannot fire on any model, and fails silently
**Found:** running the kit's rule table against the kit's own loader for the
first time.

The loader infers an element's system from its name using a fixed hint list:
`electrical`, `drainage_storm`, `ventilation`, `potable_water`, and so on. The
seed rules are written against a different vocabulary: `gas_main`,
`electrical_lv`, `building`. There is **no hint for gas at all**. So on every
model, `find_applicable_rule` matches nothing, no finding is ever assigned a
required clearance, and the run reports a building with no clearance violations
because it never asked the question.

Nothing raises. The findings list is simply shorter, and a short findings list
reads exactly like good news.

**Handled:**
- `app/kit/systems.py` — a project-supplied alias table mapping name patterns
  onto the rule vocabulary. Naming only: **no alias can introduce, relax or
  invent a clearance distance.** Those still come from a cited rule or they do
  not exist.
- `unreachable_rules()` reports every rule whose systems are absent from the
  model. It is written to `model_version.stats.rules_never_applied`, logged as a
  warning on every ingest, and quoted in ACCEPTANCE A1.
- A malformed alias file raises rather than being skipped, so a project that
  meant to supply aliases and mistyped the filename does not silently get the
  behaviour of a project that supplied none.

**Still true:** on `schependomlaan_design.ifc` all three rules remain
unreachable, because the model genuinely contains no gas main. The run reports
hard clashes only, and says so.

## F2 — the pre-filter pad was sized by rules that could never fire
**Found:** measuring pair counts on the real fixture.

The pad is the widest clearance any loaded rule can demand. With the 5 m
building-to-gas rule loaded — against a model containing neither gas nor building
fabric — every bounding box was inflated by 5 m for a comparison that could not
happen.

| pad | pairs admitted |
|---|---|
| 0 m | 5,204 |
| 0.4 m | 18,270 |
| 5 m | **185,401** |

180,197 exact boolean tests whose only possible answer was "clear".

**Handled:** `applicable_rules()` filters to rules whose systems are actually
present before the pad is computed.

## F3 — structure-versus-structure pairs drowned the report
**Found:** same measurement. Schependomlaan is 1,364 structural elements to 73
MEP, so most pairs are wall-meets-slab — a structural coordination question, not
an MEP one. Reporting them buries the handful that belong to the MEP coordinator.

**Handled:** `candidate_pairs(require_mep=True)`. At least one side must be MEP.
5,204 → 80 admitted pairs, and the 7 real clashes are all still there.

## F4 — a hard clash asked for a 25 mm move however deep the overlap
**Found:** the rebase trap escalating a solvable clash.

For a clearance finding, triage severity is the shortfall — a length, and the
right number to move by. For a hard clash it is derived from penetration
*volume*, which is a fine ranking score and not a distance. Feeding it to the
resolver as one asked a 2 m³ overlap to be solved by a 2 m move and a thin deep
one by almost nothing. In practice `required_gap` was 0 and every candidate was
the 25 mm installation margin.

**Handled:** `backout_mm()` computes the least distance that
separates the two bounding boxes, along the axis of least overlap.

## F5 — the retry cap was spent on moves that could not work
**Found:** a solvable clearance violation escalating after three attempts.

The kit orders candidates by displacement. A unit diagonal is a hair shorter than
a unit axis move, so **every diagonal sorts ahead of the axis move of the same
size** — and a diagonal splits its displacement between two axes, separating less
along the one that is actually tight. With three monitored attempts, all three
went to candidates that geometrically could not achieve the gap.

**Handled:** `ZoneResolver._rank_candidates()` scores each candidate with a cheap
bounding-box prediction — does it achieve the required separation, and does it
land inside anything else in this zone — before an attempt is spent on it. The
prediction is not a verdict: whatever survives the ordering still goes through
all three monitors.

**Deliberately excluded from that prediction: the buffer.** Whether a move lands
in a neighbouring zone is the BoundaryMonitor's question. Scoring it here would
answer it with a cheap approximation and quietly rank the move last, so the real
check would never see the case it exists for.

## F6 — the SSE watchdog disconnected healthy clients
**Found:** writing the watchdog test.

It timed out on *silence*. A resolver run on a large model is mostly silence, so
a perfectly healthy browser would be cut off every two minutes. Worse, the case
it was meant to catch — a client that stopped reading — does not present as
silence at all: it blocks the generator at `yield`, so the idle branch is never
reached.

**Handled:** the watchdog now watches dropped frames, which is what a stalled
consumer actually produces. Silence heartbeats forever.

## F7 — ledger history came back in arbitrary order
**Found:** a test asserting a four-step state path.

`history()` ordered by timestamp then by a random UUID. Several transitions
routinely land in the same microsecond — a clash going `proposed` then `verified`
inside one resolver call — so the order was whatever the database felt like.
Which defeats the entire purpose of an append-only ledger.

**Handled:** a monotonic `seq` primary key; `history()` orders by it. A clock
that steps backwards no longer reorders history, and there is a test that steps
it backwards on purpose.

## F8 — `transition()` would have raised on every zone
**Found:** the first ledger test.

The schema calls the state column `status` on a zone and `state` on a clash, per
the specification. `transition()` defaulted to `state`, and every zone call
omitted the field — so the first zone transition in a real run would have raised
`AttributeError` mid-pipeline.

**Handled:** each model declares its own `LEDGER_FIELD`.

## F9 — ingest blanked a stored alias path
**Found:** the alias report reading `applied: 0` on a run that had aliases.

`ingest()` assigned `aliases_path` from its argument unconditionally, so calling
it without one erased a path already on the row. The resolver then re-loaded the
model with a different system vocabulary than the ingest had judged it with.

**Handled:** an argument overrides, otherwise the stored value stands; and
aliasing moved inside `load_model()` so every load of a version is identical.

## F10 — merged zones always scored zero congestion
**Found:** every zone priority reading 0.006 on the smoke run.

Congestion is measured per 6 m cell by the kit. Zoning merges cells and names the
result `0_0+2`, which is not a key the congestion map has ever seen — so the
lookup missed and every merged zone scored zero. The priority queue was flat, and
A1 requires it ordered by congestion.

**Handled:** `ZonePlan.member_cells` records the cells a zone was merged from,
and congestion sums over them.

## F11 — fixture GlobalIds were random, so the diff matched nothing
**Found:** A7 reporting `regressed: 0`.

The fixture builder minted a fresh GUID per element per run, so v1 and v2 shared
no element ids. `diff_versions` matched nothing, filed everything as new or
resolved, and appeared to work. Real authoring tools keep an element's GlobalId
across versions — that persistence is what makes a version diff possible at all.

**Handled:** GUIDs derive from the element name via uuid5.

## F12 — the vendor check called bytecode "drift"
**Found:** `--check` failing after the tests imported the kit.

`__pycache__` is produced by running the code, not by the pin.

**Handled:** the manifest excludes bytecode, and there is a test asserting it
still catches an edited, deleted or added source file.

## F13 — three mutation probes survived the first run
**Found:** `scripts/mutation_probes.py`.

The retry cap, ledger ordering and vendored-kit drift could all be broken without
a single test going red. The suite was green and three safety properties were
untested.

**Handled:** `tests/unit/test_guards.py`. Every test in it names the probe it
answers. 8/8 killed now.

---

## F14 — three CI faults, each of which made a check look like it had run
**Found:** the first three CI runs, after the code was already green locally.

1. **Every vendored block reported as edited in place.** Nothing was edited.
   `git archive` honours the local `core.autocrlf`, so `--sync` on Windows
   extracted and hashed CRLF while git stored and Linux checked out LF. The same
   commit produced two different locks depending on who ran the sync — and the
   failure looked exactly like tampering, which is the worst possible false
   positive for a check whose whole job is detecting tampering.
   **Fixed:** the pin normalises text to LF before hashing; `.gitattributes`
   marks `vendor/** -text` so git never transforms it in either direction.

2. **A1 silently skipped and the run still went green.** `fetch_fixtures.sh`
   failed with *Permission denied* — the executable bit does not survive a
   commit made on Windows — so the model was absent and pytest reported
   "106 passed, 1 skipped" in ten seconds. A skipped acceptance test is not a
   passed one.
   **Fixed:** CI invokes the script through `bash`, and a following step fails
   the build if the model is not on disk afterwards. The Infra-Plumbing URL was
   also 404ing against a stale path; corrected to the repo's `main` branch and
   its `<schema>/Simple-Scene/` layout.

3. **The coverage gate measured the whole application.** `check_coverage.py`
   joined every filename against every `<source>` root without checking the file
   existed there, so with three `--cov` roots `config.py` resolved as
   `app/agents/config.py`. It reported 83.1% across 37 files while claiming to
   measure the 10 in agents and monitors — and failed the build for the wrong
   reason.
   **Fixed:** a candidate only counts if the resolved path exists. Correctly
   scoped: **93.7%** in CI.

All three share a shape worth naming: the check appeared to run, produced a
number, and the number was about something else.

---

## F15 — most published clearance rules cannot be applied from IFC alone
**Found:** building the public rules table (H2), when the round-trip test stopped
producing a single acceptable proposal.

Nine separation rules were transcribed from public standards and wired in. The
suite immediately went red: every proposal on the small fixtures escalated. The
cause was not the resolver.

ASHRAE 62.1's 3 m figure governs an **outdoor air intake** against a **plumbing
vent terminal**. Encoded against the nearest available system categories it
becomes `ventilation ↔ drainage_foul` — three metres between every duct and every
drain in the building. On a fixture where a duct sits 150 mm from a drain,
nothing can satisfy it, so everything escalates.

It is not an isolated case. Checked one by one:

| rule | what it actually governs | why IFC cannot say |
|---|---|---|
| NEC 110.26(A) | working space at equipment *likely to require examination while energized* | the model does not mark which electrical elements those are |
| NEC 300.4(A)(1) | cables through bored holes in **wood** framing | neither the material condition nor the bored hole is in the model |
| NFPA 13 deflector | clearance to the top of **storage** | a model has no storage |
| SMACNA 457 mm | clear space at duct **access doors** | access doors are not identified |
| ASHRAE 62.1 | **outdoor intake** to **plumbing vent** | neither sub-type is inferable |

Seven of nine are withheld. Two survive — sprinkler-to-wall and
sprinkler-to-sprinkler — because both sides are element categories and the rule
carries no further condition.

**Handled:** `scope_inferable` per rule, `withheld_for_scope()` reporting each
withholding by name with its reason, and `rules_withheld_for_scope` in
`model_version.stats`. A mutation probe fails if the gate stops withholding.

**Why withhold rather than over-apply.** An over-broad rule produces findings
that look authoritative and are not — the same noise the kit was built to remove,
now wearing a citation, which makes it *harder* to argue with rather than easier.
A coordination engineer who is handed three hundred false clearance violations
carrying NFPA numbers stops reading the report, and is right to.

**Consequence for the target.** A06 asked for `clearance_findings ≥ 1` on
Schependomlaan from the public rules. That model has no sprinklers, so the two
applicable rules cannot fire, and every rule that *would* fire on it only fires
because its scope condition was discarded. The check was rewritten to assert what
is true and useful instead: the bilingual alias table reclassifies 13 elements
the English hint list cannot reach, and the withheld rules are each named with a
reason. **This service still finds hard clashes on that model and nothing else,
and it now explains precisely why in terms of the standards themselves.**

The unlock is not more rules. It is either a project specification with
project-specific separations, or IFC property sets rich enough to establish
scope — an `IfcDistributionControlElement` marked as a panel, an access door
identified, storage zones modelled.

## F16 — a killed mutation run left a sabotaged monitor on disk
**Found:** a probe run reporting `boundary_monitor_ignores_the_neighbour (anchor
missing -- probe is stale)`.

The anchor was not stale. An earlier probe run had been killed by a timeout
between applying its mutation and the `finally` that restores the file, so
`app/monitors/boundary.py` was sitting on disk with its comparison stubbed out to
`[], []` — the BoundaryMonitor was live and blind. The next run then reported it
as a *stale probe*, which is the mildest possible description of the situation.

Two commits nearly went out with a deliberately sabotaged safety monitor.

**Handled:** a `.mutation_in_flight` marker holding the original source is
written before each mutation and removed after restoring. On startup the harness
restores from any marker it finds, says what it repaired, and refuses to report a
result until re-run. A killed run is now loud instead of invisible.

## F17 — a file damaged on the way was judged on what was left of it
**Found:** damaging copies of a small model between its first and last line.

A copy that stops early lacks the closing mark and was refused. A file damaged in
the middle keeps both ends. Of 600 such copies, with bytes or lines cut out,
characters changed or a block zeroed, ifcopenshell refused 188; 213 came back with
fewer elements and no error, and the run reported on those as if they were the
building.

The library does write such damage to its log, but the log cannot be used: it is
one buffer for the whole process, so files opened at the same time are mixed up in
it, and it has ended the process when read while another file was being opened.

**Handled:** `eng_common.ifc.require_whole_model` reads the text of the file and
refuses it when it refers to entries it does not contain, holds one twice, has a
text or comment that never closes, zero bytes, a header without the name of its
schema (which ends the process inside ifcopenshell), text where an entry should begin,
or two values that visibly lack a comma between them. `open_model` also compares the
entries in the text with those the library took, which catches a type name with
one letter wrong. The run opens the model that way before the kit meshes it.

**The other half of the question** was which signs a sound file shows too. On
2,039 public IFC files, from Revit, ArchiCAD, Tekla and others, the check refuses
none. An earlier draft, which emptied the texts and searched the rest for `#12`
without the entry, refused 40 of them: apostrophes in comments, entries quoted in
comments, indented entries, an apostrophe written as `\S\'`, old Mac line ends.

**And it runs in the API,** on every upload, so it must not hold the API up. A
first version took 17 s over a hostile file of 150 KB; no search in it steps back
now, and each gives way to other requests as it goes. It is not free. While a
model of 47 MB is checked, other requests take about a tenth of a second and at
worst about a second. Models are checked one at a time, or each would hold its own
copy of the text, so uploads wait for each other: of three such models sent
together the last was answered after 11 s, where one alone takes 4 s, and a small
model sent beside them waited 10 s.

**Still true:** an entry nothing refers to can be lost without a trace, a changed
figure is still a figure, and an entry can lose a bracket, the `#` of a reference
or some of its commas and still read as an entry.

## F18 — elements without a shape were left out without a word
**Found:** looking for what F17 cannot catch.

The kit's loader passes over an element it can make no mesh of, and its docstring
says the caller must surface that count. This service is the caller, had a field
for it, and never filled it. On `schependomlaan_design.ifc` that hid 55 of 1,492
elements: 50 window frames, 4 roof upstands and a partition, all drawn as walls.

**Handled:** `load_model()` compares the elements in the file with those that were
meshed. `model_version.stats.elements_unjudged` counts and names the difference
and the ingest logs it. An element that is only the sum of its parts, such as a
roof made of slabs, is judged through them and not listed, if every part was
judged. A wall of blocks is listed: the kit does not look for its blocks.

## F19 — moves that were each safe were not safe together
**Found:** by an outside grader: two moves in one zone can both be accepted and
collide. Then by running random small rooms, making every accepted move, and
judging the building again.

Each move was judged against the model as it was loaded. The next one did not see
it, so two ducts could be sent to the same free place. Two clashes of one element
were solved twice: the moves on a branch add up, so a duct raised for one clash
and again for the other ended in the slab, and one moved to and fro ended where it
began. In 200 random rooms 18 ended with a new collision, and in 13 a clash that
read as accepted was still there.

A reviewer's decision did not reach the branches either. A rejected move stayed on
its branch, an edited one kept its old vector there and in the change set, and the
monitors of the zones beside it went on judging against both.

**Handled:** the monitors are given the building as it stands: the loaded model
with every committed move made. The resolver, the arbitration, a rebase and a
reviewer's edit all judge on that. A clash that is already gone gets a zero move.
An arbitrated move is committed to the branch of the zone that holds the element,
which is where the BoundaryMonitor looks for it. A move that is rejected, edited or
found not to hold is taken back by committing its opposite, and every accepted move
within reach of the element is judged again, until nothing changes. A clash that was
escalated in its turn and that a later move cleared is judged once more at the end,
and gets a zero move too. The change sets concerned are written again. The geometry
monitor and the access check now look as far as a move can reach, also where that is
beyond the buffer.

The same 200 rooms now end with no new collision and no accepted clash left
standing. Nor did one appear in 290 rooms after up to seven random reviews each.

Taking moves back made a review write to the branches, which roll back with nothing.
Two reviewers of this change showed what that does: a rejection sent twice at once,
or sent again after it had failed half-way, took a move back twice. So a review holds
the row of its model version from the start, and its moves are sent to the branches
at the very end, just before the ledger is committed. If anything fails, they are
undone and the change sets are put back.

**Still true:** a zone is approved on its own, and its moves may rest on moves of a
zone beside it that nobody has approved yet. If that zone is rejected afterwards,
the merged moves that no longer hold are reported, not undone. Their entries in the
change set say `no_longer_holds`, with the objections.

A model version that an earlier release arbitrated or reviewed can have branches that
do not match its accepted moves. An edit or a rejection there is refused with 409 and
the advice to upload the model again.

## F20 — the change set called unsolved clashes fully verified
**Found:** while testing F19.

`change_set.json` and the BCF comments knew two labels, `conditional` and `full`,
and everything that was not the first got the second. An escalated clash, for which
no move passed, left the building with "Every check of all three monitors passed
against this model", and was counted in `fully_verified`.

**Handled:** a third label, `none`, for a clash without an accepted move, and a
count of its own, `without_an_accepted_move`. A fourth, `no_longer_holds`, is for the
case in F19.

## F21 — rules that govern nothing were reported as satisfied
**Found:** by reading the evidence of the accepted moves on the one real building.

`clearances_satisfied` read "all 5 sourced rule(s) satisfied against 313 element(s)"
in a building where not one of the five governs anything (F1). That was reported once,
at ingest, as `rules_never_applied`, and each proposal still said the opposite.
`access_preserved` did the same with an access rule for systems that are not there.

The same five rules made every move be compared with everything within five metres
of the element, because one of them, for a gas main that is not in the building, asks
for that much.

**Handled:** a rule governs an element if it can apply to it and any other element
of the model, in any direction. `clearances_satisfied` and `access_preserved` are
`unprovable` when no loaded rule governs the element, and say so: "none of the 5
loaded rule(s) governs drainage_storm against anything in this model". A rule that
does govern is held to as before. The search for what a move could matter to goes as
far as the rules that govern the element, plus the length of the move. The clearance
check now looks that far as well, also beyond the zone and its buffer, as the access
check already did.

The run on the real building takes about 20 s instead of 166 s.

No clash of the real building or of the recorded runs ended differently. What changed
is that an accepted move is "fully verified" only if a clearance rule governs the
element, so a reviewer of a model like this one has a third check to acknowledge.

**Still true:** a rule for a system that is in the model, with nothing of it within
reach, passes: the distance really is larger than required.

## F22 — a drain was taken apart, and the verdict did not say so
**Found:** by looking at what the accepted moves do to the one real building. Two
clashes there were "solved" by sliding a piece 86 mm wide and 498 mm long 315 mm
sideways, out of the middle of a rainwater pipe of seven pieces.

Two things let it through:

- A move was of one element. Whatever is joined to it stayed where it was, and a run
  of joined pieces could not be judged as one. In a model with ports nearly every
  move was refused for that reason, and in one without ports none was.
- Without ports the check answered `unprovable`, which is right, and named nothing,
  so the engineer who had to acknowledge it was not told that a drain was coming apart.

**Handled:**
- A move can be of a run: `MonitorContext.with_gids` are the elements that go along,
  and all three monitors judge all of them. A recorded joint at the end of what moves
  is broken, and fails. A drain anywhere in it keeps its height. `app/kit/joints.py`
  finds the run of an element.
- Without a recorded joint, the pieces of the same system that meet the moved one in
  the file, and that it is moved away from, are named in the check and stay
  `unprovable`. Two pieces meet if they overlap or lie within the 1 mm that a joint
  may bear, a figure this monitor already used. In the real building 46 of the 47 pairs
  of services within 50 mm of each other do.

On the real building every clash ended as it did before, with the same move. The
pieces left behind are named on all of them. Both moves take a piece out of a pipe of
seven. Moved whole, one pipe runs into the building and is refused. The other gets clear
of the wall it is in with every piece kept.

**Still true:** the resolver proposes moves of one element, and a stored proposal holds
one. A run is judged when a caller asks for it. Pieces of different systems that meet
are never taken for a joint, so a pipe that meets a pump of another system is not named.

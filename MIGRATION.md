# MIGRATION — shared engineering library `eng_common` (lane L3)

`libs/common` (distribution `eng-common`, import `eng_common`) now holds the
engineering logic that ThreadForge (`packages/threadforge`) and mep-judge
(`packages/bim-manager-agent`) both perform. Both packages depend on it as a uv
workspace source (`eng-common = { workspace = true }`); mep-judge takes
`eng-common[ifc]`, ThreadForge takes `eng-common` in its core dependencies and
`eng-common[ifc]` through its own `ifc` extra.

The vendored kit `packages/bim-manager-agent/vendor/mep_coordination` is pinned
byte-for-byte by `VENDOR.lock` and is never edited here; it was re-pinned to a
newer upstream commit whose `ifc_loader.py` refuses a cut-off model. Where the kit has its own
copy of a shared job, the copy stays (it is upstream code) and only mep-judge's
own `app/` code moved to `eng_common`.

## 1. Moved symbols

| Old location(s) | New location | Notes |
|---|---|---|
| `threadforge/server.py: file_sha256(path)` (whole-file read; unused anywhere) | `eng_common.hashing.file_sha256` | old function deleted |
| `threadforge/dexpi_public.py: file_sha256(path)` (whole-file read) | `eng_common.hashing.file_sha256` | old function deleted; `tests/test_dexpi_m1.py` and `scripts/acceptance.py` (B05) import the new location |
| `threadforge/persist.py: register_artefact_row` inline `hashlib.sha256(path.read_bytes())` | `eng_common.hashing.file_sha256` | the artefact-registry digest is now streamed |
| mep-judge `app/api/routes.py` upload hash and `app/kit/engine.py` mesh-cache key, both via the kit's `app.blocks.ifc_loader.model_sha256` | `eng_common.hashing.file_sha256` | `vendor/.../ifc_loader.py: model_sha256` **stays** (pinned) and is still used inside the kit (`model_clone.py` before/after proof). Same algorithm, same 1 MiB chunks, same hex digest, so the ingest sha, the cache key and the clone proof keep agreeing; `tests/unit/test_api.py` asserts the kit's `model_sha256` equals the sha the API stores |
| mep-judge `app/kit/engine.py`: `import ifcopenshell; ifcopenshell.open(str(path))` | `eng_common.ifc.open_model` | |
| `threadforge/exporters/ifc_in.py`: `ifcopenshell.open` + ImportError hint | `eng_common.ifc.open_model` | ThreadForge maps `eng_common.ifc.IfcopenshellMissing` to its own `ImportError("... pip install 'threadforge[ifc]'")`, unchanged |
| `ifc_in.py: _identity, _matmul, _xform, _cross, _norm, _axis2_matrix, _world_matrix` | `eng_common.ifc.world_placement_matrix`, `eng_common.ifc.transform_point` (+ private helpers) | |
| `ifc_in.py: _iter_boxes, _iter_boxes_from_rep, _bbox_aabb` + the "box first, then geom" logic in `load_ifc_obstacles` | `eng_common.ifc.product_world_aabb` | |
| `ifc_in.py: _geom_aabb` (ifcopenshell.geom, world coords) | `eng_common.ifc.mesh_world_aabb`, `eng_common.ifc.world_geometry_settings` | |
| `ifc_in.py: Point3`, `AABB` type aliases | `eng_common.ifc.Point3`, `eng_common.ifc.AABB` | imported by `ifc_in` |
| `ifc_in.py: WALL_SUFFIXES = {.nwd,.rvt,.dgn,.dwg}` | `eng_common.cad_formats.PROPRIETARY_CAD_FORMATS`, `proprietary_cad_format()`, `refused_format_labels()` | |
| mep-judge `app/api/routes.py`: `name.endswith((".rvt",".nwd",".nwc"))` + inline instruction text | `eng_common.cad_formats.proprietary_cad_format()`, `IFC_EXPORT_INSTRUCTION` | |
| `threadforge/tables.py: NPS_OD_MM` | `eng_common.pipe_sizes.NPS_OD_MM` (read-only mapping) | `tables.py` imports it for its size ladders |
| `threadforge/tables.py: parse_nps_inch` | `eng_common.pipe_sizes.parse_nps_inch` | same name |
| `threadforge/tables.py: od_mm` | `eng_common.pipe_sizes.outside_diameter_mm` | callers in `tables`, `flexibility`, `mto`, `generators`, tests and `scripts/acceptance.py` (A12) updated |
| `threadforge/routing.py: bore_to_mm` (its own inch map and parser) | `eng_common.pipe_sizes.nominal_bore_mm` (+ strict `nominal_diameter_mm`, `NPS_DN_MM`, `UnknownPipeSize`) | callers in `routing`, `clash`, `generators` (PCF), `exporters/ifc` and tests updated |

No backward-compatible re-exports were left behind: every importer (source,
tests, scripts) was moved to the `eng_common` path.

`scripts/mutation_probes.py` P01 (ThreadForge) now mutates
`eng_common.pipe_sizes.NPS_OD_MM[6.0]` (by replacing the read-only table for the
duration of the probe) and must see `outside_diameter_mm('6"')` leave 168.3 —
the same mutant at its new location. One of mep-judge's probes
puts the old `ifcopenshell.open` back in the place of `open_model`; the others
target none of the moved code.

## 2. Behaviour: what was unified, what was kept, and why

| Case | ThreadForge before | mep-judge before | Chosen | Why |
|---|---|---|---|---|
| File hash | whole file in memory | 1 MiB chunks | 1 MiB chunks (`CHUNK_SIZE`) | identical digest; a 47 MB IFC no longer has to sit in memory |
| Refused CAD formats | `.nwd .rvt .dgn .dwg` | `.rvt .nwd .nwc` | union `.rvt .nwd .nwc .dwg .dgn`, case-insensitive on the final suffix | fix for both: ThreadForge handed `.nwc` to ifcopenshell (a parse error instead of a WALL); mep-judge answered `.dwg/.dgn` with the generic "expected a .ifc file" instead of the export instruction |
| What a refusal does | log one WALL line, return the empty obstacle dict (`wall: "cad_reader"`) | HTTP 422 `unprocessable_model` | **kept per package** | each is that package's contract; only the list and the instruction text are shared |
| Refusal text | `WALL: NWD/RVT/DGN/DWG ingest blocked — IFC4 only (<name>)` | `this service reads IFC. Export from the authoring tool first (Navisworks: File > Export > IFC; Revit: File > Export > IFC).` | mep-judge's instruction is `IFC_EXPORT_INSTRUCTION`, byte-identical. ThreadForge logs `WALL: DGN/DWG/NWC/NWD/RVT ingest blocked — IFC4 only (<name>). <instruction>` | mep-judge message unchanged; ThreadForge's WALL line now also says what to do, and lists `NWC` |
| `.ifc` gate in mep-judge | — | anything not ending `.ifc` → 422 "expected a .ifc file" | unchanged | |
| A cut-off or non-IFC file | handed to ifcopenshell | handed to ifcopenshell | refused by `eng_common.ifc.open_model` with `IncompleteModel` before it is opened | fix: ifcopenshell either ends the process with a segmentation fault or returns the elements that are left without a word, so a damaged model read as a smaller, cleaner one |
| A file damaged between its two ends | handed to ifcopenshell | handed to ifcopenshell | refused with `IncompleteModel`: by `require_whole_model` from the text alone (entries referred to and missing, held twice, texts or comments that never close, zero bytes, a header without the name of its schema, text where an entry should begin, two values that visibly lack a comma), and by `open_model` also when ifcopenshell passes over an entry. A file ifcopenshell itself refuses raises `UnreadableModel`, of which `IncompleteModel` is one kind | same fault as above, with both ends intact. The text check needs no geometry library, so mep-judge's API runs it on an upload before a worker opens the file |
| Text after the end mark | handed to ifcopenshell | handed to ifcopenshell | the end mark is looked for in the whole file; mep-judge puts this check in the place of the kit's own (`app/blocks/__init__.py`) | digital signatures follow the end mark; the first version of this check, and the kit's own, looked in the last 4 KB only |
| ifcopenshell missing | `ImportError("ifcopenshell is required for IFC-in — pip install 'threadforge[ifc]'")` | hard dependency | `eng_common.ifc.IfcopenshellMissing(ImportError)`; ThreadForge re-raises its own message | message unchanged |
| World-coordinate geometry settings | `settings.set("use-world-coords", True)` | (kit) `settings.set(settings.USE_WORLD_COORDS, True)`, warning if unavailable | `use-world-coords` **and** `convert-back-units` | both packages require ifcopenshell ≥ 0.9.0.post1, where the key always exists, so the kit's fallback branch has no case to serve here. `convert-back-units` keeps tessellated coordinates in the model's own length unit, the same unit as a stored `IfcBoundingBox` and the placement chain; before, ThreadForge's geom fallback returned SI metres while its box path returned model units, so a box-less product in a millimetre model came back 1000× too small. Fix. No ThreadForge fixture product takes the geom path (`pipe_rack.ifc` is all `IfcBoundingBox`), so no output changed |
| Geom fallback errors | any exception → product skipped | — | ifcopenshell's `RuntimeError` (cannot tessellate) or an empty/`None` shape → product skipped; anything else propagates | stops a programming error from silently reading as "no obstacle" |
| One settings object per load | new settings per product | — | `load_ifc_obstacles` builds one and passes it | no behaviour change |
| Pipe-size string parsing | two parsers: `tables.parse_nps_inch` and `routing.bore_to_mm` | — | one private parser behind `parse_nps_inch` and `nominal_bore_mm` | same normalisation (`"`, `''`, `DN`, `NB`, case), same fractions, same 30-inch/mm threshold, same defaults (NPS 4 / DN100) |
| NPS → DN | `bore_to_mm` map only for 1/2, 3/4, 1, 1-1/2, 2, 3, 4, 6, 8, 10, 12; any other inch size × 25.4; a decimal spelling (`"2.0"`) missed the map and gave 50.8 | — | full ASME B36.10M / ISO 6708 DN table (1/8 … 24) in `NPS_DN_MM`; off-table inch sizes still × 25.4 | fix: `"2.0"` = `"2"` = DN50, `2.5"` = DN65 (was 63.5), `24"` = DN600 (was 609.6), as PCF expects a DN bore. Every size the old map had maps to the same value |
| OD lookup off the table | nearest tabulated size | — | unchanged (`outside_diameter_mm`) | ThreadForge's contract |
| Unknown sizes | silent fallbacks | — | fallbacks kept in `parse_nps_inch` / `outside_diameter_mm` / `nominal_bore_mm`; the strict lookup `nominal_diameter_mm(nps)` raises `UnknownPipeSize` (a `KeyError`) | the lenient functions are ThreadForge's documented behaviour; the strict one is what `nominal_bore_mm` falls back from |

Measured effect: ThreadForge 188 → 192 tests (4 new refused-format cases),
mep-judge 168 → 171 (3 new refused-format cases), both `openapi.json` unchanged.

## 3. What stayed separate, and why

- **Clash judgement.** ThreadForge's analytic capsule/segment distance
  (`clash.py: segment_distance, capsule_capsule, capsule_aabb`) and the kit's mesh
  judgement (`geometry_engine.judge_pair`, `_min_distance`, boolean volume) are
  different models (penetration as a length vs a volume). Both stay where they are.
- **Clearance policy.** ThreadForge's fixed 25 mm soft clearance and 0.6 m access
  hemisphere vs mep-judge's cited-rule-only regime: a product decision, not a
  shared helper.
- **AABB helpers.** Same tuple layout, different operations: ThreadForge tests
  points/segments in a box (`routing._point_in_aabb`, `segment_aabb_distance`,
  `ifc_in.aabb_penetration_count`); mep-judge measures box-box gap
  (`ZoneResolver._box_gap`) and overlap depth (`zone_resolver.backout_mm`), and the
  kit tests padded box overlap. No two do the same job.
- **mm ↔ m conversions.** mep-judge's `/ 1000.0` sites each sit next to the unit
  they convert (move vectors in mm, geometry in m); a `mm_to_m` helper would add an
  import without removing any logic.
- **XML parsing.** ThreadForge parses untrusted input (defusedxml +
  `guards.reject_xml_bomb`); mep-judge only re-reads the BCF it wrote itself
  (`review_package.py`) and the kit validates its own export. Different trust
  levels; nothing to share until mep-judge accepts uploaded XML.
- **IFC element extraction.** ThreadForge's obstacle classes (`STRUCTURAL_IFC`,
  `EQUIPMENT_IFC`) and capsule construction stay in `ifc_in.py`; the kit's MEP and
  structural type lists, meshing (`ifc_loader.load_elements`) and system inference
  stay in the vendored kit.
- **Vendored copies.** `vendor/mep_coordination/ifc_loader.py: model_sha256` and
  its `geom.settings()` / `USE_WORLD_COORDS` code are upstream and pinned by
  `VENDOR.lock`; they cannot import `eng_common` and are left as they are.
- **Error schemas, auth, API-key hashing, health, SSE, audit, migrations.**
  Incompatible public contracts (see the inventory, O13–O19); out of scope for a
  shared engineering library.
- **String hashes.** `app/api/auth.hash_key`, `app/rules/requirement` and
  ThreadForge's in-memory upload/artefact digests hash strings or bytes already in
  memory, not files.

## 4. Images

Both images now build from the workspace root (ThreadForge's did not before):
`docker build -f packages/threadforge/Dockerfile .` and
`docker build -f packages/bim-manager-agent/Dockerfile .`. Each copies
`libs/common/src` and installs from `uv.lock`; `docker-compose.yml` and
`render.yaml` of ThreadForge point at the workspace root accordingly.

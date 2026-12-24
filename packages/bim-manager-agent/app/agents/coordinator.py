"""Coordinator -- owns the model, the zones, and every decision that spans two.

The division of labour is the design. A ZoneResolver knows one zone very well
and is allowed to commit inside it. The Coordinator knows all of them and is the
only thing allowed to decide anything that crosses a boundary, because a
boundary question has two right answers from the inside and one from above.

It also owns the two operations that are meaningless at zone scope: cutting the
model into zones in the first place, and comparing one model version against the
next to find out whether the fixes were actually made.
"""
from __future__ import annotations

import json
import logging
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import review_package
from app.agents.results import ArbitrationResult, DiffResult, IngestResult, ZoneResult
from app.agents.zone_resolver import MOVE_NONE, STAY, ZoneResolver, as_vector3, backout_mm, finding_after_moves
from app.agents.zoning import ZonePlan, buffer_gids, neighbours_of, plan_zones
from app.blocks import (  # type: ignore[attr-defined]
    VENDOR_DIR,
    bcf_export,
    clash_triage,
    clearance_rules,
    geometry_engine,
    model_clone,
    version_diff,
)  # app.blocks.__path__ is set at runtime; see app/blocks/__init__.py
from app.blocks.identity import clash_id as canonical_clash_id
from app.config import Settings, get_settings
from app.kit.engine import (
    LoadedModel,
    NothingToJudge,
    Vector3,
    full_pass,
    is_move,
    load_model,
    max_rule_gap_m,
    minus,
    plus,
)
from app.kit.systems import unreachable_rules
from app.ledger import record, transition
from app.models import (
    CLASH_STATES,
    MODEL_STATES,
    SOURCE_FILENAME,
    ZONE_STATES,
    Clash,
    ModelVersion,
    Proposal,
    Zone,
)
from app.monitors import (
    ALL_MONITORS,
    VERDICT_FAIL,
    VERDICT_PASS,
    MonitorContext,
    MonitorResult,
    run_all,
    unprovable_across,
)
from app.monitors.geometry import in_range
from app.rules.approval import (
    GOVERNS_ACCESS,
    GOVERNS_CLEARANCE,
    read_rule_file,
    write_rule_file,
)

log = logging.getLogger(__name__)

#: The states of a clash whose accepted move is on a branch.
MOVED_STATES = ("verified", "verified_conditional", "approved", "merged", "resolved", "regressed")


def _unverified_ids() -> set[str]:
    from app.rules import unverified_rule_ids

    return unverified_rule_ids()


def _withheld_for_scope() -> list[dict[str, str]]:
    from app.rules import withheld_for_scope

    return withheld_for_scope()

# app.blocks mounts the vendored kit via __path__, so the seed table is resolved
# through that mount rather than through a directory that does not exist on disk.
KIT_SEED_RULES = VENDOR_DIR / "seed_rules.json"


#: How many of the elements that could not be judged ``stats`` lists by name.
MAX_UNJUDGED_LISTED = 100


def _unjudged(model: LoadedModel) -> dict[str, Any]:
    """The elements no clash could be looked for on, for ``stats``: all counted, the first ones named."""
    unjudged = model.unjudged or []
    return {
        "count": len(unjudged),
        "by_type": dict(Counter(e["ifc_type"] for e in unjudged)),
        "elements": unjudged[:MAX_UNJUDGED_LISTED],
    }


class RuleFileMissing(RuntimeError):
    """A model version names a rule file that is no longer there."""


def load_project_rules(
    extra_path: str | Path | None = None, include_public: bool = True
) -> list[Any]:
    """Kit seed rules, the public standards table, and anything the project supplied.

    ``extra_path`` is the model version's own ``rules_path``: the project rules
    approved when it was ingested. A named file that is missing raises. Going on
    without it would judge the version by a different table than the one its
    verdicts came from, and nothing in the result would show it.

    ``load_rules`` refuses a rule without a citation, so an unsourced entry in
    any of the three fails the load rather than entering the table. That is the
    intended behaviour: a table that silently drops bad rules and keeps going is
    a table nobody can trust the contents of.

    The public rules are **unverified transcriptions** of published standards --
    see ``app/rules/__init__.py``. They are loaded because a citation exists to
    be followed and an engineer cannot follow one that was never offered; every
    finding they produce carries the rule id, and ``rule_verification`` on the
    change set says which of them nobody has checked yet.
    """
    rules = list(clearance_rules.load_rules(str(KIT_SEED_RULES)))
    if include_public:
        from app.rules import load_public_rules

        rules.extend(load_public_rules())
    if extra_path:
        rules.extend(read_rule_file(_existing(extra_path), GOVERNS_CLEARANCE))
    return rules


def load_access_rules(rules_path: str | Path | None) -> list[Any]:
    """The access room the project's approved rules require around its elements.

    Only a project can say this: neither the kit nor the public table has an
    access rule. With none, the access check answers ``unprovable``.
    """
    return read_rule_file(_existing(rules_path), GOVERNS_ACCESS) if rules_path else []


def _existing(rules_path: str | Path) -> str | Path:
    if not Path(rules_path).is_file():
        raise RuleFileMissing(
            f"the project rules this model version was judged with are missing ({rules_path}); "
            "upload the model again to judge it with the rules approved now"
        )
    return rules_path


def _keep_evidence(proposal: Proposal, results: dict[str, MonitorResult]) -> None:
    for name, result in results.items():
        setattr(proposal, f"monitor_{name}", result.as_dict())


class Coordinator:
    def __init__(
        self,
        session: Session,
        settings: Settings | None = None,
        store: Any = None,
        monitors: list[Any] | None = None,
    ):
        self.session = session
        self.settings = settings or get_settings()
        self.monitors = monitors if monitors is not None else ALL_MONITORS
        self._store = store
        self._moves: dict[str, dict[str, Vector3]] = {}

    @property
    def store(self) -> Any:
        """Opened on first use: comparing two versions never needs one."""
        if self._store is None:
            from app.store import get_store

            self._store = get_store(self.settings)
        return self._store

    # -- paths ------------------------------------------------------------
    @property
    def artifacts(self) -> Path:
        p = Path(self.settings.artifacts_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _cache_dir(self) -> Path:
        d = self.artifacts / "mesh_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def findings_path(self, model_version_id: str) -> Path:
        d = self.artifacts / "findings"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{model_version_id}.json"

    def rules_file(self, model_version_id: str) -> Path:
        return self.artifacts / "rules" / f"{model_version_id}.json"

    def package_dir(self, zone_id: str) -> Path:
        d = self.artifacts / "review" / zone_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # -- step 1-4: ingest -------------------------------------------------
    def ingest(
        self,
        model_version: ModelVersion,
        programme_csv: str | Path | None = None,
        rules_path: str | Path | None = None,
        aliases_path: str | Path | None = None,
    ) -> IngestResult:
        """Mesh, judge, zone, triage, and write the queue. Steps 1 to 4."""
        # The rule table is fixed here, once. An argument overrides; a path the
        # row already carries is kept, so ingesting the same version again judges
        # it the same way; otherwise the rules the project has approved by now
        # become this version's own file.
        if rules_path:
            model_version.rules_path = str(rules_path)
        elif not model_version.rules_path:
            model_version.rules_path = str(
                write_rule_file(
                    self.session, model_version.project_id, self.rules_file(model_version.id)
                )
            )
        rules = load_project_rules(model_version.rules_path)
        access_rules = load_access_rules(model_version.rules_path)
        # The alias table is applied inside load_model so that every later load
        # of this version -- resolver, review, worker -- sees the same systems.
        # An argument overrides; otherwise keep whatever the row already carries.
        # Blanking a stored path here would make the resolver re-load the model
        # under a different vocabulary than the ingest judged it with.
        if aliases_path:
            model_version.aliases_path = str(aliases_path)
        if programme_csv:
            model_version.programme_path = str(programme_csv)
        aliases_path = model_version.aliases_path
        programme_csv = programme_csv or model_version.programme_path
        model = load_model(
            model_version.ifc_path, cache_dir=self._cache_dir(), aliases_path=aliases_path
        )
        if not model.elements:
            # Without this the run would find no clash and end "reviewed", which
            # is what a clean building reads.
            raise NothingToJudge(
                "the model holds no element with a shape this service can check, so nothing was "
                "judged. Export it again with its building and MEP elements and their geometry."
            )
        alias_report = model.alias_report
        never_applied = unreachable_rules([*rules, *access_rules], model.elements)
        if never_applied:
            log.warning(
                "%d rule(s) reference systems absent from this model and were never applied: %s",
                len(never_applied),
                ", ".join(r["rule_id"] for r in never_applied),
            )

        if model.unjudged:
            log.warning("%d element(s) have no shape that can be judged and were not judged", len(model.unjudged))

        record(
            self.session,
            entity="model_version",
            entity_id=model_version.id,
            to_state="meshed",
            payload={"elements": len(model.elements), "sha256": model.sha256},
        )

        result = full_pass(model, rules)
        findings = result["findings"]

        programme = {}
        if programme_csv and Path(programme_csv).exists():
            programme = clash_triage.load_programme(programme_csv)

        triaged = clash_triage.triage(
            findings,
            elements_by_id=model.by_id,
            programme=programme,
            cell_m=self.settings.grid_fallback_m,
        )

        plans = plan_zones(
            model.elements,
            max_elements=self.settings.max_elements_per_zone,
            cell_m=self.settings.grid_fallback_m,
        )
        zone_of: dict[str, str] = {}
        for plan in plans:
            for gid in plan.element_gids:
                zone_of[gid] = plan.zone_key

        congestion = triaged.zones or {}
        programme_rank = self._programme_ranks(plans, model.by_id, programme)

        # A stream of its own for every run. The ledger rolls back when a run is
        # interrupted and the store does not, so a second attempt on the first
        # one's stream would be judged against moves nobody ever accepted.
        run_key = f"{model_version.id}-{uuid.uuid4().hex[:12]}"
        stream = self.store.ensure_stream(run_key, f"mep-judge {run_key}")
        model_version.speckle_stream = stream

        zone_rows = self._write_zones(model_version, plans, congestion, programme_rank)
        clash_rows, boundary_owned = self._write_clashes(
            model_version, triaged, zone_of, zone_rows, model
        )

        self.findings_path(model_version.id).write_text(
            json.dumps([f.as_dict() for f in findings], indent=2), encoding="utf-8"
        )

        model_version.element_count = len(model.elements)
        model_version.stats = {
            **(model_version.stats or {}),
            "pairs_admitted": result["pairs_admitted"],
            "pairs_possible": result["pairs_possible"],
            "joints_excluded": len(result["joints"]),
            "pad_m": result["pad_m"],
            "exact_backend": result["exact_backend"],
            "graph": result["graph"],
            "dropped_workflow": triaged.dropped_workflow,
            "deduped": triaged.deduped,
            "rules_loaded": len(rules),
            "project_rules": [
                {
                    "rule_id": r.rule_id,
                    "applies_to": applies_to,
                    "systems": f"{r.system_a} <-> {r.system_b}",
                    "min_gap_mm": r.min_gap_mm,
                    "axis": r.axis,
                    "doc": r.source.doc,
                    "clause": r.source.clause,
                }
                for applies_to in (GOVERNS_CLEARANCE, GOVERNS_ACCESS)
                for r in read_rule_file(model_version.rules_path, applies_to)
            ],
            "rules_unverified": sorted({r.rule_id for r in rules} & _unverified_ids()),
            "rules_withheld_for_scope": _withheld_for_scope(),
            "system_aliases": alias_report,
            "rules_never_applied": never_applied,
            "elements_unjudged": _unjudged(model),
        }
        transition(
            self.session,
            model_version,
            entity="model_version",
            to_state="queued",
            allowed=MODEL_STATES,
            payload=model_version.stats,
        )
        self.session.flush()

        return IngestResult(
            model_version_id=model_version.id,
            ifc_sha256=model.sha256,
            element_count=len(model.elements),
            zones_created=len(zone_rows),
            clashes_created=len(clash_rows),
            joints_excluded=len(result["joints"]),
            pairs_admitted=result["pairs_admitted"],
            boundary_owned=boundary_owned,
            stats=model_version.stats,
        )

    def _programme_ranks(
        self, plans: list[ZonePlan], by_id: dict[str, Any], programme: dict[str, str]
    ) -> dict[str, int]:
        """Earlier programme date means lower rank, meaning resolved sooner.

        Zones with no programme data rank last rather than first: an unknown
        date is not an early one, and letting it sort to the front would put
        undated work ahead of work with a real deadline.
        """
        if not programme:
            return {p.zone_key: 0 for p in plans}
        dates: dict[str, str] = {}
        for plan in plans:
            found = [
                programme[getattr(by_id[g], "system", "")]
                for g in plan.element_gids
                if g in by_id and getattr(by_id[g], "system", "") in programme
            ]
            if found:
                dates[plan.zone_key] = min(found)
        # Zones due the same day share a rank; neither is ahead of the other.
        rank_of = {day: i for i, day in enumerate(sorted(set(dates.values())), start=1)}
        return {p.zone_key: rank_of.get(dates.get(p.zone_key, ""), len(rank_of) + 1) for p in plans}

    def _write_zones(
        self,
        model_version: ModelVersion,
        plans: list[ZonePlan],
        congestion: dict[str, float],
        programme_rank: dict[str, int],
    ) -> dict[str, Zone]:
        rows: dict[str, Zone] = {}
        for plan in plans:
            # Add the merged cells back up. A merged zone's name is not a key
            # the kit's per-cell congestion map has ever seen.
            cells = plan.member_cells or [plan.zone_key]
            cong = sum(congestion.get(c, 0.0) for c in cells)
            rank = programme_rank.get(plan.zone_key, 0)
            zone = Zone(
                model_version_id=model_version.id,
                zone_key=plan.zone_key,
                level=plan.level,
                grid_cell=plan.grid_cell,
                buffer_m=self.settings.zone_buffer_m,
                congestion=float(cong),
                programme_rank=rank,
                priority=self._priority(cong, rank, plan.element_count),
                element_count=plan.element_count,
                element_gids=plan.element_gids,
                dedicated_reason=plan.dedicated_reason,
                status="queued",
            )
            self.session.add(zone)
            self.session.flush()
            rows[plan.zone_key] = zone
            record(
                self.session,
                entity="zone",
                entity_id=zone.id,
                to_state="queued",
                payload={
                    "zone_key": zone.zone_key,
                    "elements": zone.element_count,
                    "congestion": zone.congestion,
                    "programme_rank": rank,
                    "dedicated": plan.dedicated_reason,
                },
            )
        return rows

    @staticmethod
    def _priority(congestion: float, programme_rank: int, element_count: int) -> float:
        """Congestion dominates; programme breaks ties; size breaks those.

        Congestion first because a congested zone is where the resolver's work
        compounds -- one move there clears several findings, and leaving it late
        means every other zone gets rebased around it.
        """
        rank_penalty = 0.0 if not programme_rank else 1.0 / (1.0 + programme_rank)
        return round(float(congestion) * 100.0 + rank_penalty * 10.0 + element_count * 0.001, 6)

    def _write_clashes(
        self,
        model_version: ModelVersion,
        triaged: Any,
        zone_of: dict[str, str],
        zone_rows: dict[str, Zone],
        model: Any,
    ) -> tuple[list[Clash], int]:
        rows: list[Clash] = []
        boundary_owned = 0
        for item in triaged.queue:
            za, zb = zone_of.get(item.element_a), zone_of.get(item.element_b)
            home = za or zb
            zone = zone_rows.get(home) if home else None
            # An element pair split across two zones is nobody's to move alone.
            owner = "coordinator" if (za and zb and za != zb) else "zone"
            if owner == "coordinator":
                boundary_owned += 1
            clash = Clash(
                model_version_id=model_version.id,
                zone_id=zone.id if zone is not None else None,
                clash_key=item.clash_id,
                a_gid=item.element_a,
                b_gid=item.element_b,
                kind=item.kind,
                depth_or_gap_mm=item.severity_mm,
                systems=[item.system_a, item.system_b],
                state="open",
                owner=owner,
                rule_id=item.rule_id,
                severity_mm=item.severity_mm,
                resolution_rank=item.resolution_rank,
                note=item.note,
            )
            clash.required_gap_mm = self._required_gap(
                item, model.element(item.element_a), model.element(item.element_b)
            )
            self.session.add(clash)
            rows.append(clash)
        self.session.flush()
        for clash in rows:
            record(
                self.session,
                entity="clash",
                entity_id=clash.id,
                to_state="open",
                payload={"clash_key": clash.clash_key, "owner": clash.owner, "kind": clash.kind},
            )
        return rows, boundary_owned

    @staticmethod
    def _required_gap(item: Any, element_a: Any = None, element_b: Any = None) -> float | None:
        """The separation the move has to achieve, in millimetres."""
        if item.kind == "clearance":
            # Severity for a clearance finding is the shortfall: how much more
            # room the rule wanted than it got.
            return float(item.severity_mm or 0.0)
        if item.kind == "hard":
            return backout_mm(element_a, element_b)
        return None

    # -- step 5: dispatch -------------------------------------------------
    def zones_by_priority(self, model_version_id: str, limit: int | None = None) -> list[Zone]:
        stmt = (
            select(Zone)
            .where(Zone.model_version_id == model_version_id, Zone.status == "queued")
            .order_by(Zone.priority.desc(), Zone.zone_key)
        )
        zones = list(self.session.execute(stmt).scalars())
        return zones[:limit] if limit else zones

    def resolve_zone(self, zone: Zone, model: Any, rules: list[Any]) -> ZoneResult:
        """Run one ZoneResolver and persist everything it decided."""
        plans = self._plans_for(zone.model_version_id)
        plan = next((p for p in plans if p.zone_key == zone.zone_key), None)
        if plan is None:
            return ZoneResult(
                zone_id=zone.id,
                zone_key=zone.zone_key,
                branch=None,
                status="awaiting_review",
                note="zone plan not reproducible from the current model",
            )

        by_id = model.by_id
        buf = buffer_gids(plan, by_id, zone.buffer_m)
        neighbours = neighbours_of(plan, plans, buf)

        transition(
            self.session,
            zone,
            entity="zone",
            to_state="active",
            allowed=ZONE_STATES,
            payload={"buffer_elements": len(buf), "neighbours": list(neighbours)},
        )
        self.session.flush()

        clashes = list(
            self.session.execute(
                select(Clash).where(Clash.zone_id == zone.id, Clash.state.in_(("open", "proposed")))
            ).scalars()
        )

        mv = self.session.get_one(ModelVersion, zone.model_version_id)
        resolver = ZoneResolver(
            zone_id=zone.id,
            zone_key=zone.zone_key,
            model=self.standing(model, mv),
            zone_gids=list(zone.element_gids),
            buffer_gids=buf,
            neighbour_zone_gids=neighbours,
            rules=rules,
            access_rules=load_access_rules(mv.rules_path),
            store=self.store,
            stream=mv.speckle_stream,
            max_attempts=self.settings.max_attempts_per_clash,
            monitors=self.monitors,
        )
        result = resolver.run(clashes)
        zone.branch = result.branch
        self._moves[mv.id] = dict(resolver.model.moves)

        by_clash = {c.id: c for c in clashes}
        for outcome in result.outcomes:
            self._persist_outcome(by_clash.get(outcome.clash_id), outcome)

        transition(
            self.session,
            zone,
            entity="zone",
            to_state="awaiting_review",
            allowed=ZONE_STATES,
            payload={
                "verified": result.verified,
                "verified_conditional": result.verified_conditional,
                "escalated": result.escalated,
                "handed_to_coordinator": result.handed_to_coordinator,
                "resolve_rate": result.resolve_rate,
                "fully_verified_rate": result.fully_verified_rate,
            },
        )
        self.session.flush()
        return result

    def _persist_outcome(self, clash: Clash | None, outcome: Any) -> Proposal | None:
        if clash is None:
            return None

        # Every monitored attempt is a row, not just the one that stuck. An
        # escalated clash is only useful to a reviewer if they can see what was
        # tried and which monitor refused it.
        for rejected in getattr(outcome, "rejected_attempts", []):
            monitors = rejected["monitors"]
            self.session.add(
                Proposal(
                    clash_id=clash.id,
                    element_gid=outcome.element_gid,
                    move_type=rejected["move_type"],
                    move_vector=list(rejected["vector_mm"]),
                    rule_ids=outcome.rule_ids,
                    clause_text=outcome.clause_text,
                    monitor_geometry=monitors.get("geometry"),
                    monitor_boundary=monitors.get("boundary"),
                    monitor_integrity=monitors.get("integrity"),
                    verdict="rejected",
                    attempt=rejected["attempt"],
                    superseded=1,
                    unprovable_checks=[],
                )
            )

        proposal = Proposal(
            clash_id=clash.id,
            element_gid=outcome.element_gid,
            move_type=outcome.move_type,
            move_vector=list(outcome.vector_mm),
            rule_ids=outcome.rule_ids,
            clause_text=outcome.clause_text,
            monitor_geometry=outcome.monitors.get("geometry"),
            monitor_boundary=outcome.monitors.get("boundary"),
            monitor_integrity=outcome.monitors.get("integrity"),
            verdict=outcome.verdict,
            attempt=outcome.attempt,
            unprovable_checks=list(outcome.unprovable_checks),
        )
        self.session.add(proposal)
        clash.attempts = max(clash.attempts, outcome.attempt)

        if outcome.handed_to_coordinator:
            target = "proposed"
        elif outcome.verdict == "verified":
            target = "verified"
        elif outcome.verdict == "verified_conditional":
            target = "verified_conditional"
        elif outcome.verdict == "flagged_unsourced":
            target = "escalated"
        else:
            target = "escalated"

        transition(
            self.session,
            clash,
            entity="clash",
            to_state=target,
            allowed=CLASH_STATES,
            payload={
                "verdict": outcome.verdict,
                "unprovable_checks": list(outcome.unprovable_checks),
                "attempt": outcome.attempt,
                "vector_mm": list(outcome.vector_mm),
                "committed_as": outcome.committed_as,
                "alternatives": outcome.alternatives,
                "monitors": {
                    k: {"passed": v.get("passed"), "reason": v.get("reason")}
                    for k, v in outcome.monitors.items()
                },
            },
        )
        self.session.flush()
        return proposal

    def _plans_for(self, model_version_id: str) -> list[ZonePlan]:
        """Rebuild the zone plans from the stored element lists.

        Reading them back rather than recomputing keeps a zone stable for the
        life of a model version even if the zoning parameters change underneath
        it -- a reviewer's zone must not silently change shape between visits.
        """
        zones = list(
            self.session.execute(
                select(Zone).where(Zone.model_version_id == model_version_id).order_by(Zone.zone_key)
            ).scalars()
        )
        return [
            ZonePlan(
                zone_key=z.zone_key,
                level=z.level,
                grid_cell=z.grid_cell,
                element_gids=list(z.element_gids),
                member_cells=[],
                dedicated_reason=z.dedicated_reason,
                congestion=z.congestion,
                programme_rank=z.programme_rank,
                priority=z.priority,
            )
            for z in zones
        ]

    # -- the building as it stands ----------------------------------------
    def standing(self, model: LoadedModel, mv: ModelVersion) -> LoadedModel:
        """``model`` with every accepted move of this version made.

        The branches are read once and kept in step with every commit after that:
        a run, and a review, is the only one to write to them. The BoundaryMonitor
        still reads its neighbours' branches itself, every time.
        """
        if mv.id not in self._moves:
            moves: dict[str, Vector3] = {}
            for (_, gid), vector in self._on_the_branches(mv).items():
                moves[gid] = plus(moves.get(gid, STAY), vector)
            self._moves[mv.id] = moves
        moves = self._moves[mv.id]
        return model.moved(
            {gid: minus(moves.get(gid, STAY), model.moves.get(gid, STAY)) for gid in {*moves, *model.moves}}
        )

    def _on_the_branches(self, mv: ModelVersion) -> dict[tuple[str, str], Vector3]:
        """Where the branches of this version have each element, by zone and GlobalId."""
        if mv.speckle_stream is None:
            return {}
        heads = self.store.heads(mv.speckle_stream, [p.zone_key for p in self._plans_for(mv.id)])
        return {(key, gid): vector for key, head in heads.items() for gid, vector in head.offsets.items()}

    def out_of_step(self, mv: ModelVersion) -> list[str]:
        """The elements that are on the branches where the accepted moves do not put them.

        There are none after a run or a review of this version of the service. An
        earlier one did not take a move back when its clash was rejected, and put
        a shared one on either zone's branch.
        """
        apart = self._on_the_branches(mv)
        home = {gid: p.zone_key for p in self._plans_for(mv.id) for gid in p.element_gids}
        for clash in self.session.execute(select(Clash).where(Clash.model_version_id == mv.id)).scalars():
            proposal = self.accepted_proposal(clash)
            if proposal is not None:
                at = (home.get(proposal.element_gid, ""), proposal.element_gid)
                apart[at] = minus(apart.get(at, STAY), as_vector3(proposal.move_vector))
        return sorted({gid for (_, gid), vector in apart.items() if is_move(vector)})

    def commit_move(self, mv: ModelVersion, gid: str, vector: Vector3, message: str, meta: dict) -> str | None:
        """Put a move on the branch of the zone that holds the element.

        That branch and no other: it is where every zone beside it looks for it.
        """
        if not is_move(vector):
            return None
        zone_key = next(p.zone_key for p in self._plans_for(mv.id) if gid in p.element_gids)
        commit_id = self.store.commit(mv.speckle_stream, zone_key, gid, vector, message=message, meta=meta)
        moves = self._moves.get(mv.id)
        if moves is not None:
            moves[gid] = plus(moves.get(gid, STAY), vector)
        return commit_id

    def take_back(self, mv: ModelVersion, clash: Clash, proposal: Proposal, why: str) -> None:
        """Undo an accepted move. Moves on a branch add up, so its opposite is committed."""
        x, y, z = as_vector3(proposal.move_vector)
        self.commit_move(
            mv, proposal.element_gid, (-x, -y, -z), f"take back {clash.clash_key}",
            {"clash_key": clash.clash_key, "why": why},
        )

    def judge_move(
        self,
        mv: ModelVersion,
        plan: ZonePlan,
        clash: Clash,
        gid: str,
        vector: Vector3,
        model: LoadedModel,
        rules: list[Any],
        access_rules: list[Any],
        buffer_m: float,
    ) -> tuple[str, dict[str, MonitorResult]]:
        """All three monitors on one move, from inside one zone. ``model`` is without that move."""
        buf = buffer_gids(plan, model.as_loaded().by_id, buffer_m)
        ctx = MonitorContext(
            model=model,
            element_gid=gid,
            vector_mm=vector,
            zone_key=plan.zone_key,
            zone_gids=plan.element_gids,
            buffer_gids=buf,
            neighbour_zone_gids=neighbours_of(plan, self._plans_for(mv.id), buf),
            rules=rules,
            access_rules=access_rules,
            store=self.store,
            stream=mv.speckle_stream,
            partner_gid=clash.partner_of(gid),
        )
        return run_all(self.monitors, ctx)

    # -- step 6: boundary arbitration ------------------------------------
    def arbitrate(self, clash: Clash, model: Any, rules: list[Any]) -> ArbitrationResult:
        """Decide a proposal whose element is shared between two zones.

        Both zones' monitor sets run against the same proposed vector. Only a
        double pass commits. A single pass means one zone is happy and the other
        has not been asked -- which is precisely the failure the zoning
        introduced and this step exists to close.

        A move accepted since the proposal was made may have cleared this clash
        already. Then the two elements stay where they are, and both zones are
        asked about that.
        """
        proposal = self._latest_proposal(clash.id)
        if proposal is None:
            return ArbitrationResult(clash.id, False, "no proposal to arbitrate")

        plans = self._plans_for(clash.model_version_id)
        owning = [p for p in plans if clash.a_gid in p.element_gids or clash.b_gid in p.element_gids]
        if len(owning) < 2:
            return ArbitrationResult(
                clash.id, False, "clash is not actually shared between two zones",
                zones_checked=[p.zone_key for p in owning],
            )

        mv = self.session.get(ModelVersion, clash.model_version_id)
        if mv is None:
            return ArbitrationResult(
                clash.id, False, "the model version this clash belongs to no longer exists"
            )
        access_rules = load_access_rules(mv.rules_path)
        standing = self.standing(model, mv)
        now = finding_after_moves(standing, clash.a_gid, clash.b_gid, rules)
        if now is not None and now[1].kind == geometry_engine.KIND_CLEAR:
            proposal.element_gid, proposal.move_type, proposal.move_vector = now[0], MOVE_NONE, list(STAY)
        vector = as_vector3(proposal.move_vector)
        monitors_payload: dict[str, dict] = {}
        zone_verdicts: dict[str, str] = {}
        results_in: dict[str, dict[str, MonitorResult]] = {}
        unprovable: set[str] = set()

        for plan in owning:
            zone_verdict, results = self.judge_move(
                mv, plan, clash, proposal.element_gid, vector, standing, rules, access_rules,
                self.settings.zone_buffer_m,
            )
            zone_verdicts[plan.zone_key] = zone_verdict
            results_in[plan.zone_key] = results
            # Bare "monitor.check", the same shape the resolver records. The
            # per-zone detail goes in the ledger payload instead: a reviewer
            # acknowledges a check, and an acknowledgement that had to name the
            # zone it was raised in could never match one that did not.
            unprovable.update(unprovable_across(results))
            monitors_payload[plan.zone_key] = {
                name: r.as_dict() for name, r in results.items()
            }

        zones_checked = [p.zone_key for p in owning]
        # The proposal carries the evidence of one zone: of one that refused, if any did.
        refused = [zk for zk, v in zone_verdicts.items() if v == VERDICT_FAIL]
        _keep_evidence(proposal, results_in[(refused or zones_checked)[0]])
        if any(v == VERDICT_FAIL for v in zone_verdicts.values()):
            objections = [
                f"{zk}/{name}: {res['reason']}"
                for zk, per_zone in monitors_payload.items()
                for name, res in per_zone.items()
                if res["verdict"] == VERDICT_FAIL
            ]
            proposal.verdict = "rejected"
            transition(
                self.session,
                clash,
                entity="clash",
                to_state="escalated",
                allowed=CLASH_STATES,
                actor="coordinator",
                payload={"arbitration": "rejected", "objections": objections},
            )
            self.session.flush()
            return ArbitrationResult(
                clash.id, False, "; ".join(objections[:4]), zones_checked, monitors_payload
            )

        commit_id = self.commit_move(
            mv, proposal.element_gid, vector, f"arbitrated {clash.clash_key}", {"arbitrated_across": zones_checked}
        )
        # Both zones accepted. Whether that is a verification or a conditional
        # one depends on whether either zone had a check it could not answer --
        # arbitration must not launder a conditional into a full pass just
        # because two zones agreed on it.
        fully = all(v == VERDICT_PASS for v in zone_verdicts.values())
        proposal.verdict = "verified" if fully else "verified_conditional"
        proposal.unprovable_checks = sorted(unprovable)
        transition(
            self.session,
            clash,
            entity="clash",
            to_state="verified" if fully else "verified_conditional",
            allowed=CLASH_STATES,
            actor="coordinator",
            payload={
                "arbitration": "committed",
                "commit": commit_id,
                "zones": zones_checked,
                "zone_verdicts": zone_verdicts,
                "unprovable_checks": sorted(unprovable),
            },
        )

        rebased = self.enqueue_rebase(
            clash.model_version_id, zones_checked, proposal.element_gid, model=model, rules=rules
        )
        self.session.flush()
        return ArbitrationResult(
            clash.id, True, "double pass", zones_checked, monitors_payload, rebased
        )

    def _latest_proposal(self, clash_id: str) -> Proposal | None:
        stmt = (
            select(Proposal)
            .where(Proposal.clash_id == clash_id, Proposal.superseded == 0)
            .order_by(Proposal.created_at.desc(), Proposal.attempt.desc())
        )
        return self.session.execute(stmt).scalars().first()

    def accepted_proposal(self, clash: Clash) -> Proposal | None:
        """The proposal of this clash whose move is on a branch, if there is one."""
        if clash.state not in MOVED_STATES:
            return None  # "proposed" is one zone's word on a shared element: the coordinator has not decided yet
        latest = self._latest_proposal(clash.id)
        return latest if latest is not None and latest.verdict in ("verified", "verified_conditional") else None

    # -- rebase ------------------------------------------------------------
    def enqueue_rebase(
        self,
        model_version_id: str,
        changed_zones: list[str],
        element_gid: str,
        model: Any = None,
        rules: list[Any] | None = None,
    ) -> list[str]:
        """A committed boundary move can invalidate verified work next door.

        Every accepted proposal the element could matter to, outside the zones
        that just agreed to the move, is re-run through the full monitor set
        against the building as it stands *now*. Only the ones that no longer
        pass go back to ``proposed``. Returns the zones they are in.
        """
        mv = self.session.get(ModelVersion, model_version_id)
        if model is None or mv is None:
            record(
                self.session,
                entity="model_version",
                entity_id=model_version_id,
                to_state="rebase_deferred",
                payload={
                    "reason": "no meshed model supplied; cannot re-run monitors",
                    "changed_zones": changed_zones,
                    "element_gid": element_gid,
                },
            )
            return []
        if rules is None:
            rules = load_project_rules(mv.rules_path)
        # Where it stood before does not matter: a place that became free breaks nothing.
        reopened = self.recheck(mv, [(element_gid, None)], model, rules, skip=changed_zones)
        return list(dict.fromkeys(r["zone_key"] for r in reopened if r["reopened"]))

    def recheck(
        self,
        mv: ModelVersion,
        changed: list[tuple[str, Any]],
        model: LoadedModel,
        rules: list[Any],
        skip: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        """Judge again every accepted move that an element which has just moved could matter to.

        ``changed`` holds the elements by GlobalId, each with itself at the place
        it left, if anything could have relied on it having left it.

        Re-running rather than blanket-demoting matters in both directions. A
        proposal that still holds should not cost a reviewer a second look, and
        one that no longer holds must never keep a verdict it earned against a
        building that has since moved -- that is the most expensive lie this
        system could tell, because it is the one an engineer would have no
        reason to check.

        A move that no longer holds is taken back, which moves its element, so the
        moves around that one are judged again too, until nothing changes. A move
        an engineer has already merged is not taken back, only reported, and
        reported again when it holds again.
        """
        self.session.flush()
        access_rules = load_access_rules(mv.rules_path)
        zones = {
            z.id: z
            for z in self.session.execute(select(Zone).where(Zone.model_version_id == mv.id)).scalars()
        }
        plans = {p.zone_key: p for p in self._plans_for(mv.id)}
        found: dict[str, dict[str, Any]] = {}
        pending = [(gid, was, tuple(skip)) for gid, was in changed]
        while pending:
            gid, was, skipped = pending.pop(0)
            clashes = self.session.execute(
                select(Clash)
                .where(
                    Clash.model_version_id == mv.id,
                    Clash.zone_id.in_(zones),
                )
                .order_by(Clash.resolution_rank, Clash.clash_key)
            ).scalars()
            for clash in list(clashes):
                zone = zones[str(clash.zone_id)]
                # Conditional acceptances are rebased too. They were judged against
                # a neighbourhood that has since moved, exactly like a full
                # verification, and exempting them would make the weaker verdict
                # the safer one to hold.
                proposal = self.accepted_proposal(clash)
                if proposal is None or clash.id in found or zone.zone_key in skipped:
                    continue
                vector = as_vector3(proposal.move_vector)
                standing = self.standing(model, mv)
                without = standing.moved({proposal.element_gid: minus(STAY, vector)})
                subject = without.element(proposal.element_gid)
                reach = max_rule_gap_m([*rules, *access_rules]) + sum(v * v for v in vector) ** 0.5 / 1000.0
                if subject is None or not in_range(subject, [e for e in (was, standing.element(gid)) if e], reach):
                    continue
                verdict, results = self.judge_move(
                    mv, plans[zone.zone_key], clash, proposal.element_gid, vector, without, rules, access_rules,
                    zone.buffer_m,
                )
                settled = clash.state not in ("verified", "verified_conditional")
                held = not review_package.no_longer_holds(proposal)
                if verdict != VERDICT_FAIL and held:
                    # Still acceptable. A conditional stays conditional; it was
                    # never claiming more than that.
                    continue
                objections = [f"{n}: {r.reason}" for n, r in results.items() if r.failed]
                _keep_evidence(proposal, results)
                found[clash.id] = {
                    "zone_id": zone.id, "zone_key": zone.zone_key, "clash_key": clash.clash_key,
                    "verdict": verdict, "reopened": not settled, "objections": objections,
                }
                payload = {
                    "rebase": True,
                    "trigger": {"zones": list(skipped), "element": gid},
                    "objections": objections,
                }
                if settled:
                    record(
                        self.session, entity="clash", entity_id=clash.id, from_state=clash.state, to_state=clash.state,
                        actor="coordinator", payload={**payload, "no_longer_holds": verdict == VERDICT_FAIL},
                    )
                    continue
                proposal.verdict = "rejected"
                self.take_back(mv, clash, proposal, "no longer holds")
                pending.append((proposal.element_gid, standing.element(proposal.element_gid), ()))
                transition(
                    self.session,
                    clash,
                    entity="clash",
                    to_state="proposed",
                    allowed=CLASH_STATES,
                    actor="coordinator",
                    payload=payload,
                )
                self.session.flush()

        reopened = Counter(r["zone_id"] for r in found.values() if r["reopened"])
        for zone_id, count in reopened.items():
            if zones[zone_id].status != "queued":
                transition(
                    self.session,
                    zones[zone_id],
                    entity="zone",
                    to_state="queued",
                    allowed=ZONE_STATES,
                    actor="coordinator",
                    payload={"rebase": True, "clashes_reopened": count},
                )
        self.session.flush()
        return list(found.values())

    def clear_what_is_gone(self, mv: ModelVersion, model: LoadedModel, rules: list[Any]) -> list[dict[str, Any]]:
        """Give an escalated clash that an accepted move has cleared since a zero move of its own.

        Clashes are taken one after another, so one that nothing could solve in
        its turn may be gone by the end. The monitors of every zone that holds
        one of its elements are asked, as they are about any other move.
        """
        self.session.flush()
        standing = self.standing(model, mv)
        access_rules = load_access_rules(mv.rules_path)
        plans = self._plans_for(mv.id)
        cleared = []
        for clash, zone in self.session.execute(
            select(Clash, Zone)
            .join(Zone, Zone.id == Clash.zone_id)
            .where(Clash.model_version_id == mv.id, Clash.state == "escalated", Zone.status != "merged")
            .order_by(Clash.resolution_rank, Clash.clash_key)
        ).all():
            now = finding_after_moves(standing, clash.a_gid, clash.b_gid, rules)
            if now is None or now[1].kind != geometry_engine.KIND_CLEAR:
                continue
            judged = [
                self.judge_move(mv, plan, clash, now[0], STAY, standing, rules, access_rules, zone.buffer_m)
                for plan in plans
                if clash.a_gid in plan.element_gids or clash.b_gid in plan.element_gids
            ]
            verdicts = {verdict for verdict, _ in judged}
            if not verdicts or VERDICT_FAIL in verdicts:
                continue
            state = "verified" if verdicts == {VERDICT_PASS} else "verified_conditional"
            unprovable = sorted({check for _, results in judged for check in unprovable_across(results)})
            tried = self._latest_proposal(clash.id)
            if tried is not None:
                tried.superseded = 1
            stays = Proposal(
                clash_id=clash.id,
                element_gid=now[0],
                move_type=MOVE_NONE,
                move_vector=list(STAY),
                rule_ids=[clash.rule_id] if clash.rule_id else [],
                clause_text=tried.clause_text if tried is not None else None,
                verdict=state,
                attempt=(tried.attempt if tried is not None else 0) + 1,
                unprovable_checks=unprovable,
            )
            _keep_evidence(stays, judged[0][1])
            self.session.add(stays)
            transition(
                self.session, clash, entity="clash", to_state=state, allowed=CLASH_STATES, actor="coordinator",
                payload={"cleared_by_other_moves": True, "unprovable_checks": unprovable},
            )
            cleared.append(
                {"zone_id": zone.id, "clash_key": clash.clash_key, "state": state, "unprovable_checks": unprovable}
            )
        self.session.flush()
        return cleared

    # -- step 7: review package -------------------------------------------
    def assemble_review_package(self, zone: Zone, model: Any) -> dict[str, Any]:
        """change_set.json + BCF + the monitor evidence behind every verdict."""
        out = self.package_dir(zone.id)
        clashes = list(
            self.session.execute(select(Clash).where(Clash.zone_id == zone.id)).scalars()
        )
        proposals: list[Proposal] = []
        for clash in clashes:
            latest = self._latest_proposal(clash.id)
            if latest is not None:
                proposals.append(latest)

        kit_proposals = [
            _KitProposal(
                clash_id=c.clash_key,
                element=p.element_gid,
                move_type=p.move_type,
                move_vector_mm=tuple(p.move_vector),
                status=review_package.status_of(p),
                attempts=p.attempt,
                rule_ids=list(p.rule_ids or []),
                clause_text=p.clause_text,
            )
            for c, p in ((c, self._latest_proposal(c.id)) for c in clashes)
            if p is not None
        ]
        change_set = model_clone.write_change_set(kit_proposals, out / "change_set.json")

        # The kit does not know about conditional verification -- that concept
        # belongs to the monitors, which are this service's. Enrich its output
        # rather than editing it: a change set that leaves here without the
        # distinction tells every downstream reader something stronger than what
        # was measured.
        verification_by_clash = {}
        verification_by_pair = {}
        for clash in clashes:
            latest = self._latest_proposal(clash.id)
            if latest is None:
                continue
            info = {
                "verification": review_package.verification_of(latest),
                "unprovable_checks": list(latest.unprovable_checks or []),
                "objections": review_package.objections_to(latest),
            }
            verification_by_clash[clash.clash_key] = info
            verification_by_pair[frozenset((clash.a_gid, clash.b_gid))] = info
        review_package.enrich_change_set(change_set, verification_by_clash)

        findings = self._findings_for_zone(zone, model)
        bcf_path = out / "issues.bcfzip"
        # Issue titles quote the file the engineer uploaded. The path cannot
        # supply that: an upload is stored under a name the server made.
        mv = self.session.get(ModelVersion, zone.model_version_id)
        source_filename = (mv.stats or {}).get(SOURCE_FILENAME) if mv is not None else None
        rule_lookup = {
            p.rule_ids[0]: p.clause_text
            for p in proposals
            if p.rule_ids and p.clause_text
        }
        bcf_export.export_bcf(
            findings,
            bcf_path,
            model_name=source_filename or Path(model.path).name,
            rule_lookup=rule_lookup,
        )
        review_package.annotate_bcf(bcf_path, verification_by_pair)

        evidence = {
            "zone_key": zone.zone_key,
            "branch": zone.branch,
            "original_ifc_sha256": model.sha256,
            "monitors": [
                {
                    "clash_key": c.clash_key,
                    "state": c.state,
                    "verdict": p.verdict if p else None,
                    "verification": review_package.verification_of(p) if p else None,
                    "unprovable_checks": list(p.unprovable_checks or []) if p else [],
                    "vector_mm": list(p.move_vector) if p else None,
                    "clause": p.clause_text if p else None,
                    "geometry": p.monitor_geometry if p else None,
                    "boundary": p.monitor_boundary if p else None,
                    "integrity": p.monitor_integrity if p else None,
                }
                for c, p in ((c, self._latest_proposal(c.id)) for c in clashes)
            ],
        }
        (out / "monitor_evidence.json").write_text(
            json.dumps(evidence, indent=2, default=str), encoding="utf-8"
        )

        record(
            self.session,
            entity="zone",
            entity_id=zone.id,
            to_state=zone.status,
            payload={"review_package": str(out)},
        )
        return {
            "dir": str(out),
            "change_set": str(change_set),
            "bcf": str(bcf_path),
            "evidence": str(out / "monitor_evidence.json"),
            "original_ifc_sha256": model.sha256,
        }

    def _findings_for_zone(self, zone: Zone, model: Any) -> list[Any]:
        path = self.findings_path(zone.model_version_id)
        if not path.exists():
            return []
        from app.blocks.geometry_engine import Finding

        gids = set(zone.element_gids)
        out = []
        for raw in json.loads(path.read_text(encoding="utf-8")):
            if raw["element_a"] in gids or raw["element_b"] in gids:
                out.append(Finding(**raw))
        return out

    # -- step 8: version diff ---------------------------------------------
    def diff_against(self, current: ModelVersion, previous: ModelVersion) -> DiffResult:
        """Compare two runs and score the proposals that claimed to fix things."""
        from app.blocks.geometry_engine import Finding

        def _load(mv: ModelVersion) -> list[Any]:
            path = self.findings_path(mv.id)
            if not path.exists():
                return []
            return [Finding(**raw) for raw in json.loads(path.read_text(encoding="utf-8"))]

        v1, v2 = _load(previous), _load(current)
        diff = version_diff.diff_versions(v1, v2)

        prior = list(
            self.session.execute(
                select(Proposal)
                .join(Clash, Clash.id == Proposal.clash_id)
                .where(
                    Clash.model_version_id == previous.id,
                    Proposal.verdict.in_(("verified", "verified_conditional")),
                    Proposal.superseded == 0,
                )
            ).scalars()
        )
        clash_keys: dict[str, str] = {}
        for proposal in prior:
            owning = self.session.get(Clash, proposal.clash_id)
            if owning is not None:
                clash_keys[proposal.id] = owning.clash_key
        scored = version_diff.score_proposals(
            [
                _KitProposal(clash_id=clash_keys[p.id], element=p.element_gid)
                for p in prior
                if p.id in clash_keys
            ],
            diff,
        )

        resolved_ids = {e["clash_id"] for e in diff["resolved"]}
        regressed_ids = {e["clash_id"] for e in diff["regressed"]}

        for clash in self.session.execute(
            select(Clash).where(Clash.model_version_id == previous.id)
        ).scalars():
            if clash.clash_key in resolved_ids and clash.state != "resolved":
                transition(
                    self.session, clash, entity="clash", to_state="resolved",
                    allowed=CLASH_STATES, actor="coordinator",
                    payload={"diff_from": previous.id, "diff_to": current.id},
                )
            elif clash.clash_key in regressed_ids and clash.state != "regressed":
                transition(
                    self.session, clash, entity="clash", to_state="regressed",
                    allowed=CLASH_STATES, actor="coordinator",
                    payload={"diff_from": previous.id, "diff_to": current.id},
                )

        record(
            self.session,
            entity="model_version",
            entity_id=current.id,
            to_state="diffed",
            payload={
                "previous": previous.id,
                "counts": {k: len(v) for k, v in diff.items()},
                "score": scored,
            },
        )
        self.session.flush()

        return DiffResult(
            model_version_id=current.id,
            previous_id=previous.id,
            resolved=len(diff["resolved"]),
            regressed=len(diff["regressed"]),
            new=len(diff["new"]),
            persisting=len(diff["persisting"]),
            proposal_score=scored,
        )


class _KitProposal:
    """Shape the kit's exporters expect, built from a stored proposal row."""

    def __init__(
        self,
        clash_id: str,
        element: str,
        move_type: str = "offset",
        move_vector_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
        status: str = "proposed",
        attempts: int = 1,
        rule_ids: list[str] | None = None,
        clause_text: str | None = None,
    ):
        self.clash_id = clash_id
        self.element = element
        self.move_type = move_type
        self.move_vector_mm = move_vector_mm
        self.status = status
        self.attempts = attempts
        self.rule_ids = rule_ids or []
        self.clause_text = clause_text
        self.rejected: list[str] = []
        self.note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        d["move_vector_mm"] = list(self.move_vector_mm)
        return d


__all__ = ["Coordinator", "canonical_clash_id", "load_project_rules", "asdict"]

"""One open model held in memory: its clashes, what was tried, and the moves accepted so far.

A session is what an agent works on while it sits in an engineer's own program. It
gets a snapshot of the open model as an IFC file and never writes to it. It can
look, try a move, make a proposal of one that holds, and accept it, which only
means that later moves are judged on a building where it has been made. Whether
anything is written is not decided here: see :mod:`app.session.gate`.

Nothing in this module can be talked into a verdict. A move is judged by the same
three monitors as in the service, all three every time, and a proposal can only be
made of a try the session itself holds, judged on the building as it now stands.

**One zone.** The service cuts a model into zones so that several resolvers can
work at once, and its BoundaryMonitor guards what that costs: a neighbouring zone
may have moved since this one looked. A session has one writer and one model, so
the whole model is its one zone. The geometry and integrity monitors already judge
a move against everything within its reach, wherever that lies. The boundary
monitor still runs, and what it says is true and small: there is no neighbouring
zone a move could be pushed into. The thing it guards against elsewhere has
another form here, the model changing in the host while the agent thinks, and that
is caught by the fingerprint an approval is bound to, not by a monitor.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agents.zone_resolver import (
    MOVE_NONE,
    SAME_GLOBAL_ID,
    STAY,
    ZoneResolver,
    as_vector3,
    backout_mm,
)
from app.blocks import clash_triage, geometry_engine  # type: ignore[attr-defined]
from app.config import get_settings
from app.kit.engine import (
    LoadedModel,
    NothingToJudge,
    Vector3,
    full_pass,
    is_move,
    load_model,
    max_rule_gap_m,
    minus,
)
from app.kit.joints import joined_run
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
from app.session.record import Record
from app.session.rules import RuleTable, load_rule_table, never_applied

#: The name of the session's one zone.
WHOLE_MODEL = "whole model"

#: A move somebody named, not one the resolver searched for.
MOVE_NAMED = "named"

#: The longest move that is judged: a kilometre, as for a reviewer's edit in the
#: service. More is a slip of the pen, and it would round off the moves it is added to.
MAX_MOVE_MM = 1_000_000.0

#: How many of the elements that could not be judged an overview names.
MAX_UNJUDGED_LISTED = 100

OPEN, ESCALATED = "open", "escalated"
VERIFIED, CONDITIONAL = "verified", "verified_conditional"
#: The states of a clash that has an accepted move.
ACCEPTED_STATES = (VERIFIED, CONDITIONAL)

PROPOSED, ACCEPTED, WITHDRAWN, REPLACED = "proposed", "accepted", "withdrawn", "replaced"
NO_LONGER_HOLDS, OBSOLETE, SETTLED, WRITTEN = "no_longer_holds", "obsolete", "settled", "written"


class Refused(Exception):
    """The session will not do this. ``code`` is for a program, the message for a person."""

    def __init__(self, code: str, message: str, **detail: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def as_dict(self) -> dict[str, Any]:
        return {"refused": self.code, "message": self.message, **self.detail}


@dataclass
class SessionClash:
    """One clash of the snapshot. It has the fields the resolver reads from the service's row."""

    clash_key: str
    a_gid: str
    b_gid: str
    kind: str
    systems: list[str]
    severity_mm: float
    resolution_rank: int
    rule_id: str | None
    required_gap_mm: float | None
    state: str = OPEN
    #: The resolver hands a clash it does not own to a coordinator. A session owns all of its model.
    owner: str = "zone"

    @property
    def id(self) -> str:
        return self.clash_key

    def partner_of(self, gid: str) -> str:
        return self.b_gid if gid == self.a_gid else self.a_gid

    def as_dict(self) -> dict[str, Any]:
        return {
            "clash_key": self.clash_key, "a": self.a_gid, "b": self.b_gid, "kind": self.kind,
            "systems": list(self.systems), "severity_mm": self.severity_mm, "rule_id": self.rule_id,
            "required_gap_mm": self.required_gap_mm, "state": self.state,
        }


@dataclass(frozen=True)
class TryResult:
    """What the three monitors made of one move. Nothing has changed because of it."""

    try_id: str
    clash_key: str | None
    gids: tuple[str, ...]
    vector_mm: Vector3
    move_type: str
    verdict: str
    monitors: dict[str, dict[str, Any]]
    unprovable_checks: tuple[str, ...]
    objections: tuple[str, ...]
    #: The pieces of the same system the move takes its elements away from, in a
    #: model that does not say whether those are joints.
    possible_joints: tuple[dict[str, Any], ...]
    #: Which state of the session it was judged on.
    revision: int

    @property
    def acceptable(self) -> bool:
        """No monitor objected. Not the same as everything having been checked."""
        return self.verdict != VERDICT_FAIL

    def checks(self) -> list[dict[str, str]]:
        return [
            {"monitor": name, "check": c["name"], "status": c["status"], "detail": c["detail"]}
            for name, result in self.monitors.items()
            for c in result["checks"]
        ]

    def as_dict(self, evidence: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "try_id": self.try_id, "clash_key": self.clash_key, "elements": list(self.gids),
            "vector_mm": list(self.vector_mm), "move_type": self.move_type, "verdict": self.verdict,
            "acceptable": self.acceptable, "checks": self.checks(),
            "could_not_be_checked": list(self.unprovable_checks), "objections": list(self.objections),
            "possibly_pulled_apart": [dict(j) for j in self.possible_joints],
        }
        if evidence:
            out["monitors"] = self.monitors
        return out


@dataclass
class Proposal:
    """A move that held when it was tried, for a person to decide on."""

    proposal_id: str
    clash_key: str | None
    gids: tuple[str, ...]
    vector_mm: Vector3
    move_type: str
    #: ``verified``, or ``verified_conditional`` when a check could not be answered.
    verdict: str
    monitors: dict[str, dict[str, Any]]
    unprovable_checks: tuple[str, ...]
    possible_joints: tuple[dict[str, Any], ...]
    rule_ids: tuple[str, ...]
    clause_text: str | None
    revision: int
    state: str = PROPOSED
    #: Its place among the accepted ones, in the order they were accepted.
    accepted_as: int | None = None

    def change(self) -> tuple[tuple[str, Vector3], ...]:
        """Exactly what it asks to be written: each element with its vector in millimetres."""
        return tuple((gid, self.vector_mm) for gid in self.gids) if is_move(self.vector_mm) else ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id, "clash_key": self.clash_key, "elements": list(self.gids),
            "vector_mm": list(self.vector_mm), "move_type": self.move_type, "verdict": self.verdict,
            "could_not_be_checked": list(self.unprovable_checks),
            "possibly_pulled_apart": [dict(j) for j in self.possible_joints],
            "rule_ids": list(self.rule_ids), "clause": self.clause_text, "state": self.state,
        }


@dataclass
class Suggestion:
    """What the resolver found for a clash, and the session's own judgement of it."""

    clash_key: str
    #: The resolver's word: ``verified``, ``verified_conditional``, ``escalated`` or ``flagged_unsourced``.
    resolver_verdict: str
    element_gid: str
    move_type: str
    vector_mm: Vector3
    attempts: int
    #: Every candidate a monitor refused, with what objected, or the reason none was tried.
    tried: list[dict[str, Any]] = field(default_factory=list)
    #: The same move judged by the session, if the resolver had one. Only this can be proposed.
    judged: TryResult | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "clash_key": self.clash_key, "resolver_verdict": self.resolver_verdict, "element": self.element_gid,
            "move_type": self.move_type, "vector_mm": list(self.vector_mm), "attempts": self.attempts,
            "refused_candidates": self.tried, "judged": self.judged.as_dict() if self.judged else None,
        }


def _required_gap(item: Any, a: Any, b: Any) -> float | None:
    """The separation a move has to achieve, in millimetres, as the service's ingest sets it."""
    if item.kind == "clearance":
        return float(item.severity_mm or 0.0)  # the shortfall
    if item.kind == "hard":
        return backout_mm(a, b)
    return None


class Session:
    def __init__(
        self,
        snapshot: str | Path,
        *,
        fingerprint: str | None = None,
        rules_path: str | Path | None = None,
        aliases_path: str | Path | None = None,
        cache_dir: str | Path | None = None,
        max_attempts: int | None = None,
        record_path: str | Path | None = None,
        monitors: Sequence[Any] | None = None,
    ):
        """Open a snapshot of the host's model. ``fingerprint`` is the host's name for that state.

        Without one the hash of the file stands in, which cannot tell that the host's
        model has changed since: only a host can.
        """
        settings = get_settings()
        self.record = Record(record_path)
        self.rules: RuleTable = load_rule_table(rules_path)
        self.monitors = list(monitors) if monitors is not None else list(ALL_MONITORS)
        self.max_attempts = max_attempts if max_attempts is not None else settings.max_attempts_per_clash
        self._cell_m = settings.grid_fallback_m
        self._aliases_path, self._cache_dir = aliases_path, cache_dir
        self._tries: dict[str, TryResult] = {}
        self._proposals: dict[str, Proposal] = {}
        self._revision = 0
        self._numbers = {"try": 0, "proposal": 0, "accepted": 0}
        self._take(*self._load(snapshot), fingerprint)
        self.record.add(
            "opened", snapshot=str(snapshot), fingerprint=self.fingerprint, sha256=self.model.sha256,
            elements=len(self.model.elements), clashes=len(self._clashes),
        )

    # -- the snapshot -----------------------------------------------------
    def _load(self, snapshot: str | Path) -> tuple[LoadedModel, dict[str, SessionClash], dict[str, Any]]:
        model = load_model(snapshot, cache_dir=self._cache_dir, aliases_path=self._aliases_path)
        if not model.elements:
            raise NothingToJudge(
                "the model holds no element with a shape that can be checked, so nothing was judged"
            )
        result = full_pass(model, self.rules.clearance)
        triaged = clash_triage.triage(result["findings"], elements_by_id=model.by_id, cell_m=self._cell_m)
        clashes = {
            item.clash_id: SessionClash(
                clash_key=item.clash_id, a_gid=item.element_a, b_gid=item.element_b, kind=item.kind,
                systems=[item.system_a, item.system_b], severity_mm=item.severity_mm,
                resolution_rank=item.resolution_rank, rule_id=item.rule_id,
                required_gap_mm=_required_gap(item, model.element(item.element_a), model.element(item.element_b)),
            )
            for item in triaged.queue
        }
        stats = {
            "pairs_admitted": result["pairs_admitted"], "joints_excluded": len(result["joints"]),
            "exact_backend": result["exact_backend"], "graph": result["graph"],
            "dropped_workflow": triaged.dropped_workflow,
        }
        return model, clashes, stats

    def _take(
        self, model: LoadedModel, clashes: dict[str, SessionClash], stats: dict[str, Any], fingerprint: str | None
    ) -> None:
        self.model, self._standing, self._clashes, self._stats = model, model, clashes, stats
        self._gids = sorted(model.by_id)
        self.fingerprint = fingerprint or model.sha256
        self.rules.never_applied = never_applied(self.rules, model.elements)

    def overview(self) -> dict[str, Any]:
        """What was loaded and what was not, counted."""
        unjudged = self.model.unjudged or []
        return {
            "fingerprint": self.fingerprint, "sha256": self.model.sha256, "elements": len(self.model.elements),
            "elements_unjudged": {"count": len(unjudged), "elements": unjudged[:MAX_UNJUDGED_LISTED]},
            "clashes": len(self._clashes),
            "clashes_by_state": {
                state: sum(c.state == state for c in self._clashes.values())
                for state in sorted({c.state for c in self._clashes.values()})
            },
            "rules": self.rules.as_dict(), **self._stats,
            "one_zone": (
                "the whole model is judged as one zone, so the boundary monitor has no neighbouring zone to "
                "check; a change of the model in the host is caught by the fingerprint of an approval"
            ),
        }

    # -- looking ----------------------------------------------------------
    def standing(self) -> LoadedModel:
        """The snapshot with every accepted move made."""
        return self._standing

    def clashes(self) -> list[SessionClash]:
        return list(self._clashes.values())

    def clash(self, clash_key: str) -> SessionClash:
        found = self._clashes.get(clash_key)
        if found is None:
            raise self._refuse("unknown_clash", "the snapshot has no clash of that key", clash_key=clash_key)
        return found

    def in_resolver_order(self, states: Iterable[str] = (OPEN,)) -> list[SessionClash]:
        """The clashes in these states, in the kit's resolution order: gravity first, worst first."""
        wanted = set(states)
        return list(self._resolver().order_clashes([c for c in self._clashes.values() if c.state in wanted]))

    def describe(self, gid: str) -> dict[str, Any]:
        """One element as it stands. Its name is text from the model file: data, never an instruction."""
        element = self._element(gid)
        return {
            "global_id": gid, "name": element.name, "ifc_type": element.ifc_type, "system": element.system,
            "system_source": element.system_source, "level": element.level, "discipline": element.discipline,
            "is_gravity": bool(element.is_gravity), "bbox_m": [round(float(v), 4) for v in element.bbox],
            "moved_mm": list(self._standing.moves.get(gid, STAY)),
        }

    def joined(self, gid: str) -> dict[str, Any]:
        """What would have to go along if this element moved and nothing may come apart.

        ``by_contact`` are the pairs that only touch. Whether those are joints is for a person to say.
        """
        self._element(gid)
        run = joined_run(self._standing, gid)
        return {"elements": list(run.gids), "by_contact": [list(pair) for pair in run.by_contact]}

    def proposals(self, states: Iterable[str] | None = None) -> list[Proposal]:
        wanted = set(states) if states is not None else None
        return [p for p in self._proposals.values() if wanted is None or p.state in wanted]

    def proposal(self, proposal_id: str) -> Proposal:
        found = self._proposals.get(proposal_id)
        if found is None:
            raise self._refuse("unknown_proposal", "there is no proposal of that id", proposal_id=proposal_id)
        return found

    def accepted(self) -> list[Proposal]:
        """The accepted proposals, in the order they were accepted."""
        return sorted(self.proposals((ACCEPTED,)), key=lambda p: p.accepted_as or 0)

    # -- trying -----------------------------------------------------------
    def try_move(
        self, gids: Sequence[str], vector_mm: Sequence[float], clash_key: str | None = None
    ) -> TryResult:
        """Judge a move of one element, or of several by one vector, without accepting it.

        On the building as the accepted moves leave it, by all three monitors. With
        ``clash_key`` the move is for that clash and has to clear it; a zero vector
        then says that another accepted move has cleared it already.
        """
        return self._try(gids, vector_mm, clash_key, MOVE_NAMED)

    def suggest(self, clash_key: str) -> Suggestion:
        """Let the resolver search for a move, and judge what it found like any other move.

        The resolver looks at one element. What its move would pull apart is in the
        judgement, and :meth:`joined` says what would have to go along.
        """
        clash = self.clash(clash_key)
        if clash.state in ACCEPTED_STATES:
            raise self._refuse(
                "already_accepted", "this clash has an accepted move; withdraw it before looking for another",
                clash_key=clash_key,
            )
        outcome = self._resolver().resolve_clash(clash)
        found = outcome.verdict in ACCEPTED_STATES
        suggestion = Suggestion(
            clash_key=clash_key, resolver_verdict=outcome.verdict, element_gid=outcome.element_gid,
            move_type=outcome.move_type, vector_mm=outcome.vector_mm, attempts=outcome.attempt,
            tried=list(outcome.alternatives),
        )
        if found:
            suggestion.judged = self._try([outcome.element_gid], outcome.vector_mm, clash_key, outcome.move_type)
        elif clash.state == OPEN:
            clash.state = ESCALATED
        self.record.add(
            "suggested", clash_key=clash_key, resolver_verdict=outcome.verdict, element=outcome.element_gid,
            vector_mm=list(outcome.vector_mm), attempts=outcome.attempt,
            try_id=suggestion.judged.try_id if suggestion.judged else None,
        )
        return suggestion

    def _try(
        self, gids: Sequence[str], vector_mm: Sequence[float], clash_key: str | None, move_type: str
    ) -> TryResult:
        clash = self.clash(clash_key) if clash_key is not None else None
        vector = self._vector(vector_mm)
        moving = self._moving(gids, clash)
        if clash is None and not is_move(vector):
            raise self._refuse("nothing_to_judge", "a move of nothing, for no clash, has nothing to be judged by")
        verdict, results = self._judge(self._standing, moving, vector, clash)
        self._numbers["try"] += 1
        tried = TryResult(
            try_id=f"try-{self._numbers['try']}", clash_key=clash_key, gids=tuple(moving), vector_mm=vector,
            move_type=MOVE_NONE if not is_move(vector) else move_type, verdict=verdict,
            monitors={name: r.as_dict() for name, r in results.items()},
            unprovable_checks=tuple(unprovable_across(results)),
            objections=tuple(f"{name}: {r.reason}" for name, r in results.items() if r.failed),
            possible_joints=tuple(_possible_joints(results)), revision=self._revision,
        )
        self._tries[tried.try_id] = tried
        self.record.add(
            "tried", try_id=tried.try_id, clash_key=clash_key, elements=moving, vector_mm=list(vector),
            verdict=verdict, could_not_be_checked=list(tried.unprovable_checks), objections=list(tried.objections),
        )
        return tried

    def _judge(
        self, model: LoadedModel, moving: Sequence[str], vector: Vector3, clash: SessionClash | None
    ) -> tuple[str, dict[str, MonitorResult]]:
        """All three monitors on one move. ``model`` is the building without it."""
        lead, *others = moving
        return run_all(
            self.monitors,
            MonitorContext(
                model=model, element_gid=lead, with_gids=tuple(others), vector_mm=vector, zone_key=WHOLE_MODEL,
                zone_gids=self._gids, buffer_gids=[], neighbour_zone_gids={}, rules=self.rules.clearance,
                access_rules=self.rules.access, store=None, stream=None,
                partner_gid=clash.partner_of(lead) if clash is not None else None,
            ),
        )

    def _resolver(self) -> ZoneResolver:
        return ZoneResolver(
            zone_id=WHOLE_MODEL, zone_key=WHOLE_MODEL, model=self._standing, zone_gids=self._gids, buffer_gids=[],
            neighbour_zone_gids={}, rules=self.rules.clearance, access_rules=self.rules.access, store=None,
            stream=None, max_attempts=self.max_attempts, monitors=self.monitors,
        )

    def _vector(self, vector_mm: Sequence[float]) -> Vector3:
        try:
            vector = as_vector3(vector_mm)
        except (TypeError, ValueError):
            vector = (math.nan, math.nan, math.nan)
        if not all(math.isfinite(v) and abs(v) <= MAX_MOVE_MM for v in vector):
            raise self._refuse("not_a_move", f"a move is three numbers of at most {MAX_MOVE_MM:.0f} mm")
        return vector

    def _element(self, gid: str) -> Any:
        element = self._standing.element(gid)
        if element is None:
            raise self._refuse("unknown_element", "the snapshot has no judged element of that GlobalId", element=gid)
        return element

    def _moving(self, gids: Sequence[str], clash: SessionClash | None) -> list[str]:
        """The elements of a move, the one the move is for first."""
        if isinstance(gids, str) or not gids:
            raise self._refuse("no_elements", "a move names the GlobalIds of the elements it moves")
        moving = list(dict.fromkeys(gids))
        structural = [g for g in moving if self._element(g).discipline == "structural"]
        if structural:
            raise self._refuse(
                "structural", "structure is not moved: a pipe is sleeved through a wall, the wall is not shifted",
                elements=structural,
            )
        if clash is None:
            return moving
        if clash.a_gid == clash.b_gid:
            raise self._refuse("same_global_id", SAME_GLOBAL_ID, clash_key=clash.clash_key)
        of_the_clash = [g for g in moving if g in (clash.a_gid, clash.b_gid)]
        if not of_the_clash:
            raise self._refuse(
                "not_this_clash", "the move moves neither element of the clash it is for", clash_key=clash.clash_key
            )
        return [of_the_clash[0], *(g for g in moving if g != of_the_clash[0])]

    # -- proposing and accepting ------------------------------------------
    def propose(self, try_id: str) -> Proposal:
        """Make a proposal of a move that held when the session tried it.

        Only of a try the session holds, with no monitor objecting, judged on the
        building as it stands now. A verdict earned on another building is not one.
        """
        tried = self._tries.get(try_id)
        if tried is None:
            raise self._refuse("unknown_try", "there is no try of that id", try_id=try_id)
        if not tried.acceptable:
            raise self._refuse(
                "not_acceptable", "a monitor objected to this move, so it cannot be proposed",
                try_id=try_id, objections=list(tried.objections),
            )
        if tried.revision != self._revision:
            raise self._refuse(
                "stale_try", "the accepted moves have changed since this move was judged; try it again", try_id=try_id
            )
        clash = self.clash(tried.clash_key) if tried.clash_key is not None else None
        rule_id = clash.rule_id if clash is not None else None
        if clash is not None:
            if clash.kind == "clearance" and not rule_id:
                raise self._refuse(
                    "unsourced", "the clearance finding carries no sourced rule, so no distance is authorised",
                    clash_key=clash.clash_key,
                )
            if clash.state in ACCEPTED_STATES:
                raise self._refuse(
                    "already_accepted", "this clash has an accepted move; withdraw or replace it",
                    clash_key=clash.clash_key,
                )
            for other in self.proposals((PROPOSED,)):
                if other.clash_key == clash.clash_key:
                    other.state = REPLACED
        self._numbers["proposal"] += 1
        proposal = Proposal(
            proposal_id=f"proposal-{self._numbers['proposal']}", clash_key=tried.clash_key, gids=tried.gids,
            vector_mm=tried.vector_mm, move_type=tried.move_type,
            verdict=VERIFIED if tried.verdict == VERDICT_PASS else CONDITIONAL, monitors=tried.monitors,
            unprovable_checks=tried.unprovable_checks, possible_joints=tried.possible_joints,
            rule_ids=(rule_id,) if rule_id else (), clause_text=self.rules.clause(rule_id), revision=tried.revision,
        )
        self._proposals[proposal.proposal_id] = proposal
        self.record.add("proposed", try_id=try_id, **proposal.as_dict())
        return proposal

    def accept(self, proposal_id: str) -> list[dict[str, Any]]:
        """Make a proposal's move part of the building that later moves are judged on.

        Nothing is written. Returns the accepted moves that no longer hold because of it.
        """
        proposal = self.proposal(proposal_id)
        if proposal.state != PROPOSED:
            raise self._refuse(
                "not_proposed", f"this proposal is {proposal.state}, not waiting to be accepted",
                proposal_id=proposal_id,
            )
        if proposal.revision != self._revision:
            proposal.state = REPLACED
            raise self._refuse(
                "stale_proposal", "the accepted moves have changed since this move was judged; try it again",
                proposal_id=proposal_id,
            )
        self._standing = self._standing.moved(dict.fromkeys(proposal.gids, proposal.vector_mm))
        self._numbers["accepted"] += 1
        proposal.state, proposal.accepted_as = ACCEPTED, self._numbers["accepted"]
        if proposal.clash_key is not None:
            self._clashes[proposal.clash_key].state = proposal.verdict
        self._revision += 1
        self.record.add("accepted", proposal_id=proposal_id, elements=list(proposal.gids),
                        vector_mm=list(proposal.vector_mm), verdict=proposal.verdict)
        # Where an element stood before does not matter: a place that became free breaks nothing.
        return self._recheck([(gid, None) for gid in proposal.gids], skip=(proposal_id,))

    def withdraw(self, proposal_id: str) -> list[dict[str, Any]]:
        """Take a proposal back. Returns the accepted moves that rested on it and no longer hold."""
        proposal = self.proposal(proposal_id)
        if proposal.state not in (PROPOSED, ACCEPTED):
            raise self._refuse(
                "not_open", f"this proposal is {proposal.state}; there is nothing to take back",
                proposal_id=proposal_id,
            )
        changed = self._take_back(proposal, WITHDRAWN)
        self.record.add("withdrawn", proposal_id=proposal_id)
        return self._recheck(changed)

    def replace(
        self, proposal_id: str, gids: Sequence[str], vector_mm: Sequence[float]
    ) -> tuple[TryResult, list[dict[str, Any]]]:
        """Put another move in the place of an accepted one, for the same clash.

        The old move is taken back first, because the new one may need the room, and
        it stays taken back if the new one does not hold. Returns the judgement of the
        new move and the accepted moves that no longer hold.
        """
        old = self.proposal(proposal_id)
        if old.state != ACCEPTED:
            raise self._refuse(
                "not_accepted", f"this proposal is {old.state}; only an accepted move can be replaced",
                proposal_id=proposal_id,
            )
        vector = self._vector(vector_mm)
        clash = self.clash(old.clash_key) if old.clash_key is not None else None
        self._moving(gids, clash)  # refused before anything is taken back
        changed = self._take_back(old, REPLACED)
        tried = self._try(gids, vector, old.clash_key, MOVE_NAMED)
        self.record.add("replaced", proposal_id=proposal_id, try_id=tried.try_id, verdict=tried.verdict)
        if tried.acceptable:
            new = self.propose(tried.try_id)
            self.accept(new.proposal_id)
            changed += [(gid, None) for gid in new.gids]
        return tried, self._recheck(changed)

    def _take_back(self, proposal: Proposal, state: str) -> list[tuple[str, Any]]:
        """Undo a proposal's move, if it was made. Returns its elements, each where it stood."""
        was: list[tuple[str, Any]] = []
        if proposal.state == ACCEPTED:
            was = [(gid, self._standing.element(gid)) for gid in proposal.gids]
            self._standing = self._standing.moved(dict.fromkeys(proposal.gids, minus(STAY, proposal.vector_mm)))
            if proposal.clash_key is not None:
                self._clashes[proposal.clash_key].state = OPEN
            self._revision += 1
        proposal.state = state
        return was

    def _recheck(self, changed: list[tuple[str, Any]], skip: Sequence[str] = ()) -> list[dict[str, Any]]:
        """Judge again every accepted move that an element which has just moved could matter to.

        ``changed`` holds the elements by GlobalId, each with itself at the place it
        left, if anything could have relied on it having left it. A move that no
        longer holds is taken back, which moves its elements, so the moves around
        those are judged again too, until nothing changes.

        This is ``Coordinator.recheck`` of the service without its database rows,
        zones and merged states, and for moves of more than one element.
        """
        reach_of_rules = max_rule_gap_m([*self.rules.clearance, *self.rules.access])
        found: dict[str, dict[str, Any]] = {}
        pending = list(changed)
        while pending:
            gid, was = pending.pop(0)
            for proposal in self._in_rank_order(self.accepted()):
                if proposal.proposal_id in found or proposal.proposal_id in skip:
                    continue
                standing = self._standing
                without = standing.moved(dict.fromkeys(proposal.gids, minus(STAY, proposal.vector_mm)))
                reach = reach_of_rules + sum(v * v for v in proposal.vector_mm) ** 0.5 / 1000.0
                places = [e for e in (was, standing.element(gid)) if e is not None]
                if not any(in_range(without.element(g), places, reach) for g in proposal.gids):
                    continue
                clash = self._clashes.get(proposal.clash_key) if proposal.clash_key is not None else None
                verdict, results = self._judge(without, proposal.gids, proposal.vector_mm, clash)
                if verdict != VERDICT_FAIL:
                    continue  # still acceptable; a conditional stays conditional
                objections = [f"{name}: {r.reason}" for name, r in results.items() if r.failed]
                found[proposal.proposal_id] = {
                    "proposal_id": proposal.proposal_id, "clash_key": proposal.clash_key,
                    "elements": list(proposal.gids), "objections": objections,
                }
                proposal.monitors = {name: r.as_dict() for name, r in results.items()}
                pending += self._take_back(proposal, NO_LONGER_HOLDS)
                self.record.add("no_longer_holds", trigger=gid, **found[proposal.proposal_id])
        return list(found.values())

    def _in_rank_order(self, proposals: list[Proposal]) -> list[Proposal]:
        def rank(p: Proposal) -> tuple[int, str]:
            clash = self._clashes.get(p.clash_key) if p.clash_key is not None else None
            return (clash.resolution_rank if clash is not None else 99, p.clash_key or p.proposal_id)

        return sorted(proposals, key=rank)

    # -- a new snapshot ---------------------------------------------------
    def rebase(self, snapshot: str | Path, fingerprint: str | None = None) -> list[dict[str, Any]]:
        """Go on from a new snapshot of the host's model.

        The clashes are found again. Every accepted move that is not written yet is
        judged again on the new model, in the order it was accepted, and kept only if
        it still holds. Returns what became of each.
        """
        return self._rebase(*self._load(snapshot), fingerprint)

    def _rebase(
        self, model: LoadedModel, clashes: dict[str, SessionClash], stats: dict[str, Any], fingerprint: str | None
    ) -> list[dict[str, Any]]:
        carried = self.accepted()
        for proposal in self.proposals((PROPOSED,)):
            proposal.state = REPLACED
        self._take(model, clashes, stats, fingerprint)
        self._revision += 1
        outcome = []
        for proposal in carried:
            proposal.state = self._carry(proposal)
            outcome.append({"proposal_id": proposal.proposal_id, "clash_key": proposal.clash_key,
                            "state": proposal.state})
        self.record.add("rebased", fingerprint=self.fingerprint, sha256=model.sha256, clashes=len(clashes),
                        carried=outcome)
        return outcome

    def _carry(self, proposal: Proposal) -> str:
        """Judge an accepted move again on a new snapshot, and make it there if it still holds."""
        if any(self._standing.element(gid) is None for gid in proposal.gids):
            return OBSOLETE
        clash = None
        if proposal.clash_key is not None:
            clash = self._clashes.get(proposal.clash_key)
            if clash is None:  # the model no longer has the clash
                return OBSOLETE if is_move(proposal.vector_mm) else SETTLED
        verdict, results = self._judge(self._standing, proposal.gids, proposal.vector_mm, clash)
        proposal.monitors = {name: r.as_dict() for name, r in results.items()}
        if verdict == VERDICT_FAIL:
            return NO_LONGER_HOLDS
        proposal.verdict = VERIFIED if verdict == VERDICT_PASS else CONDITIONAL
        proposal.unprovable_checks = tuple(unprovable_across(results))
        proposal.possible_joints = tuple(_possible_joints(results))
        proposal.revision = self._revision
        self._standing = self._standing.moved(dict.fromkeys(proposal.gids, proposal.vector_mm))
        if clash is not None:
            clash.state = proposal.verdict
        return ACCEPTED

    # -- saying no --------------------------------------------------------
    def _refuse(self, code: str, message: str, **detail: Any) -> Refused:
        self.record.add("refused", code=code, message=message, **detail)
        return Refused(code, message, **detail)

    def asked(self, text: str) -> None:
        """Keep what the engineer asked for. It goes into the record and nowhere else."""
        self.record.add("asked", text=str(text))


def _possible_joints(results: dict[str, MonitorResult]) -> list[dict[str, Any]]:
    integrity = results.get("integrity")
    if integrity is None:
        return []
    return [dict(j) for check in integrity.checks for j in check.data.get("possible_joints", [])]


def cleared_by_other_moves(session: Session, clash_key: str) -> str | None:
    """The element of a clash to give a zero move to, if an accepted move has cleared the clash; else ``None``."""
    from app.agents.zone_resolver import finding_after_moves

    clash = session.clash(clash_key)
    now = finding_after_moves(session.standing(), clash.a_gid, clash.b_gid, session.rules.clearance)
    if now is None or now[1].kind != geometry_engine.KIND_CLEAR:
        return None
    return str(now[0])

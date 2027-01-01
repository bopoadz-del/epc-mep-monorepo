"""GeometryMonitor -- does the moved element still fit where it now is?

Re-judges the moved element against every element in its own zone plus the
buffer, and everything beyond them that a long move could reach, through the
same ``geometry_engine`` that condemned the original clash.
Using the same engine is the point: a resolver that proposed moves against one
notion of "clash" and verified them against another would be marking its own
homework with a different rubric.

The test is comparative, not absolute. A congested zone can contain clashes this
move was never meant to fix, and failing a proposal for a problem it did not
create would stall the queue on the first crowded riser. So the monitor fails
only on findings that are *new or worse* than the baseline measured before the
move -- and, once other moves have been accepted, than the file it all began with.
"""
from __future__ import annotations

from app.blocks import geometry_engine
from app.blocks.identity import clash_id
from app.kit.engine import translated
from app.monitors.base import FAIL, PASS, Check, Monitor, MonitorContext, MonitorResult

ACTIVE_KINDS = (geometry_engine.KIND_CLASH, geometry_engine.KIND_CLEARANCE)

# A move must not make an existing gap measurably tighter. The tolerance keeps
# floating-point noise in mesh translation from being reported as degradation.
WORSENING_TOLERANCE_MM = 1.0


def rules_for(ctx: MonitorContext, element, rules=None) -> list:
    """The rules that govern this element against anything else in the model.

    A rule for systems that are not there, or for one direction only, is never
    applied to any pair. Having it loaded says nothing about the element.
    """
    others = {getattr(e, "system", None) for e in ctx.model.elements if e.global_id != element.global_id}
    return [
        rule
        for rule in (ctx.rules if rules is None else rules)
        if rule.matches_axis("any") and any(rule.matches_pair(element.system, other) for other in others)
    ]


def reach_m(ctx: MonitorContext, element, rules=None) -> float:
    """How far from where ``element`` stands this move of it could matter, in metres.

    The widest clearance any rule can demand of it, plus the length of the move
    itself. Anything further away cannot be reached by this displacement and
    cannot be governed by any rule once it is reached. ``rules`` are the ones to
    be judged by, when they are not the clearance rules.
    """
    widest = max((r.min_gap_mm for r in rules_for(ctx, element, rules)), default=0.0) / 1000.0
    travel = sum(v * v for v in ctx.vector_mm) ** 0.5 / 1000.0
    return widest + travel


def _rule_for(rules, a, b):
    from app.blocks.clearance_rules import find_applicable_rule

    return find_applicable_rule(rules, getattr(a, "system", None), getattr(b, "system", None), "any")


def in_range(subject, others, pad_m: float) -> list:
    """The elements a move could plausibly interact with.

    An exact boolean against an element forty metres away costs the same as one
    against a touching pair and can only ever answer "clear". The full pass has
    always pre-filtered on padded boxes; the monitors did not, and once the rule
    table grew enough to produce seventy-five clashes on a real model that turned
    a run into a quarter of a million boolean operations.

    The subset is chosen ONCE from the element's original position, with the pad
    widened by the move itself, so the before and after judgements compare the
    same set. Choosing it separately for each would let a move drag a new element
    into the "after" set and out of the "before" set, and the comparison would
    report an introduced finding that was really a filtering artefact.
    """
    from app.blocks import geometry_engine as engine

    if not subject.bbox:
        return list(others)
    kept = []
    for other in others:
        if other is None or not other.bbox:
            kept.append(other)
            continue
        if engine.aabb_overlaps(subject.bbox, other.bbox, pad=pad_m):
            kept.append(other)
    return kept


def moved_together(ctx: MonitorContext) -> dict[str, list[str]]:
    """For a monitor's evidence: what it judged, when that is more than one element."""
    gids = ctx.moving_gids()
    return {"moved_together": gids} if len(gids) > 1 else {}


def in_reach(ctx: MonitorContext, element, rules=None) -> list:
    """Everything this move of ``element`` could matter to, in the zone and its buffer and beyond.

    The buffer is measured from the zone, and a long move can end beyond it. What
    moves along is not among it: nothing changes between the two.
    """
    along = set(ctx.moving_gids())
    others = [other for gid, other in sorted(ctx.model.by_id.items()) if gid not in along]
    return in_range(element, others, reach_m(ctx, element, rules))


def judge_against(subject, others, rules) -> dict[str, geometry_engine.Finding]:
    """Judge one element against many, keyed by canonical clash id."""
    out = {}
    for other in others:
        if other is None or other.global_id == subject.global_id:
            continue
        rule = _rule_for(rules, subject, other)
        finding = geometry_engine.judge_pair(
            subject.global_id,
            other.global_id,
            subject.mesh,
            other.mesh,
            required_clearance_m=(rule.min_gap_mm / 1000.0) if rule else None,
            rule_id=rule.rule_id if rule else None,
            category_a=getattr(subject, "system", None),
            category_b=getattr(other, "system", None),
        )
        out[clash_id(subject.global_id, other.global_id)] = finding
    return out


def _severity_mm(finding) -> float:
    """How bad this finding is, in millimetres, larger being worse.

    Penetration and shortfall are different measurements, so they are not
    compared against each other -- only ever against the same kind from the
    baseline for the same pair.
    """
    if finding.kind == geometry_engine.KIND_CLASH:
        vol = finding.penetration_volume_m3
        return float(vol * 1e9) if vol else 1.0
    if finding.kind == geometry_engine.KIND_CLEARANCE:
        required = finding.required_clearance_m or 0.0
        actual = finding.distance_m if finding.distance_m is not None else 0.0
        return max(0.0, (required - actual) * 1000.0)
    return 0.0


def compare(baseline: dict, after: dict) -> tuple[list[dict], list[dict]]:
    """Return (introduced, worsened) findings relative to the baseline."""
    introduced, worsened = [], []
    for cid, finding in after.items():
        if finding.kind not in ACTIVE_KINDS:
            continue
        before = baseline.get(cid)
        if before is None or before.kind not in ACTIVE_KINDS:
            introduced.append(
                {
                    "clash_id": cid,
                    "kind": finding.kind,
                    "method": finding.method,
                    "distance_m": finding.distance_m,
                    "penetration_volume_m3": finding.penetration_volume_m3,
                    "was": before.kind if before is not None else "not measured",
                }
            )
            continue
        if before.kind != finding.kind:
            # clearance -> clash is a degradation of kind, not of degree.
            if finding.kind == geometry_engine.KIND_CLASH:
                worsened.append({"clash_id": cid, "from": before.kind, "to": finding.kind})
            continue
        delta = _severity_mm(finding) - _severity_mm(before)
        if delta > WORSENING_TOLERANCE_MM:
            worsened.append(
                {"clash_id": cid, "kind": finding.kind, "worse_by_mm": round(delta, 3)}
            )
    return introduced, worsened


class GeometryMonitor(Monitor):
    name = "geometry"

    @staticmethod
    def _clears(ctx: MonitorContext, moved) -> list[Check]:
        """Whether the clash the move was made for is gone.

        A move can worsen nothing, touch nothing new, and still leave its own
        clash standing.
        """
        partner = ctx.model.element(ctx.partner_gid) if ctx.partner_gid else None
        if partner is None:
            return []
        if partner.global_id in ctx.moving_gids():  # it goes along, and the clash with it
            partner = translated(partner, ctx.vector_mm)
        (finding,) = judge_against(moved, [partner], ctx.rules).values()
        left = finding.kind in ACTIVE_KINDS
        return [
            Check(
                "clash_cleared",
                FAIL if left else PASS,
                f"the two elements still {'overlap' if finding.kind == geometry_engine.KIND_CLASH else 'sit too close'}"
                if left
                else "the two elements are apart",
                {"with": partner.global_id, "kind": finding.kind, "distance_m": finding.distance_m},
            )
        ]

    def run(self, ctx: MonitorContext) -> MonitorResult:
        missing = ctx.missing()
        if missing:
            return MonitorResult.from_checks(self.name, missing)

        moving = ctx.moving()
        given = ctx.baseline.get("geometry")
        before: dict[str, geometry_engine.Finding] = given or {}
        after: dict[str, geometry_engine.Finding] = {}
        drawn: dict[str, geometry_engine.Finding] = {}
        met: set[str] = set()
        moves, file = ctx.model.moves, ctx.model.as_loaded()
        for element in moving:
            others = in_reach(ctx, element)
            met.update(o.global_id for o in others)
            if given is None:
                before = before | judge_against(element, others, ctx.rules)
            after |= judge_against(translated(element, ctx.vector_mm), others, ctx.rules)
            if moves:
                # Something may stand by now where this element stood in the file. Leaving
                # the two in each other is then nothing new, and still nobody's to accept.
                # Two that move along together stay as they stand, in each other or not.
                along = [m for m in moving if m is not element]
                together = judge_against(element, along, ctx.rules)
                before, after = before | together, after | together
                there = [o for o in [*others, *along] if o.global_id in moves or element.global_id in moves]
                drawn |= judge_against(
                    file.element(element.global_id), [file.element(o.global_id) for o in there], ctx.rules
                )

        introduced, worsened = compare(before, after)
        if moves:
            for found, against_the_file in zip((introduced, worsened), compare(before | drawn, after), strict=True):
                known = {f["clash_id"] for f in found}
                found.extend(f for f in against_the_file if f["clash_id"] not in known)

        checks = [
            *self._clears(ctx, translated(moving[0], ctx.vector_mm)),
            Check(
                "no_new_clash",
                FAIL if introduced else PASS,
                (
                    f"move introduces {len(introduced)} finding(s) not present before"
                    if introduced
                    else f"no new finding against {len(met)} element(s) within reach"
                ),
                {"introduced": introduced[:10]},
            ),
            Check(
                "nothing_made_worse",
                FAIL if worsened else PASS,
                (
                    f"move tightens {len(worsened)} existing finding(s)"
                    if worsened
                    else "no existing finding degraded"
                ),
                {"worsened": worsened[:10]},
            ),
        ]

        return MonitorResult.from_checks(
            self.name,
            checks,
            {
                "scope_elements": len(met),
                "exact_backend": geometry_engine.exact_backend_available(),
                "vector_mm": list(ctx.vector_mm),
                **moved_together(ctx),
            },
        )

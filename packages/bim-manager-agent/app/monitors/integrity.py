"""IntegrityMonitor -- is the moved element still a working part of a system?

Geometry and boundary both ask whether the element now occupies empty space.
Neither asks whether it still *works*. A drain relocated into a clear void with
its fall reversed passes both, and would be committed, and would be built.

Four questions, each failing loudly and separately:

* **connectivity** -- is the element still joined to what it was joined to?
* **fall** -- does a gravity system still run downhill?
* **clearance** -- are the sourced separations still satisfied afterwards?
* **access** -- is maintenance access preserved?

Three of these can be unprovable rather than passed. Most IFC exports of this
vintage carry no ``IfcRelConnectsPorts`` at all, a project that has supplied no
access rule has no access requirement to check against, and a rule that governs
nothing in the model was not satisfied by it. Recording those as ``unprovable``
rather than ``pass`` is the difference between "we checked and it is fine" and
"we could not check" -- and only one of those two sentences is true.

Without ports the pieces an element touches are named instead, if the move takes it
away from them. They may be its joints. That is for the engineer to look at, and it
is never called proven.
"""
from __future__ import annotations

from typing import Any

from app.blocks import clearance_rules
from app.blocks.clash_resolver import preserves_fall
from app.kit.engine import translated
from app.kit.joints import parted, recorded_joints, touching
from app.monitors.base import FAIL, PASS, UNPROVABLE, Check, Monitor, MonitorContext, MonitorResult
from app.monitors.geometry import in_reach, judge_against, moved_together, rules_for

#: How many elements a sentence names. All of them are in the check's data.
NAMED = 5


def _named(items: list[str]) -> str:
    more = f" and {len(items) - NAMED} more" if len(items) > NAMED else ""
    return ", ".join(items[:NAMED]) + more


def _piece(possible_joint: dict[str, Any]) -> str:
    how = ", overlapping" if possible_joint["overlaps"] else ""
    how += ", the clash this move is for" if possible_joint["is_the_clash"] else ""
    return f"{possible_joint['name']} ({possible_joint['touches']}{how})"


def _connectivity_check(ctx: MonitorContext) -> Check:
    graph = getattr(ctx.model, "graph", None)
    moving = ctx.moving_gids()
    who, it, touch = "element is", "it", "it touches"
    if len(moving) > 1:
        who, it, touch = f"the {len(moving)} elements are", "them", "they touch"
    magnitude = sum(v * v for v in ctx.vector_mm) ** 0.5

    recorded = [(gid, other) for gid in moving for other in recorded_joints(ctx.model, gid)]
    partners = sorted({other for _, other in recorded})
    torn = sorted({other for gid, other in recorded if parted(ctx.model, moving, ctx.vector_mm, gid, other)})
    if torn:
        return Check(
            "still_connected",
            FAIL,
            (
                f"{who} joined to {len(torn)} element(s) that are not moving with {it}; "
                f"a {magnitude:.0f} mm displacement breaks the joint"
            ),
            {"partners": torn[:10], "displacement_mm": round(magnitude, 2)},
        )

    possible = [
        {
            "element": gid, "touches": other.global_id, "name": other.name, "system": other.system,
            "overlaps": overlaps, "is_the_clash": gid == ctx.element_gid and other.global_id == ctx.partner_gid,
        }
        for gid in moving
        for other, overlaps in touching(ctx.model, gid)
        if (gid, other.global_id) not in recorded
        and parted(ctx.model, moving, ctx.vector_mm, gid, other.global_id)
    ]
    if possible:
        return Check(
            "still_connected",
            UNPROVABLE,
            (
                f"{who} moved away from {len(possible)} piece(s) of the same system that {touch}, and the model "
                "does not say whether those are joints: " + _named([_piece(p) for p in possible])
            ),
            {"possible_joints": possible, "displacement_mm": round(magnitude, 2)},
        )

    if graph is None or not getattr(graph, "available", False):
        return Check(
            "still_connected",
            UNPROVABLE,
            "model carries no port or nesting relationships; connectivity cannot be checked. "
            f"No piece of the same system that {touch} is left behind",
            {"graph": graph.as_dict() if graph is not None else None},
        )
    if not partners:
        return Check(
            "still_connected",
            PASS,
            "model records no joints on this element; none can be broken",
            {"partners": []},
        )
    return Check(
        "still_connected",
        PASS,
        (
            f"displacement {magnitude:.2f} mm is within joint tolerance"
            if len(moving) == 1
            else f"every joint the model records on the {len(moving)} elements is kept"
        ),
        {"partners": partners[:10], "partners_in_scope": len({*ctx.zone_gids, *ctx.buffer_gids} & {*partners})},
    )


def _fall_check(ctx: MonitorContext) -> Check:
    drains = [e for e in ctx.moving() if getattr(e, "is_gravity", False)]
    if not drains:
        return Check(
            "fall_preserved",
            PASS,
            f"{getattr(ctx.element(), 'system', 'system')} is not a gravity system; fall does not apply",
        )
    if all(preserves_fall(drain, ctx.vector_mm) for drain in drains):
        return Check(
            "fall_preserved",
            PASS,
            "gravity element moved without altering its fall",
            {"vector_mm": list(ctx.vector_mm)},
        )
    return Check(
        "fall_preserved",
        FAIL,
        (
            f"move changes the invert of a gravity element by {ctx.vector_mm[2]:.0f} mm; "
            "a drain that runs uphill does not drain"
        ),
        {"vector_mm": list(ctx.vector_mm)},
    )


def _violations(ctx: MonitorContext, rules: list[Any]) -> tuple[list[Any], list[Any], int, list[Any]]:
    """What breaks these rules after the move.

    And the rules that govern at least one of the moved elements, how many
    elements that was judged against, and the moved elements that none governs.
    """
    violations: list[Any] = []
    governing: dict[str, Any] = {}
    met: set[str] = set()
    ungoverned = []
    for element in ctx.moving():
        own = rules_for(ctx, element, rules)
        if not own:
            ungoverned.append(element)
            continue
        governing.update((r.rule_id, r) for r in own)
        scope = in_reach(ctx, element, rules)
        met.update(o.global_id for o in scope)
        findings = list(judge_against(translated(element, ctx.vector_mm), scope, rules).values())
        violations += clearance_rules.evaluate(findings, rules)
    return violations, list(governing.values()), len(met), ungoverned


def _ungoverned(elements: list[Any]) -> str:
    return _named(sorted({str(getattr(e, "system", None)) for e in elements}))


def _clearance_check(ctx: MonitorContext) -> Check:
    if not ctx.rules:
        return Check(
            "clearances_satisfied",
            UNPROVABLE,
            "no clearance rules loaded for this project; separations cannot be judged",
        )
    violations, governing, met, ungoverned = _violations(ctx, ctx.rules)
    if violations:
        worst = min(v.distance_mm - v.required_min_gap_mm for v in violations)
        return Check(
            "clearances_satisfied",
            FAIL,
            (
                f"{len(violations)} clearance violation(s) after the move; "
                f"worst shortfall {abs(worst):.0f} mm"
            ),
            {
                "violations": [
                    {
                        "with": v.element_b,
                        "rule_id": v.rule_id,
                        "required_mm": v.required_min_gap_mm,
                        "actual_mm": round(v.distance_mm, 1),
                        "clause": v.source_clause,
                    }
                    for v in violations[:10]
                ]
            },
        )
    if ungoverned:
        return Check(
            "clearances_satisfied",
            UNPROVABLE,
            f"none of the {len(ctx.rules)} loaded rule(s) governs {_ungoverned(ungoverned)} against anything in this "
            "model; its separations were not judged",
            {"rules_loaded": len(ctx.rules), "rules_that_govern": sorted(r.rule_id for r in governing)},
        )
    return Check(
        "clearances_satisfied",
        PASS,
        f"all {len(governing)} sourced rule(s) that govern it satisfied against {met} element(s) within reach",
    )


def _access_check(ctx: MonitorContext) -> Check:
    """Maintenance access, judged only against a sourced access table.

    When a project supplies no access rules there is no number to check against,
    and this monitor will not invent one. An access clearance pulled from
    nowhere is exactly the kind of unsourced figure the whole product refuses to
    put in front of an engineer.
    """
    if not ctx.access_rules:
        return Check(
            "access_preserved",
            UNPROVABLE,
            "project has supplied no sourced access-zone table; access cannot be judged",
        )
    violations, governing, _, ungoverned = _violations(ctx, ctx.access_rules)
    if violations:
        return Check(
            "access_preserved",
            FAIL,
            f"{len(violations)} access-zone breach(es) after the move",
            {
                "violations": [
                    {"with": v.element_b, "rule_id": v.rule_id, "required_mm": v.required_min_gap_mm}
                    for v in violations[:10]
                ]
            },
        )
    if ungoverned:
        return Check(
            "access_preserved",
            UNPROVABLE,
            f"none of the {len(ctx.access_rules)} sourced access rule(s) governs {_ungoverned(ungoverned)} against "
            "anything in this model; access was not judged",
        )
    return Check(
        "access_preserved",
        PASS,
        f"all {len(governing)} sourced access rule(s) that govern it satisfied",
    )


class IntegrityMonitor(Monitor):
    name = "integrity"

    def run(self, ctx: MonitorContext) -> MonitorResult:
        element = ctx.element()
        missing = ctx.missing()
        if missing:
            return MonitorResult.from_checks(self.name, missing)
        checks = [
            _connectivity_check(ctx),
            _fall_check(ctx),
            _clearance_check(ctx),
            _access_check(ctx),
        ]
        return MonitorResult.from_checks(
            self.name,
            checks,
            {
                "system": getattr(element, "system", None),
                "is_gravity": bool(getattr(element, "is_gravity", False)),
                "rules_loaded": len(ctx.rules),
                "access_rules_loaded": len(ctx.access_rules),
                **moved_together(ctx),
            },
        )

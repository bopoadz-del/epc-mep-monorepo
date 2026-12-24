"""One safety property at a time, broken on purpose: its tests must notice.

Run: python scripts/mutation_probes.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT.parents[1] / "scripts"))

from mutation import Probe, run  # noqa: E402

PROBES = [
    Probe(
        name="arbitration_commits_on_a_single_zone_pass",
        target="app/agents/coordinator.py",
        find="        if any(v == VERDICT_FAIL for v in zone_verdicts.values()):",
        replace="        if False:  # MUTANT",
        tests=["tests/unit/test_arbitration.py"],
        breaks="a boundary move one zone rejected would be committed anyway",
    ),
    Probe(
        name="resolver_ignores_the_retry_cap",
        target="app/agents/zone_resolver.py",
        find="            if attempt >= self.max_attempts:",
        replace="            if attempt >= 10_000:  # MUTANT",
        tests=["tests/unit/test_guards.py::test_the_resolver_stops_at_the_retry_cap"],
        breaks="the resolver would grind through every candidate instead of escalating",
    ),
    Probe(
        name="geometry_monitor_ignores_new_clashes",
        target="app/monitors/geometry.py",
        find="        introduced, worsened = compare(before, after)",
        replace="        introduced, worsened = [], []  # MUTANT",
        tests=["tests/unit/test_monitors.py"],
        breaks="a move landing inside another element would be verified",
    ),
    Probe(
        name="boundary_monitor_ignores_the_neighbour",
        target="app/monitors/boundary.py",
        find="        introduced, worsened = compare(before, after)",
        replace="        introduced, worsened = [], []  # MUTANT",
        tests=["tests/acceptance/test_acceptance.py::test_A2_boundary_trap_is_caught_by_the_boundary_monitor"],
        breaks="a move that pushes an element into the next zone would be committed",
    ),
    Probe(
        name="integrity_monitor_ignores_fall",
        target="app/monitors/integrity.py",
        find="    if preserves_fall(element, ctx.vector_mm):",
        replace="    if True:  # MUTANT",
        tests=[
            "tests/acceptance/test_acceptance.py::test_A3_a_move_that_reverses_fall_is_refused",
            "tests/unit/test_monitors.py::test_integrity_refuses_a_vertical_move_on_a_gravity_element",
        ],
        breaks="a drain could be lifted and its fall reversed",
    ),
    Probe(
        name="integrity_monitor_claims_unprovable_checks_as_passed",
        target="app/monitors/base.py",
        find='        unprovable = [c.name for c in checks if c.status == UNPROVABLE]',
        replace='        unprovable = []  # MUTANT',
        tests=["tests/unit/test_monitors.py::test_unprovable_is_not_a_pass"],
        breaks="'we could not check this' would read as 'we checked and it is fine'",
    ),
    Probe(
        name="public_rules_bypass_the_citation_check",
        target="app/rules/__init__.py",
        find='        rule["source"] = {k: record["source"][k] for k in SOURCE_FIELDS}',
        replace='        rule.pop("source", None)  # MUTANT',
        tests=["tests/unit/test_public_rules.py"],
        breaks="public rules would reach the table without the clause they cite",
    ),
    Probe(
        name="scope_gate_stops_withholding",
        target="app/rules/__init__.py",
        find='        if not record.get("scope_inferable", False):',
        replace="        if False:  # MUTANT",
        tests=["tests/unit/test_public_rules.py"],
        breaks=(
            "rules whose scope IFC cannot establish would be applied anyway -- "
            "ASHRAE's intake-to-vent 3 m becoming 3 m between every duct and drain"
        ),
    ),
    Probe(
        name="inert_control",
        target="app/rules/__init__.py",
        find="RULES_FILE = Path(__file__).resolve().parent / \"public_seed_rules.json\"",
        replace="RULES_FILE = Path(__file__).resolve().parent / \"public_seed_rules.json\"  # MUTANT",
        tests=["tests/unit/test_public_rules.py"],
        breaks="(control probe: an inert edit; these tests must still pass)",
    ),
    Probe(
        name="ledger_orders_history_by_timestamp",
        target="app/ledger.py",
        find="        .order_by(LedgerEvent.seq)",
        replace="        .order_by(LedgerEvent.ts)  # MUTANT",
        tests=["tests/unit/test_guards.py::test_history_is_ordered_by_sequence_not_by_clock"],
        breaks="events written in the same microsecond come back in arbitrary order",
    ),
    Probe(
        name="conditional_is_promoted_to_verified",
        target="app/agents/zone_resolver.py",
        find="                proposal_verdict = VERDICT_CONDITIONAL",
        replace="                proposal_verdict = VERDICT_VERIFIED  # MUTANT",
        tests=["tests/unit/test_conditional_verdict.py"],
        breaks="a proposal with checks nobody could run would be reported as fully verified",
    ),
    Probe(
        name="unprovable_counts_as_a_pass_in_the_aggregate",
        target="app/monitors/base.py",
        find="    if all(r.passed for r in results.values()):",
        replace="    if all(r.acceptable for r in results.values()):  # MUTANT",
        tests=["tests/unit/test_conditional_verdict.py"],
        breaks="'we could not check this' would aggregate as 'we checked and it passed'",
    ),
    Probe(
        name="vendored_kit_drift_goes_unnoticed",
        target="scripts/vendor_kit.py",
        find="            problems.append(f\"edited in place: {name}\")",
        replace="            pass  # MUTANT",
        tests=["tests/unit/test_guards.py"],
        breaks="a hand-edited vendored block would pass CI",
    ),
    Probe(
        name="uploads_share_one_directory_and_name",
        target="app/api/uploads.py",
        find='    target = directory / f"{uuid.uuid4().hex}{suffix}"\n    with target.open("xb") as fh:',
        replace='    target = directory.parent / f"model{suffix}"  # MUTANT\n    with target.open("wb") as fh:',
        tests=["tests/unit/test_uploads.py"],
        breaks="a second upload would replace the file an earlier model version points at",
    ),
    Probe(
        name="half_a_model_is_accepted",
        target="app/api/uploads.py",
        find="                require_whole_model(model_path)",
        replace="                pass  # MUTANT",
        tests=["tests/unit/test_uploads.py"],
        breaks="a cut-off file would get a model version and a run instead of a 422",
    ),
    Probe(
        name="a_damaged_model_is_read_in_part",
        target="app/kit/engine.py",
        find="    raw = open_model(path)",
        replace="    raw = __import__('ifcopenshell').open(str(path))  # MUTANT",
        tests=["tests/unit/test_uploads.py"],
        breaks="a file that lost elements on the way would be judged as if it had never held them",
    ),
    Probe(
        name="elements_nobody_could_judge_go_unmentioned",
        target="app/kit/engine.py",
        find="    unjudged = _without_a_shape(raw, elements, include_structural) if limit is None else None",
        replace="    unjudged = []  # MUTANT",
        tests=["tests/unit/test_uploads.py"],
        breaks="an element without a shape would read as free of clashes",
    ),
    Probe(
        name="a_model_with_nothing_to_judge_reads_reviewed",
        target="app/agents/coordinator.py",
        find="        if not model.elements:",
        replace="        if False:  # MUTANT",
        tests=["tests/unit/test_uploads.py"],
        breaks="an empty export would read like a clean building",
    ),
    Probe(
        name="a_signed_model_is_called_cut_short",
        target="app/blocks/__init__.py",
        find="ifc_loader.require_whole = require_whole_model",
        replace="pass  # MUTANT",
        tests=["tests/unit/test_uploads.py"],
        breaks="a sound model with a long digital signature would pass the upload and fail the run",
    ),
    Probe(
        name="a_version_without_a_result_is_compared",
        target="app/api/routes.py",
        find='        if version.status != "reviewed":',
        replace="        if False:  # MUTANT",
        tests=["tests/unit/test_uploads.py"],
        breaks="against a version whose run failed, every clash would be recorded as resolved",
    ),
    Probe(
        name="a_failed_run_stays_in_progress",
        target="app/pipeline.py",
        find="        record_failure(db, model_version_id, failure_reason(exc))",
        replace="        pass  # MUTANT",
        tests=["tests/unit/test_uploads.py"],
        breaks="a model whose run died would read 'ingesting' for ever",
    ),
    Probe(
        name="a_dead_ingest_process_goes_unrecorded",
        target="app/worker/tasks.py",
        find="    status = await asyncio.to_thread(_record_failure, model_version_id, reason)",
        replace='    status = "failed"  # MUTANT',
        tests=["tests/unit/test_worker_tasks.py"],
        breaks="a crash in the geometry libraries would leave the model 'ingesting'",
    ),
    Probe(
        name="any_key_hears_every_topic",
        target="app/api/routes.py",
        find="        if principal.project_id is not None:\n            raise Forbidden(",
        replace="        if False:  # MUTANT\n            raise Forbidden(",
        tests=["tests/unit/test_topic_access.py"],
        breaks="a reviewer of one project could follow every other project's runs",
    ),
    Probe(
        name="events_from_other_threads_do_not_wake_the_stream",
        target="app/api/events.py",
        find="            sub.loop.call_soon_threadsafe(sub.offer, payload)",
        replace="            sub.offer(payload)  # MUTANT",
        tests=["tests/unit/test_events.py"],
        breaks="a client would see an inline run's progress only at the next heartbeat",
    ),
    Probe(
        name="an_unapproved_rule_judges_models",
        target="app/rules/approval.py",
        find="        if candidate.status == STATUS_APPROVED",
        replace="        if True  # MUTANT",
        tests=["tests/unit/test_rule_approval.py", "tests/acceptance/test_project_rules.py"],
        breaks="a clearance figure a language model proposed would apply without a person's approval",
    ),
    Probe(
        name="extraction_believes_a_quote_it_cannot_find",
        target="app/llm/rule_extraction.py",
        find="    if not _is_quoted(quote, part):",
        replace="    if False:  # MUTANT",
        tests=["tests/unit/test_rule_extraction.py"],
        breaks="a requirement the specification does not contain would be offered for approval",
    ),
    Probe(
        name="a_second_decision_overwrites_the_first",
        target="app/rules/approval.py",
        find="        if overturns != candidate.status or target == candidate.status:",
        replace="        if False:  # MUTANT",
        tests=["tests/unit/test_rule_approval.py"],
        breaks="an approved rule could be flipped by a request that never mentions the approval",
    ),
    Probe(
        name="a_review_forgets_the_project_rules",
        target="app/review.py",
        find="        rules = load_project_rules(mv.rules_path)",
        replace="        rules = load_project_rules()  # MUTANT",
        tests=["tests/acceptance/test_project_rules.py"],
        breaks="a reviewer's edit would be judged by a different rule table than the ingest",
    ),
    Probe(
        name="monitors_look_less_far_than_the_rules_reach",
        target="app/monitors/geometry.py",
        find="    return widest + travel",
        replace="    return max(widest, travel)  # MUTANT",
        tests=["tests/unit/test_judgement_rules.py"],
        breaks="a move could end too close to something nobody had looked at",
    ),
    Probe(
        name="access_judged_only_as_far_as_the_clearance_rules_reach",
        target="app/monitors/integrity.py",
        find="reach_m(ctx, ctx.access_rules)",
        replace="reach_m(ctx)",
        tests=["tests/unit/test_judgement_rules.py"],
        breaks="a wide access rule would only be checked against the nearest elements",
    ),
    Probe(
        name="an_access_rule_is_applied_as_a_clearance",
        target="app/rules/approval.py",
        find='                if record.get("applies_to", GOVERNS_CLEARANCE) == applies_to',
        replace="                if True  # MUTANT",
        tests=["tests/unit/test_rule_approval.py", "tests/acceptance/test_project_rules.py"],
        breaks="room to reach a panel would be reported as a clash between services",
    ),
]

#: Probes whose tests are expected to stay green. A control that goes red means
#: the harness itself is broken, not that the suite is good.
CONTROLS = {"inert_control"}


if __name__ == "__main__":
    raise SystemExit(run(ROOT, PROBES, CONTROLS))

"""The review page can approve a conditionally verified zone.

The page's decision code lives in ``<script id="review-logic">`` in the served
``/ui/`` document. These tests fetch the page from the app, run that script in an
embedded JavaScript engine, feed it what the API returns for a zone holding a
conditional verification, and POST the body it builds back to the API. Before the
fix the page sent no ``acknowledge_unprovable`` at all, so every approval of such
a zone was refused with 422: it could not be approved from the UI.
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest
import quickjs

from app.models import Clash, ModelVersion, Proposal, Zone
from app.review import unacknowledged

CHECKS = ["integrity.access_preserved", "integrity.still_connected"]


def _served_page(client) -> str:
    response = client.get("/ui/")
    assert response.status_code == 200, response.text
    return response.text


def _review_logic(page: str) -> quickjs.Context:
    match = re.search(r'<script id="review-logic">(.*?)</script>', page, re.S)
    assert match, "the served page has no review-logic script"
    ctx = quickjs.Context()
    ctx.eval(match.group(1))
    return ctx


def _call(ctx: quickjs.Context, fn: str, *args: Any) -> Any:
    encoded = ", ".join(f"JSON.parse({json.dumps(json.dumps(a))})" for a in args)
    return json.loads(ctx.eval(f"JSON.stringify({fn}({encoded}))"))


@pytest.fixture
def conditional_zone(db, project):
    """One conditionally verified clash (with an older, superseded proposal that
    named a different check) beside one fully verified clash."""
    mv = ModelVersion(project_id=project.id, ifc_sha256="a" * 64, ifc_path="/x.ifc")
    db.add(mv)
    db.flush()
    zone = Zone(model_version_id=mv.id, zone_key="L0|0_0", status="awaiting_review")
    db.add(zone)
    db.flush()
    conditional = Clash(
        model_version_id=mv.id, zone_id=zone.id, clash_key="a::b",
        a_gid="a", b_gid="b", kind="hard", state="verified_conditional",
    )
    verified = Clash(
        model_version_id=mv.id, zone_id=zone.id, clash_key="c::d",
        a_gid="c", b_gid="d", kind="hard", state="verified",
    )
    db.add_all([conditional, verified])
    db.flush()
    db.add(
        Proposal(
            clash_id=conditional.id, element_gid="a", move_vector=[5.0, 0.0, 0.0],
            verdict="verified_conditional", unprovable_checks=["geometry.superseded_only"],
            superseded=1, attempt=1,
        )
    )
    db.flush()
    db.add_all(
        [
            Proposal(
                clash_id=conditional.id, element_gid="a", move_vector=[10.0, 0.0, 0.0],
                verdict="verified_conditional", unprovable_checks=CHECKS, attempt=2,
            ),
            Proposal(
                clash_id=verified.id, element_gid="c", move_vector=[0.0, 10.0, 0.0],
                verdict="verified", unprovable_checks=[], attempt=1,
            ),
        ]
    )
    db.commit()
    return zone


def test_the_page_lists_exactly_the_checks_the_server_requires(client, db, conditional_zone):
    ctx = _review_logic(_served_page(client))
    clashes = client.get(f"/zones/{conditional_zone.id}/clashes").json()
    proposals = client.get(f"/zones/{conditional_zone.id}/proposals").json()

    outstanding = _call(ctx, "outstandingChecks", clashes, proposals)

    assert outstanding == unacknowledged(db, conditional_zone, []) == CHECKS
    assert _call(ctx, "canApprove", outstanding, []) is False
    assert _call(ctx, "canApprove", outstanding, CHECKS[:1]) is False, "partial is not enough"
    assert _call(ctx, "canApprove", outstanding, CHECKS) is True


def test_the_page_approves_a_conditional_zone_once_each_check_is_acknowledged(
    client, db, conditional_zone
):
    ctx = _review_logic(_served_page(client))
    clashes = client.get(f"/zones/{conditional_zone.id}/clashes").json()
    proposals = client.get(f"/zones/{conditional_zone.id}/proposals").json()
    outstanding = _call(ctx, "outstandingChecks", clashes, proposals)

    # What the page sends when the reviewer has ticked nothing is refused...
    blind = _call(ctx, "reviewRequest", "approve", " an engineer ", [])
    assert blind["acknowledge_unprovable"] == []
    refused = client.post(f"/zones/{conditional_zone.id}/review", json=blind)
    assert refused.status_code == 422
    assert refused.json()["code"] == "acknowledgement_required"

    # ...and what it sends once every check is ticked goes through.
    body = _call(ctx, "reviewRequest", "approve", " an engineer ", list(reversed(outstanding)))
    assert body == {
        "decision": "approve",
        "reviewer": "an engineer",
        "edits": [],
        "acknowledge_unprovable": CHECKS,
    }
    approved = client.post(f"/zones/{conditional_zone.id}/review", json=body)
    assert approved.status_code == 200, approved.text
    review = approved.json()
    assert review["zone_status"] == "merged"
    assert review["approved_conditionally"] == 1
    assert review["approved_fully"] == 1
    assert review["acknowledged"] == CHECKS


def test_a_rejection_carries_no_acknowledgements(client):
    ctx = _review_logic(_served_page(client))
    body = _call(ctx, "reviewRequest", "reject", "an engineer", CHECKS)
    assert body["acknowledge_unprovable"] == []


def test_the_page_wires_the_logic_to_a_visible_acknowledgement(client):
    """The decision code is only useful if the page uses it: one checkbox per
    unanswered check, the approve button gated on them, and the POST body built
    by ``reviewRequest``."""
    page = _served_page(client)
    app_script = page.split('<script id="review-logic">', 1)[1].split("</script>", 1)[1]
    assert "JSON.stringify(reviewRequest(decision, reviewer, acknowledged))" in app_script
    assert '"data-ack-check": check' in app_script
    assert "disabled: busy || !approvable" in app_script
    assert "canApprove(outstanding, acknowledged)" in app_script
    assert "outstandingChecks(clashes, proposals)" in app_script
    # A refusal that names checks the page did not show adds them to the list.
    assert 'e.body.code === "acknowledgement_required"' in app_script

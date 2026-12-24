"""B24: constraint-based IWP release; look-ahead is released-only."""

import pytest

from tests.crafted import crafted_release_graph
from tests.pins import IWP_RELEASE_PIN
from threadforge.graph import TopologyGraph
from threadforge.iwp_release import apply_iwp_release, materials_on_site
from threadforge.models import Discipline, WorkPackage, WPType
from threadforge.schedule_4d import Schedule4D


def test_release_ready_pin():
    g = crafted_release_graph()
    summary = apply_iwp_release(g)
    assert summary["released"] == IWP_RELEASE_PIN["released"]
    assert summary["blocked"] == IWP_RELEASE_PIN["blocked"]
    assert g.work_packages["IWP-REL-1"].metadata["release_ready"] is True
    assert g.work_packages["IWP-REL-2"].metadata["release_ready"] is False


def test_look_ahead_released_only():
    g = crafted_release_graph()
    apply_iwp_release(g)
    sch = Schedule4D(g)
    la = sch.look_ahead(weeks=3, from_date="2027-03-03", released_only=True)
    assert [w["id"] for w in la["work_packages"]] == ["IWP-REL-1"]


@pytest.mark.parametrize(
    ("received", "on_site"),
    [
        ({"mto_received_kg": 400.0, "weight_kg": 400.0}, True),
        ({"mto_received_kg": 399.0, "weight_kg": 400.0}, False),
        ({"mto_received_kg": 0, "weight_kg": 400.0}, False),
        ({"mto_received_kg": "n/a", "weight_kg": 400.0}, False),
        ({"weight_kg": 400.0}, False),
        ({"mto_received": True}, True),
        # A plain statement from the site outweighs the delivery note.
        ({"mto_received_kg": 0, "weight_kg": 400.0, "materials_on_site": True}, True),
        ({"mto_received_kg": 400.0, "weight_kg": 400.0, "materials_on_site": False}, False),
    ],
)
def test_material_is_on_site_once_the_full_weight_has_arrived(received, on_site):
    g = TopologyGraph()
    g.metadata["mto"] = {"per_iwp": [{"iwp_id": "W"}]}
    iwp = WorkPackage(id="W", name="W", wp_type=WPType.IWP, discipline=Discipline.PIP, metadata=received)
    assert materials_on_site(g, iwp) is on_site

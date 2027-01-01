"""The joints a file records are read wherever it records them, and a joint it leaves unnamed is not a pass.

An IFC4 file nests a port to its element. Read the IFC2X3 way only, its joints were lost,
and moving one of two joined ducts away from the other passed the connectivity check.
"""
from __future__ import annotations

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.guid
import pytest

from app.kit.engine import full_pass, load_model
from app.monitors import FAIL, PASS, UNPROVABLE, MonitorContext
from app.monitors.integrity import IntegrityMonitor
from tests.conftest import ALIASES
from tests.fixtures.build_fixtures import BoxSpec, build

SEGMENT = "IfcFlowSegment"
UP = (0.0, 0.0, 400.0)


def duct(name: str, x: float, length: float = 1.0) -> BoxSpec:
    """A ventilation duct along X, 300 mm square, that begins at ``x``."""
    return BoxSpec(f"ventilation duct {name}", SEGMENT, x + length / 2, 0.0, 3.0, length, 0.3, 0.3)


#: Three ducts in a row, 4 mm apart: nothing but the file says that they are joined.
ROW = [duct("A", 0.0), duct("B", 1.004), duct("C", 2.008)]


@pytest.fixture
def load(tmp_path):
    def _load(specs, nested=(), bare=0, unconnected=()):
        """A model of these pieces.

        ``nested``: pairs such as "AB" joined through ports nested to their elements, as IFC4 has it.
        ``bare``: how many joints between ports that belong to nothing. ``unconnected``: elements
        that get a port which is connected to nothing.
        """
        path = build(list(specs), tmp_path / f"{len(list(tmp_path.iterdir()))}.ifc")
        file = ifcopenshell.open(str(path))
        named = {e.Name[-1]: e for e in file.by_type(SEGMENT)}
        for a, b in nested:
            here = ifcopenshell.api.run("system.add_port", file, element=named[a])
            there = ifcopenshell.api.run("system.add_port", file, element=named[b])
            ifcopenshell.api.run("system.connect_port", file, port1=here, port2=there)
        for _ in range(bare):
            ends = [file.create_entity("IfcDistributionPort", GlobalId=ifcopenshell.guid.new()) for _ in "ab"]
            file.create_entity(
                "IfcRelConnectsPorts", GlobalId=ifcopenshell.guid.new(), RelatingPort=ends[0], RelatedPort=ends[1]
            )
        for name in unconnected:
            ifcopenshell.api.run("system.add_port", file, element=named[name])
        file.write(str(path))
        model = load_model(path, aliases_path=str(ALIASES))
        return model, {e.name[-1]: e.global_id for e in model.elements}, file

    return _load


def connected(model, gid: str, vector=UP):
    ctx = MonitorContext(
        model=model, element_gid=gid, vector_mm=vector, zone_key="z", zone_gids=sorted(model.by_id),
        buffer_gids=[], neighbour_zone_gids={}, rules=[],
    )
    return next(c for c in IntegrityMonitor().run(ctx).checks if c.name == "still_connected")


def test_a_joint_between_nested_ports_is_a_joint_between_their_elements(load):
    model, gid, file = load(ROW, nested=("AB", "BC"))
    assert file.by_type("IfcRelNests") and not file.by_type("IfcRelConnectsPortToElement")
    joints = model.graph
    assert joints.edges == {frozenset((gid["A"], gid["B"])), frozenset((gid["B"], gid["C"]))}
    # The authoring API writes each joint from both ends.
    assert (joints.available, joints.unresolved) == (True, 0)
    assert joints.connections_seen == len(file.by_type("IfcRelConnectsPorts")) == 4
    assert "connections_unresolved" not in joints.as_dict()

    torn = connected(model, gid["B"])
    assert torn.status == FAIL and sorted(torn.data["partners"]) == sorted([gid["A"], gid["C"]])
    assert connected(model, gid["A"]).status == FAIL
    assert connected(model, gid["B"], (0.0, 0.0, 0.5)).status == PASS  # less than a joint can bear


def test_ports_of_one_element_are_not_joined_to_each_other(load):
    model, gid, file = load(ROW, nested=("AB", "BC"))
    ports = {p.GlobalId for p in file.by_type("IfcDistributionPort")}
    assert len(ports) == 4 and not any(edge & ports for edge in model.graph.edges)
    assert {g for edge in model.graph.edges for g in edge} == set(gid.values())


def test_two_pieces_joined_through_nested_ports_are_a_joint_and_not_a_clash(load):
    # B is pushed 100 mm into A, as a pipe in its socket is. Only the ports say that this is a joint.
    pieces = [duct("A", 0.0), duct("B", 0.9)]
    model, gid, _ = load(pieces)
    assert [f.kind for f in full_pass(model, [])["findings"]] == ["clash"]
    model, gid, _ = load(pieces, nested=("AB",))
    found = full_pass(model, [])
    assert found["findings"] == []
    assert [(j.kind, j.note) for j in found["joints"]] == [("joint", "connected_joint:port")]


def test_a_joint_between_ports_that_belong_to_nothing_is_not_a_pass(load):
    model, gid, _ = load(ROW, bare=2)
    assert (model.graph.available, model.graph.unresolved, model.graph.edges) == (False, 2, set())
    assert model.graph.as_dict()["connections_unresolved"] == 2
    check = connected(model, gid["B"])
    assert check.status == UNPROVABLE and "2 joint(s) between ports without naming their elements" in check.detail

    # Beside joints that are named: the one that is torn fails, and no other element is called free.
    model, gid, _ = load(ROW, nested=("AB",), bare=1)
    assert (model.graph.available, model.graph.unresolved) == (True, 1)
    assert connected(model, gid["A"]).status == FAIL
    free = connected(model, gid["C"])
    assert free.status == UNPROVABLE and "may be an end of one" in free.detail
    assert connected(model, gid["A"], (0.0, 0.0, 0.5)).status == UNPROVABLE


def test_ports_that_are_connected_to_nothing_say_nothing(load):
    model, gid, _ = load(ROW, unconnected="AB")
    assert (model.graph.ports_seen, model.graph.available) == (2, False)
    check = connected(model, gid["A"])
    assert check.status == UNPROVABLE and "2 port(s) and records no joint between two elements" in check.detail


def test_a_model_without_ports_is_told_as_before(load):
    model, gid, _ = load(ROW)
    check = connected(model, gid["A"])
    assert check.status == UNPROVABLE
    assert check.detail == "model carries no port or nesting relationships; connectivity cannot be checked"


def test_joints_come_back_from_the_cache_as_they_were_read(load, tmp_path):
    model, gid, _ = load(ROW, nested=("AB",), bare=1)
    cache = tmp_path / "cache"
    first = load_model(model.path, cache_dir=cache, aliases_path=str(ALIASES))
    again = load_model(model.path, cache_dir=cache, aliases_path=str(ALIASES))
    assert list(cache.iterdir()) and again.graph.as_dict() == first.graph.as_dict() == model.graph.as_dict()
    assert (again.graph.edges, again.graph.unresolved) == (model.graph.edges, 1)

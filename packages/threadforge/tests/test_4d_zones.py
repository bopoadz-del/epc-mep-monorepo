"""B26: co-activity + crane/laydown zones pinned on sample_schedule.json."""

from datetime import date
from pathlib import Path

from tests.pins import SAMPLE_4D_PIN
from threadforge.generators import build_work_packages
from threadforge.graph import TopologyGraph
from threadforge.ingest_dexpi import load_fixture
from threadforge.models import DesignVolume, Discipline, WorkPackage, WPType
from threadforge.schedule_4d import Schedule4D


def test_sample_schedule_4d_pin(fixtures_dir: Path):
    g = load_fixture()
    build_work_packages(g)
    sch = Schedule4D(g)
    sch.load_json(fixtures_dir / "sample_schedule.json")
    sch.attach_to_work_packages()
    by = sch.conflicts_by_day()
    assert by["hard_count"] == SAMPLE_4D_PIN["hard_count"]
    assert by["soft_count"] == SAMPLE_4D_PIN["soft_count"]
    assert by["crane_count"] == SAMPLE_4D_PIN["crane_count"]
    assert by["laydown_count"] == SAMPLE_4D_PIN["laydown_count"]
    for day, row in SAMPLE_4D_PIN["days"].items():
        assert by["days"][day] == row


def test_a_crowded_volume_is_warned_about_on_each_day_of_its_package():
    """12 tags in 2 x 5 x 3 m for four days is 0.1 tags per cubic metre and day; the limit is 0.05."""
    g = TopologyGraph()
    g.volumes["V"] = DesignVolume(id="V", name="V", xmin=1, ymin=2, zmin=3, xmax=3, ymax=7, zmax=6)
    days = {"start": date(2031, 5, 5), "finish": date(2031, 5, 9)}
    for wp_id, tags in (("BUSY", 12), ("CALM", 5)):
        g.add_work_package(
            WorkPackage(
                id=wp_id, name=wp_id, wp_type=WPType.IWP, discipline=Discipline.PIP, volume_id="V",
                tags=[f"T{n}" for n in range(tags)], metadata={"weight_kg": 200.0}, **days,
            )
        )
    schedule = Schedule4D(g)
    (warning,) = schedule.co_activity_check()["craft_warnings"]
    assert (warning["wp_id"], warning["tags_per_m3_per_day"]) == ("BUSY", 0.1)
    by_day = schedule.conflicts_by_day()
    assert by_day["craft_count"] == 1
    assert {day: counts["craft"] for day, counts in by_day["days"].items()} == {
        f"2031-05-0{n}": 1 for n in range(5, 10)
    }
    rows = schedule.look_ahead(weeks=1, from_date="2031-05-05")["work_packages"]
    assert {row["id"]: row["crew_hours"] for row in rows} == {"BUSY": 70.0, "CALM": 70.0}

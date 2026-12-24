"""One property at a time, broken on purpose: its tests must notice.

Run: python scripts/mutation_probes.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parents[1] / "scripts"))

from mutation import Probe, run  # noqa: E402

PROBES = [
    Probe(
        name="a_size_in_the_pipe_table_is_wrong",
        target="../../libs/common/src/eng_common/pipe_sizes.py",
        find="        6.0: 168.3,",
        replace="        6.0: 178.3,  # MUTANT",
        tests=["tests/test_tables.py"],
        breaks="every six inch line would weigh and clash as another size",
    ),
    Probe(
        name="dn_is_read_as_inches",
        target="../../libs/common/src/eng_common/pipe_sizes.py",
        find="    if marked_mm or (value > INCH_LIMIT and not marked_inch):",
        replace="    if value > INCH_LIMIT and not marked_inch:  # MUTANT",
        tests=["../../libs/common/tests/test_pipe_sizes.py"],
        breaks="DN25 would become a 25 inch pipe",
    ),
    Probe(
        name="every_elbow_is_called_a_right_angle",
        target="src/threadforge/generators.py",
        find='                    "angle": turn,',
        replace='                    "angle": 9000,  # MUTANT',
        tests=["tests/test_pcf_fittings_length.py"],
        breaks="a shop would bend a 45 degree corner to 90",
    ),
    Probe(
        name="a_nozzle_off_the_grid_is_reached_at_a_slant",
        target="src/threadforge/routing.py",
        find="        own = {first: start, last: end}",
        replace="        own = {}  # MUTANT",
        tests=["tests/test_routing_rules.py"],
        breaks="a pipe would leave its nozzle askew",
    ),
    Probe(
        name="a_pipe_between_two_grid_lines_is_not_seen",
        target="src/threadforge/routing.py",
        find="            if near >= reach:",
        replace="            if True:  # MUTANT",
        tests=["tests/test_routing_rules.py"],
        breaks="a line would be drawn straight through another",
    ),
    Probe(
        name="an_elbow_is_said_to_be_tight_where_it_fits",
        target="src/threadforge/generators.py",
        find="            room = min(leg_in / (2 if i else 1), leg_out / (2 if i + 2 < len(pts) - 1 else 1))",
        replace="            room = min(leg_in / 2, leg_out / 2)  # MUTANT",
        tests=["tests/test_pcf_fittings_length.py"],
        breaks="a designer would be sent to a corner where a standard elbow fits",
    ),
    Probe(
        name="a_gap_in_a_pcf_is_not_seen",
        target="src/threadforge/pcf_reader.py",
        find="        if d > tol_mm:",
        replace="        if False:  # MUTANT",
        tests=["tests/test_engineering_rules.py"],
        breaks="a drawing file with a gap in the pipe would be called ready",
    ),
    Probe(
        name="a_gasket_may_sit_on_bare_pipe",
        target="src/threadforge/pcf_reader.py",
        find='        if prev.kind != "FLANGE" or nxt.kind != "FLANGE":',
        replace='        if prev.kind != "FLANGE" and nxt.kind != "FLANGE":  # MUTANT',
        tests=["tests/test_engineering_rules.py"],
        breaks="a gasket with a flange on one side only would pass",
    ),
    Probe(
        name="the_flexibility_limit_is_a_thousand_times_too_high",
        target="src/threadforge/tables.py",
        find="B31_3_319_4_1_FACTOR_SI = 208_000.0",
        replace="B31_3_319_4_1_FACTOR_SI = 208_000_000.0  # MUTANT",
        tests=["tests/test_flexibility.py"],
        breaks="no hot line would ever be sent to stress analysis",
    ),
    Probe(
        name="expansion_is_taken_over_the_wrong_length",
        target="src/threadforge/flexibility.py",
        find="    y_mm = thermal_y_mm(float(design_temp_c), u_m)",
        replace="    y_mm = thermal_y_mm(float(design_temp_c), l_m)  # MUTANT",
        tests=["tests/test_flexibility.py"],
        breaks="a line with many bends would be judged by an expansion it does not have",
    ),
    Probe(
        name="the_second_pipes_insulation_is_forgotten",
        target="src/threadforge/clash.py",
        find="                    elif dist < r1 + r2 - 1e-9:",
        replace="                    elif dist < r1 + bare2 - 1e-9:  # MUTANT",
        tests=["tests/test_engineering_rules.py"],
        breaks="two pipes whose insulation overlaps would be called clear",
    ),
    Probe(
        name="a_handwheel_needs_no_room_above_it",
        target="src/threadforge/clash.py",
        find="    return depth if depth > 1e-9 else None",
        replace="    return None  # MUTANT",
        tests=["tests/test_engineering_rules.py"],
        breaks="a pipe through a valve's handwheel would not be reported",
    ),
    Probe(
        name="the_test_pressure_factor_is_too_low",
        target="src/threadforge/tables.py",
        find="B31_3_345_4_2_FACTOR = 1.5",
        replace="B31_3_345_4_2_FACTOR = 1.2  # MUTANT",
        tests=["tests/test_hydrotest.py"],
        breaks="packs would be tested below the code pressure",
    ),
    Probe(
        name="the_flange_rating_no_longer_caps_the_test",
        target="src/threadforge/tables.py",
        find="    pt = min(uncapped, cap)",
        replace="    pt = uncapped  # MUTANT",
        tests=["tests/test_hydrotest.py"],
        breaks="a test could overpressure the flanges",
    ),
    Probe(
        name="a_vent_is_put_at_an_invented_elevation",
        target="src/threadforge/hydrotest.py",
        find='        if not route.get("points") or has_invented_ends(route) or route["geometry_source"] == "tee_stub":',
        replace='        if not route.get("points"):  # MUTANT',
        tests=["tests/test_engineering_rules.py", "tests/test_hydrotest.py"],
        breaks="a high point nobody has surveyed would be marked for a vent",
    ),
    Probe(
        name="a_spool_may_be_longer_than_the_shop_takes",
        target="src/threadforge/spooling.py",
        find="SHOP_MAX_LENGTH_M = 12.0",
        replace="SHOP_MAX_LENGTH_M = 100.0  # MUTANT",
        tests=["tests/test_spooling.py"],
        breaks="a 30 m spool would be sent to a 12 m shop",
    ),
    Probe(
        name="too_few_welds_are_radiographed",
        target="src/threadforge/tables.py",
        find="B31_3_341_4_1_NORMAL_RT_PCT = 5.0",
        replace="B31_3_341_4_1_NORMAL_RT_PCT = 2.0  # MUTANT",
        tests=["tests/test_weld_ndt.py"],
        breaks="fewer welds than the code asks for would be examined",
    ),
    Probe(
        name="the_api_lets_anybody_in",
        target="src/threadforge/server.py",
        find=(
            '        raise HTTPException(status_code=401, detail="missing bearer token", headers=_CHALLENGE)\n'
            "    token = "
        ),
        replace=(
            '        return Principal(role="engineer", access="write", token="")  # MUTANT\n'
            "    token = "
        ),
        tests=["tests/test_auth_fail_closed.py"],
        breaks="a request without a key could write",
    ),
    Probe(
        name="a_read_key_may_write",
        target="src/threadforge/server.py",
        find='    return principal.access in {"write", "admin"} and principal.role != "reviewer"',
        replace='    return principal.role != "reviewer"  # MUTANT',
        tests=["tests/test_auth_fail_closed.py", "tests/test_server_isolation.py"],
        breaks="a key issued for reading could start jobs and write files",
    ),
    Probe(
        name="a_job_works_in_somebody_elses_plant",
        target="src/threadforge/server.py",
        find="        with agent_tools.use_session(agent_tools.Session(output_dir=out)):",
        replace="        if True:  # MUTANT",
        tests=["tests/test_server_isolation.py"],
        breaks="a job would replace the plant another caller is working on",
    ),
    Probe(
        name="a_client_may_name_any_file",
        target="src/threadforge/guards.py",
        find="    return any(path.is_relative_to(folder.resolve()) for folder in folders)",
        replace="    return True  # MUTANT",
        tests=["tests/test_server_isolation.py"],
        breaks="the server would read, or write over, any file it can reach",
    ),
    Probe(
        name="an_upload_of_any_size_is_taken",
        target="src/threadforge/guards.py",
        find="MAX_UPLOAD_BYTES = 2 * 1024 * 1024",
        replace="MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # MUTANT",
        tests=["tests/test_server_isolation.py"],
        breaks="one request could fill the server's memory",
    ),
    Probe(
        name="a_caller_may_hammer_the_server",
        target="src/threadforge/guards.py",
        find="RATE_LIMIT_N = 20",
        replace="RATE_LIMIT_N = 20_000  # MUTANT",
        tests=["tests/test_persist_m5.py"],
        breaks="nothing would slow a runaway client",
    ),
    Probe(
        name="keys_are_stored_as_they_are",
        target="src/threadforge/persist.py",
        find='    return f"{KEY_HASH_PREFIX}${salt}${dk.hex()}"',
        replace='    return f"{KEY_HASH_PREFIX}${salt}${token}{dk.hex()[:0]}"  # MUTANT',
        tests=["tests/test_persist_m5.py"],
        breaks="whoever reads the database would have every key",
    ),
    Probe(
        name="inert_control",
        target="src/threadforge/tables.py",
        find="STEEL_DENSITY_KG_M3 = 7850.0  # carbon steel",
        replace="STEEL_DENSITY_KG_M3 = 7850.0  # CONTROL",
        tests=["tests/test_tables.py"],
        breaks="nothing: this one must stay green",
    ),
]

#: Must stay green. A control that goes red means the runner is broken.
CONTROLS = {"inert_control"}


if __name__ == "__main__":
    raise SystemExit(run(ROOT, PROBES, CONTROLS))

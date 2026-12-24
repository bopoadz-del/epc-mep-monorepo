"""Values expected from the repository's own fixtures.

Shared by the tests and ``scripts/acceptance.py``.
"""

from __future__ import annotations

from typing import Any

from threadforge.rack import TIER_HIGH, TIER_LOW

# Measured C01 pin (recomputed by B22 — not a file-presence check).
C01_HYDRO_PIN: dict[str, Any] = {
    "pack_count": 6,
    "system_ids": ["SYS-MNb", "SYS-MNc", "SYS-QSa", "SYS-QSb", "SYS-WKa", "SYS-WKb"],
    "SYS-MNb": {
        "design_pressure_barg": 60.0,
        "P_T_uncapped_barg": 90.0,
        "flange_class": 400,
        "flange_rating_barg": 68.1,
        "test_pressure_barg": 68.1,
        "capped": True,
        "test_medium": "water",
    },
    "SYS-MNc": {
        "design_pressure_barg": 60.0,
        "P_T_uncapped_barg": 90.0,
        "flange_class": 400,
        "test_pressure_barg": 68.1,
        "capped": True,
        "test_medium": "water",
    },
    "SYS-WKa": {
        "design_pressure_barg": 30.0,
        "P_T_uncapped_barg": 45.0,
        "flange_class": 300,
        "test_pressure_barg": 45.0,
        "capped": False,
        "test_medium": "water",
    },
    "SYS-WKb": {
        "design_pressure_barg": 30.0,
        "flange_class": 300,
        "test_pressure_barg": 45.0,
        "test_medium": "water",
    },
    "SYS-QSa": {
        "design_pressure_barg": 30.0,
        "flange_class": 300,
        "test_pressure_barg": 45.0,
        "test_medium": "water",
    },
    "SYS-QSb": {
        "design_pressure_barg": 30.0,
        "flange_class": 300,
        "test_pressure_barg": 45.0,
        "test_medium": "water",
    },
}


IWP_RELEASE_PIN = {
    "released": ["IWP-REL-1"],
    "blocked": ["IWP-REL-2", "IWP-REL-3", "IWP-REL-4", "IWP-REL-5"],
    "released_count": 1,
    "iwp_count": 5,
}


# Rich fixture pin (service-table assignment; not a path-shape pin).
RICH_TIER_PIN: dict[str, str] = {
    "LINE-200-P-1001": TIER_HIGH,  # FEED → process
    "LINE-200-P-1002": TIER_HIGH,  # FEED → process
    "LINE-210-G-2001": TIER_HIGH,  # GAS → process
    "LINE-200-D-1010": TIER_LOW,  # DRAIN
}


# Measured on fixtures/sample_schedule.json + sample_pid.xml WPs (B26).
SAMPLE_4D_PIN: dict[str, Any] = {
    "hard_count": 1,
    "soft_count": 6,
    "craft_count": 0,
    "crane_count": 2,
    "laydown_count": 2,
    "days": {
        "2027-03-03": {"hard": 0, "soft": 0, "craft": 0, "crane": 1, "laydown": 0},
        "2027-03-08": {"hard": 0, "soft": 3, "craft": 0, "crane": 1, "laydown": 1},
        "2027-03-10": {"hard": 1, "soft": 5, "craft": 0, "crane": 1, "laydown": 2},
        "2027-03-15": {"hard": 1, "soft": 2, "craft": 0, "crane": 0, "laydown": 2},
    },
}

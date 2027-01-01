"""The rule table a session judges by, read without the service's database.

The same three sources as a run of the service, in the same order: the kit's seed
rules, the public standards table, and the project's own approved rules from the
file a model version was judged with. ``Coordinator.load_project_rules`` and
``rules.approval.read_rule_file`` do this for the service, in modules that import
its database layer; ``tests/unit/test_session.py`` holds this module to them.

The labels travel with the table. A rule nobody has checked against its source is
``unverified``, a rule that cannot honestly be applied from IFC is ``withheld``,
and a rule that governs nothing in the model was ``never_applied``. None of the
three is a rule that was satisfied.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.blocks import clearance_rules
from app.kit.systems import unreachable_rules
from app.paths import VENDOR_DIR
from app.rules import load_public_rules, unverified_rule_ids, withheld_for_scope

KIT_SEED_RULES = VENDOR_DIR / "seed_rules.json"

#: What an approved project rule governs, as ``rules.approval`` writes it.
GOVERNS_CLEARANCE, GOVERNS_ACCESS = "clearance", "access"


class RuleFileMissing(RuntimeError):
    """The session was given a project rule file that is not there."""


@dataclass
class RuleTable:
    clearance: list[Any]
    access: list[Any]
    #: Ids of loaded rules whose figure nobody has checked against the standard.
    unverified: list[str] = field(default_factory=list)
    #: Published rules that are not loaded, each with the reason.
    withheld: list[dict[str, str]] = field(default_factory=list)
    #: Loaded rules that govern nothing in the model; filled when the model is known.
    never_applied: list[dict[str, str]] = field(default_factory=list)

    def by_id(self, rule_id: str | None) -> Any | None:
        return next((r for r in (*self.clearance, *self.access) if r.rule_id == rule_id), None)

    def clause(self, rule_id: str | None) -> str | None:
        rule = self.by_id(rule_id)
        return f"{rule.source.doc} {rule.source.clause}" if rule is not None else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "clearance_rules": len(self.clearance),
            "access_rules": len(self.access),
            "unverified": list(self.unverified),
            "withheld_for_scope": list(self.withheld),
            "never_applied": list(self.never_applied),
        }


def _project_rules(path: Path, applies_to: str) -> list[Any]:
    records = json.loads(path.read_text(encoding="utf-8"))
    return list(
        clearance_rules.load_rules(
            [
                {key: value for key, value in record.items() if key != "applies_to"}
                for record in records
                if record.get("applies_to", GOVERNS_CLEARANCE) == applies_to
            ]
        )
    )


def load_rule_table(rules_path: str | Path | None = None) -> RuleTable:
    """Kit seed rules, the public table, and the project's approved rules if a file is given."""
    clearance = [*clearance_rules.load_rules(str(KIT_SEED_RULES)), *load_public_rules()]
    access: list[Any] = []
    if rules_path:
        path = Path(rules_path)
        if not path.is_file():
            raise RuleFileMissing(f"the project rule file is missing ({path})")
        clearance += _project_rules(path, GOVERNS_CLEARANCE)
        access = _project_rules(path, GOVERNS_ACCESS)
    return RuleTable(
        clearance=clearance,
        access=access,
        unverified=sorted({r.rule_id for r in clearance} & unverified_rule_ids()),
        withheld=withheld_for_scope(),
    )


def never_applied(table: RuleTable, elements: list[Any]) -> list[dict[str, str]]:
    return unreachable_rules([*table.clearance, *table.access], elements)

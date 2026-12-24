"""Carry the verification distinction into the deliverables.

The kit writes `change_set.json` and the BCF package, and it does not know about
conditional verification — that concept belongs to this service, which is what
runs the monitors. So the kit writes its output and this module adds one thing to
it: whether each entry was fully verified, accepted with checks this model could
not answer, and which checks those were, has no accepted move at all, or was
approved and does not hold any more.

It matters most here. A change set is what leaves the building: it is emailed,
imported into Revit, worked from on site. If the distinction lives only in the
service's database, then the moment the deliverable is exported it becomes
indistinguishable from a fully verified one, and every downstream reader is told
something stronger than what was measured.

Nothing under `vendor/` is edited. The kit's files are read back and enriched.
"""
from __future__ import annotations

import json
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from app.monitors import VERDICT_FAIL

FULL = "full"
CONDITIONAL = "conditional"
UNRESOLVED = "none"
NO_LONGER_HOLDS = "no_longer_holds"

_VERIFICATION = {"verified": FULL, "verified_conditional": CONDITIONAL}

#: What a reader is being told, in the deliverable itself.
VERIFICATION_NOTE = {
    FULL: "Every check of all three monitors passed against this model.",
    CONDITIONAL: (
        "No monitor objected, but this model could not answer the checks listed in "
        "unprovable_checks. Those are not passes. An engineer accepting this entry "
        "is accepting them."
    ),
    UNRESOLVED: (
        "No move is accepted for this clash. None passed the monitors, or the one that "
        "did was taken back since."
    ),
    NO_LONGER_HOLDS: (
        "This entry was approved, and other moves have changed since. Checked again, it "
        "does not hold: see objections. Do not apply it as it is."
    ),
}
#: What the whole list means. Each move was checked on top of the others.
TOGETHER_NOTE = (
    "The accepted moves were checked together, with those of the zones beside this one. "
    "An element named more than once takes all of its moves, one on top of the other. "
    "A zero move on an entry whose verification is full or conditional means that another "
    "accepted move clears this clash as well. On an entry with verification none it means "
    "nothing: no move is accepted there."
)


def verification_of(proposal: Any) -> str:
    if no_longer_holds(proposal):
        return NO_LONGER_HOLDS
    return _VERIFICATION.get(getattr(proposal, "verdict", ""), UNRESOLVED)


def objections_to(proposal: Any) -> list[str]:
    """What the monitors that refused this proposal said."""
    found = {n: getattr(proposal, f"monitor_{n}", None) or {} for n in ("geometry", "boundary", "integrity")}
    return [f"{n}: {r.get('reason')}" for n, r in found.items() if r.get("verdict") == VERDICT_FAIL]


def no_longer_holds(proposal: Any) -> bool:
    """An accepted proposal whose last check refused it.

    Only a merged one can be that: any other is taken back when it is refused.
    """
    return getattr(proposal, "verdict", "") in _VERIFICATION and bool(objections_to(proposal))


def status_of(proposal: Any) -> str:
    """The kit's word for it, which has none for a conditional verification or for this."""
    if no_longer_holds(proposal):
        return NO_LONGER_HOLDS
    return "proposed" if proposal.verdict == "verified" else proposal.verdict


def enrich_change_set(path: str | Path, by_clash: dict[str, dict[str, Any]]) -> Path:
    """Add verification status to every entry the kit wrote.

    ``by_clash`` maps clash_key to ``{"verification": ..., "unprovable_checks": [...], "objections": [...]}``.
    """
    p = Path(path)
    payload = json.loads(p.read_text(encoding="utf-8"))

    counts = dict.fromkeys(VERIFICATION_NOTE, 0)
    for entry in payload.get("entries", []):
        info = by_clash.get(entry.get("clash_id"), {})
        verification = info.get("verification", UNRESOLVED)
        entry["verification"] = verification
        entry["unprovable_checks"] = info.get("unprovable_checks", [])
        entry["verification_note"] = VERIFICATION_NOTE[verification]
        if verification == NO_LONGER_HOLDS:
            entry["objections"] = info["objections"]
        counts[verification] += 1

    payload["applying_the_moves"] = TOGETHER_NOTE
    payload["verification_summary"] = {
        "entries": sum(counts.values()),
        "fully_verified": counts[FULL],
        "conditionally_verified": counts[CONDITIONAL],
        "without_an_accepted_move": counts[UNRESOLVED],
        "no_longer_holding": counts[NO_LONGER_HOLDS],
        "note": (
            "A conditionally verified entry is one no monitor objected to and that "
            "this model could not fully check. Read unprovable_checks on each before "
            "applying it."
        ),
    }
    p.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return p


def annotate_bcf(path: str | Path, by_pair: dict[frozenset, dict[str, Any]]) -> Path:
    """Add a verification comment to every BCF topic.

    A ``Comment`` is standard BCF 2.1, so this survives into any viewer that
    reads the format rather than being an out-of-band note only this service
    understands.

    ``by_pair`` maps a frozenset of the two element GlobalIds to the same shape
    ``enrich_change_set`` takes.
    """
    p = Path(path)
    if not p.exists():
        return p

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with zipfile.ZipFile(p) as zf:
            zf.extractall(work)

        for markup in sorted(work.rglob("markup.bcf")):
            tree = ET.parse(markup)
            root = tree.getroot()

            # The kit puts both element GlobalIds in the topic title, which is
            # the one place they appear without re-parsing the viewpoint.
            title = root.findtext("./Topic/Title") or ""
            info = next(
                (v for k, v in by_pair.items() if all(gid and gid in title for gid in k)),
                None,
            )
            if info is None:
                continue

            verification = info.get("verification", UNRESOLVED)
            text = VERIFICATION_NOTE[verification]
            unprovable = info.get("unprovable_checks") or []
            if unprovable:
                text += " Not checkable here: " + ", ".join(unprovable) + "."
            if verification == NO_LONGER_HOLDS:
                text += " " + "; ".join(info["objections"]) + "."

            comment = ET.SubElement(root, "Comment", {"Guid": str(uuid.uuid4())})
            ET.SubElement(comment, "Date").text = (
                root.findtext("./Topic/CreationDate") or ""
            )
            ET.SubElement(comment, "Author").text = "mep-judge"
            ET.SubElement(comment, "Comment").text = f"Verification: {verification}. {text}"
            tree.write(markup, encoding="UTF-8", xml_declaration=True)

        # Beside its destination and under a name of its own: several runs write
        # packages at once, and a reader must find the old file or the new one.
        rebuilt = p.with_name(f".{uuid.uuid4().hex}.bcfzip")
        with zipfile.ZipFile(rebuilt, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(work.rglob("*")):
                if item.is_file():
                    zf.write(item, item.relative_to(work).as_posix())
        rebuilt.replace(p)
    return p

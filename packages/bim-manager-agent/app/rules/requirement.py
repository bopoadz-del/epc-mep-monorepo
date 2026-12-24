"""What makes two readings of a specification the same requirement.

Kept apart from the reading itself: the identity of a rule is used where
candidates are stored and approved, and nothing there may reach a language
model.
"""
from __future__ import annotations

import hashlib
import unicodedata
from typing import Any

from app.blocks.clearance_rules import WILDCARD


def normal_text(text: str) -> str:
    """Text with layout and typography levelled out, for finding a quote in it.

    PDF text breaks lines anywhere and writes "fi" as one glyph; a quote copies
    the sentence, not the glyphs.
    """
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def quote_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def requirement_id(rule: dict[str, Any], source_sha256: str) -> str:
    """A rule id made from the requirement and its document, never by a model.

    The same requirement in the same document always gets the same id, two
    different ones do not share one, and none can take the id of a rule already
    in the kit's table.
    """
    gap = float(rule["min_gap_mm"])
    systems = sorted((rule["system_a"], rule["system_b"]))
    identity = "|".join(
        [source_sha256, *systems, repr(gap), rule["axis"], normal_text(rule["quote"])]
    )
    names = "-".join("ANY" if s == WILDCARD else s.upper() for s in systems)
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:8]
    return f"SPEC-{names}-{gap:g}-{digest}"


def same_requirement(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two candidates from one document are the same sentence read twice.

    A sentence can be read twice, in two overlapping parts or two uploads of the
    file, and quoted a little longer one time than the other.
    """
    if {a["system_a"], a["system_b"]} != {b["system_a"], b["system_b"]}:
        return False
    if (a["min_gap_mm"], a["axis"]) != (b["min_gap_mm"], b["axis"]):
        return False
    quote_a, quote_b = normal_text(a["quote"]), normal_text(b["quote"])
    return quote_a in quote_b or quote_b in quote_a


__all__ = ["normal_text", "quote_hash", "requirement_id", "same_requirement"]

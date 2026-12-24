"""The only place in this service where a language model may be called.

One use is allowed, and it decides nothing. **Rule extraction** turns a project
specification into candidate clearance rules. Every candidate carries the clause
it came from, the sentence it was read in and the hash of that sentence, and no
candidate becomes a rule until a person approves it. The model proposes; the
engineer decides; the citation makes the decision checkable.

Everything else is forbidden. No language model touches whether two solids
clash, whether a monitor passed, or whether a zone may merge. Those questions
have measurable answers, and a system that asks a model to guess at a measurable
answer has chosen fluency over correctness in the one place where correctness is
the entire product.

``tests/unit/test_llm_boundary.py`` enforces this mechanically: it follows the
imports of every decision module and fails if any of them can reach an LLM
client. The rule is written here in prose so a reader understands it, and there
so it cannot quietly stop being true.
"""
from __future__ import annotations

from app.llm.client import LLMClient, LLMUnavailable, LLMUnusableAnswer, get_client

__all__ = ["LLMClient", "LLMUnavailable", "LLMUnusableAnswer", "get_client"]

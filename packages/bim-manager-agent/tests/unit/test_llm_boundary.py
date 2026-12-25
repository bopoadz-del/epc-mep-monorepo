"""The LLM boundary, enforced mechanically.

``app/llm/__init__.py`` states the rule in prose: a language model may extract
candidate rules from a specification, and may not participate in any decision.
Prose does not survive refactoring. This test does.

It walks the source of every module that decides something -- what clashes, what
a monitor concluded, what gets committed, what a reviewer's action does -- and
fails if any of them can reach a model, directly or through an import chain.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent.parent / "app"

#: Modules that decide. Nothing here may reach a language model.
DECISION_MODULES = [
    "kit/distance.py",
    "kit/engine.py",
    "kit/joints.py",
    "kit/systems.py",
    "monitors/base.py",
    "monitors/geometry.py",
    "monitors/boundary.py",
    "monitors/integrity.py",
    "monitors/__init__.py",
    "agents/coordinator.py",
    "agents/zone_resolver.py",
    "agents/zoning.py",
    "agents/results.py",
    "rules/__init__.py",
    "rules/approval.py",
    "rules/requirement.py",
    "ledger.py",
    "pipeline.py",
    "review.py",
    "models.py",
]

FORBIDDEN_ROOTS = {
    "anthropic",
    "openai",
    "google",
    "cohere",
    "mistralai",
    "ollama",
    "langchain",
    "llama_cpp",
    "transformers",
    "litellm",
}


def _imports(path: Path) -> set[str]:
    """Every module name imported by this file, including inside functions."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def _module_name(path: Path) -> str:
    parts = path.relative_to(APP.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


APP_MODULES = {_module_name(p): p for p in APP.rglob("*.py")}


def _app_imports(path: Path) -> set[str]:
    """The app modules ``path`` imports, ``from package import module`` included.

    Importing a module runs the packages above it too, so those are followed as
    well.
    """
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    for name in list(found):
        parts = name.split(".")
        found.update(".".join(parts[:i]) for i in range(1, len(parts)))
    return found & set(APP_MODULES)


def _chain_to_a_model(start: str) -> list[str] | None:
    """The shortest import path from ``start`` into ``app.llm``, if there is one."""
    queue, seen = [[start]], {start}
    while queue:
        chain = queue.pop(0)
        for name in sorted(_app_imports(APP_MODULES[chain[-1]]) - seen):
            if name == "app.llm" or name.startswith("app.llm."):
                return [*chain, name]
            seen.add(name)
            queue.append([*chain, name])
    return None


@pytest.mark.parametrize("relative", DECISION_MODULES)
def test_no_chain_of_imports_leads_from_a_decision_to_a_language_model(relative):
    chain = _chain_to_a_model(_module_name(APP / relative))
    assert chain is None, f"a decision module can reach a language model: {' -> '.join(chain)}"


def test_the_import_walk_would_find_a_chain_if_there_were_one():
    """The route module may reach the model, through another module, and is found."""
    assert _chain_to_a_model("app.api.rules") is not None
    assert _chain_to_a_model("app.main") == ["app.main", "app.api.rules", "app.llm"]


@pytest.mark.parametrize("relative", DECISION_MODULES)
def test_decision_modules_cannot_reach_a_language_model(relative):
    path = APP / relative
    assert path.exists(), f"{relative} is listed as a decision module but does not exist"

    for name in _imports(path):
        root = name.split(".")[0]
        assert root not in FORBIDDEN_ROOTS, (
            f"{relative} imports {name}. Clash judgement, monitor verdicts and merge "
            f"decisions are measured, never generated."
        )
        assert not name.startswith("app.llm"), (
            f"{relative} imports {name}. The LLM boundary allows rule extraction "
            f"only; this module decides something."
        )


def test_the_decision_module_list_covers_what_actually_decides():
    """A new decision module must be added to the list above, not forgotten.

    Without this, the boundary erodes the quiet way: someone adds
    ``agents/scheduler.py``, it is never listed, and the guard above keeps
    passing while the new module does whatever it likes.
    """
    listed = {str(APP / r) for r in DECISION_MODULES}
    deciding_dirs = [APP / "monitors", APP / "agents", APP / "kit", APP / "rules"]
    actual = {
        str(p)
        for d in deciding_dirs
        for p in d.glob("*.py")
        if p.name != "__init__.py" or d.name in ("monitors", "rules")
    }
    missing = sorted(Path(p).relative_to(APP).as_posix() for p in actual - listed)
    assert not missing, (
        f"these modules decide things but are not covered by the LLM boundary test: {missing}"
    )


def test_llm_package_is_the_only_place_that_imports_a_model_client():
    offenders = []
    for path in APP.rglob("*.py"):
        if "llm" in path.parts:
            continue
        for name in _imports(path):
            if name.split(".")[0] in FORBIDDEN_ROOTS:
                offenders.append(f"{path.relative_to(APP)}: {name}")
    assert not offenders, f"LLM clients outside app/llm/: {offenders}"

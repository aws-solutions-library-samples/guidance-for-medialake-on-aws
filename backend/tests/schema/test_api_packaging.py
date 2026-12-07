"""Packaging guard: the API Lambda ZIP must not import the ``workers`` package.

Per the repo's Lambda packaging rules (AGENTS.md): the schema API Lambda ZIP
contains only ``backend/src/schema/api/``, and the domain-schema layer serves
only ``domain/`` and ``infra/`` at ``/opt/python/``. The ``workers/`` package
is NEVER present in the deployed API Lambda. Any ``from workers ...`` / ``import
workers`` under ``api/`` therefore raises ``ModuleNotFoundError`` at runtime —
even though local pytest masks it (the test runner puts ``backend/src/schema``
on ``sys.path``).

This static scan rejects that class of bug for the whole ``api/`` tree, so it
also protects future routes — not just the capabilities route that first hit
it.
"""

from __future__ import annotations

import ast
from pathlib import Path

# backend/src/schema/api — the tree that becomes the API Lambda ZIP.
_API_ROOT = Path(__file__).resolve().parents[2] / "src" / "schema" / "api"


def _api_python_files() -> list[Path]:
    return sorted(p for p in _API_ROOT.rglob("*.py") if "__pycache__" not in p.parts)


def _imports_workers(tree: ast.AST) -> list[str]:
    """Return offending import statements (as source-ish strings) in *tree*.

    Catches every form that would pull in the ``workers`` package:
    - ``import workers`` / ``import workers.foo``
    - ``from workers import x`` / ``from workers.foo import y``
    - lazy (function-local) variants of the above — an ``ast`` walk sees them
      regardless of nesting, which a top-of-file grep would miss.
    """
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "workers" or alias.name.startswith("workers."):
                    offenders.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            # ``level == 0`` → absolute import (the packaging-relevant case).
            if node.level == 0 and (module == "workers" or module.startswith("workers.")):
                names = ", ".join(a.name for a in node.names)
                offenders.append(f"from {module} import {names}")
    return offenders


def test_api_lambda_does_not_import_workers_package():
    """No module under ``api/`` may import from the ``workers`` package."""
    api_files = _api_python_files()
    # Sanity: the scan is actually pointed at real files.
    assert api_files, f"no python files found under {_API_ROOT}"

    violations: dict[str, list[str]] = {}
    for path in api_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        offenders = _imports_workers(tree)
        if offenders:
            violations[str(path.relative_to(_API_ROOT))] = offenders

    assert not violations, (
        "API Lambda modules must not import the 'workers' package — it is not "
        "packaged into the API Lambda ZIP (AGENTS.md). Move shared logic into "
        "infra/ (served by the domain layer) instead. Offenders:\n"
        + "\n".join(
            f"  {file}: {'; '.join(imports)}" for file, imports in sorted(violations.items())
        )
    )

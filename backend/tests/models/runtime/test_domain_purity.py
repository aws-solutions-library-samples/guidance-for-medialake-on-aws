"""The runtime domain stays pure: no AWS SDK and no ``print`` (AGENTS.md backend rules 1, 6).

``backend/tests/guardrails/test_domain_has_no_aws_sdk.py`` scans ``*/domain/**`` only, which
does not reach ``models/runtime``. Two places own AWS adapters and are exempt, only from the
SDK rule: a driver's own control adapter package (``drivers/<id>/``, task 1.3), the
``infra/`` package (the ``models-runtime`` table adapter, task 1.0b) and ``location_code/``, the
agent and gateway deployed into each location, which are whole Lambdas of their own.
``state/`` is domain.
"""

from __future__ import annotations

import ast
from pathlib import Path

from .paths import RUNTIME_SRC

FORBIDDEN_ROOTS = frozenset({"boto3", "botocore", "aiobotocore", "aioboto3"})


def _files(*, include_driver_packages: bool) -> list[Path]:
    out = []
    for p in sorted(RUNTIME_SRC.rglob("*.py")):
        rel = p.relative_to(RUNTIME_SRC).parts
        in_driver_pkg = len(rel) >= 3 and rel[0] == "drivers"
        in_adapter_pkg = in_driver_pkg or rel[0] in ("infra", "location_code")
        if in_adapter_pkg and not include_driver_packages:
            continue
        out.append(p)
    return out


def test_domain_modules_import_no_aws_sdk() -> None:
    hits = []
    for path in _files(include_driver_packages=False):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom) and node.level == 0
                else []
            )
            hits += [
                f"{path.name}:{node.lineno} {n}"
                for n in names
                if n.split(".")[0] in FORBIDDEN_ROOTS
            ]
    assert not hits, hits


def test_no_print_anywhere_in_the_package() -> None:
    hits = []
    for path in _files(include_driver_packages=True):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "print":
                hits.append(f"{path.name}:{node.lineno}")
    assert not hits, hits


def test_the_scan_covers_the_package() -> None:
    names = {p.name for p in _files(include_driver_packages=False)}
    assert {"manifest.py", "driver_registry.py", "capability_policy.py", "base.py"} <= names
    # the runtime-table domain (task 1.0b) is scanned; its adapter is not
    assert {"entities.py", "placement.py", "placement_rules.py", "preview.py", "status.py"} <= names
    assert "runtime_table.py" not in names


def test_table_schema_is_stdlib_only() -> None:
    """CDK loads ``infra/table_schema.py`` directly: no boto3, no package imports."""
    tree = ast.parse((RUNTIME_SRC / "infra" / "table_schema.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module in {"__future__", "typing"}, node.module
        if isinstance(node, ast.Import):
            assert all(a.name in {"copy"} for a in node.names)

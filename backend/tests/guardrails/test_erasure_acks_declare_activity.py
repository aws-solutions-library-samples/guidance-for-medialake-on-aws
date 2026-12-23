"""Every tenant-erasure acknowledgement is the same critical activity.

``TenantDataErased`` is published by every domain that holds tenant data, and the
Activity log lists one row per domain when a tenant is deleted. Found live: three
domains declared the block (critical), the others declared ``None`` or published a
plain dict, so one deletion showed as a mix of critical and unlabelled info rows.

The ack classes live in ``domain/events.py`` and in several worker modules the
general activity guardrail does not scan, so this test finds every class of that
name in ``backend/src`` by its source and requires the canonical declaration.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from shared_utilities.tenant_erasure import ERASURE_ACK_ACTIVITY

SRC = Path(__file__).resolve().parents[2] / "src"


def _ack_classes() -> list[tuple[str, ast.ClassDef]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        if ".venv" in path.parts or "tests" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "class TenantDataErased" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ClassDef) and node.name == "TenantDataErased":
                found.append((str(path.relative_to(SRC)), node))
    return found


ACKS = _ack_classes()


def test_the_scan_finds_the_ack_classes():
    assert len(ACKS) >= 10, [p for p, _ in ACKS]


@pytest.mark.parametrize(("path", "node"), ACKS, ids=[p for p, _ in ACKS])
def test_each_ack_class_declares_the_canonical_activity(path, node):
    declared = None
    for stmt in node.body:
        target = getattr(stmt, "target", None)
        if (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(target, ast.Name)
            and target.id == "activity"
        ):
            declared = ast.literal_eval(stmt.value) if stmt.value is not None else None
    assert declared == ERASURE_ACK_ACTIVITY, f"{path}: activity = {declared!r}"

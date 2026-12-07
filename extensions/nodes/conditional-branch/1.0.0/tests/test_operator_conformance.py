"""Conformance test for the conditional-branch operator table (CB-8).

Asserts that the Python ``_apply_operator`` function matches EVERY fixture
in ``operator-conformance.json`` — the single source of truth that is ALSO
validated by the TypeScript test in
``frontend/src/features/workflow-canvas/__tests__/conditionalBranchConformance.test.ts``.

Special sentinel values in ``field_value``:
  ``"__REPEAT_a_10000__"`` → ``"a" * 10000``
  ``"__REPEAT_a_10001__"`` → ``"a" * 10001``

Run with:
    PYTHONPATH=layers/node-middleware-python/python \\
        pytest extensions/nodes/conditional-branch/1.0.0/tests/test_operator_conformance.py -q
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import pytest

# Add src to path so we can import handler._apply_operator directly.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from handler import _apply_operator  # noqa: E402

# Path to the fixtures file (sibling of this file's parent directory).
_FIXTURES_PATH = os.path.join(
    os.path.dirname(__file__), "..", "operator-conformance.json"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _resolve_sentinel(value: Any) -> Any:
    """Expand sentinel strings to their real values."""
    if value == "__REPEAT_a_10000__":
        return "a" * 10_000
    if value == "__REPEAT_a_10001__":
        return "a" * 10_001
    return value


def _load_fixtures() -> list[dict]:
    with open(_FIXTURES_PATH, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Dynamic test generation from the conformance fixtures
# ---------------------------------------------------------------------------

def _fixture_id(fixture: dict) -> str:
    """Human-readable pytest id for a fixture."""
    comment = fixture.get("_comment", "")
    op = fixture.get("operator", "?")
    fv = fixture.get("field_value")
    v = fixture.get("value")
    vt = fixture.get("value_type", "")
    exp = fixture.get("expected", "?")
    if comment:
        label = comment.strip("= ").strip()
        return f"{op}|{label}|exp={exp}"
    return f"{op}|fv={fv!r}|v={v!r}|vt={vt}|exp={exp}"


_fixtures = _load_fixtures()


@pytest.mark.parametrize(
    "fixture",
    _fixtures,
    ids=[_fixture_id(f) for f in _fixtures],
)
def test_operator_conformance(fixture: dict) -> None:
    """Each fixture asserts ``_apply_operator`` agrees with ``expected``.

    Exceptions raised by the operator are caught here (mirroring the
    production handler's try/except) and treated as ``False``.
    """
    operator: str = fixture["operator"]
    field_value: Any = _resolve_sentinel(fixture["field_value"])
    rule_value: Any = fixture["value"]
    value_type: str | None = fixture.get("value_type")
    expected: bool = fixture["expected"]

    try:
        result = _apply_operator(field_value, operator, rule_value, value_type)
    except Exception:
        # Operator errors are treated as no-match in production.
        result = False

    assert result == expected, (
        f"Operator '{operator}' with field_value={field_value!r}, "
        f"value={rule_value!r}, value_type={value_type!r} "
        f"→ expected {expected!r} but got {result!r}"
    )

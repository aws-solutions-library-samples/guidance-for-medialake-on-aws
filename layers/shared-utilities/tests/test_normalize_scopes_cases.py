"""The scope-size cases the Assign screen's browser port is held to.

The Assign screen warns when a member's permissions near the token's 2,048-byte limit. It
measures them in the browser with a port of ``normalize_scopes``. This file pins the cases in
``fixtures/normalize_scopes_cases.json`` to the Python function; the frontend test
(``frontend/src/features/settings/permissions/__tests__/tokenSize.test.ts``) reads the same file
and holds the port to the same answers, so the two cannot drift apart.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from shared_utilities.permissions import normalize_scopes
from shared_utilities.system_permission_sets import (
    SYSTEM_EDITOR_ID,
    SYSTEM_PERMISSION_SETS,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
)

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "normalize_scopes_cases.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_fixture_matches_normalize_scopes(case: dict) -> None:
    normalized = normalize_scopes(case["scopes"])
    assert normalized == case["normalized"]
    assert len(",".join(normalized).encode("utf-8")) == case["bytes"]


@pytest.mark.parametrize(
    ("name", "set_id"),
    [
        ("system viewer set", SYSTEM_VIEWER_ID),
        ("system administrator set", TENANT_ADMINISTRATORS_ID),
    ],
)
def test_fixture_role_cases_are_the_live_sets(name: str, set_id: str) -> None:
    """The screen measures a member from their role's set, so these must be the live sets."""
    live = sorted(k for k, v in SYSTEM_PERMISSION_SETS[set_id]["permissions"].items() if v)
    assert next(c for c in CASES if c["name"] == name)["scopes"] == live


def test_fixture_editor_case_is_the_live_editor_set() -> None:
    """The big case is today's Editor set, so it moves when the Editor set changes."""
    live = sorted(
        k for k, v in SYSTEM_PERMISSION_SETS[SYSTEM_EDITOR_ID]["permissions"].items() if v
    )
    case = next(c for c in CASES if c["name"] == "system editor set")
    assert case["scopes"] == live

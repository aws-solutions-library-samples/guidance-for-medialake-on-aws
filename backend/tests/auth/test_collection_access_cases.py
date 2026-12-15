"""The authorizer bundle copy of the collection access module against the shared fixtures.

``contracts/auth/collection-access.cases.json`` is also run against the shared-utilities
copy by ``backend/tests/collections/test_collection_access_cases.py``. The two copies are
byte-identical (``backend/tests/guardrails/test_collection_access_copy_in_sync.py``), so
both suites pass or fail together.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import collection_access as access  # the authorizer bundle's bare import
import pytest

_CASES_FILE = Path(__file__).resolve().parents[3] / "contracts/auth/collection-access.cases.json"
_DOC = json.loads(_CASES_FILE.read_text(encoding="utf-8"))
_CASES = _DOC["cases"]


def _now(case: dict) -> datetime:
    return datetime.fromisoformat(case["now"].replace("Z", "+00:00"))


def test_fixture_file_is_large_enough_and_names_are_unique() -> None:
    names = [c["name"] for c in _CASES]
    assert len(_CASES) >= 60
    assert len(set(names)) == len(names)


@pytest.mark.parametrize("case", _CASES, ids=[c["name"] for c in _CASES])
def test_fixture_case(case: dict) -> None:
    expect = case["expect"]
    decision = access.effective_access(
        case["caller"],
        case["rows"],
        _now(case),
        tenant_wide_allowed=case["tenant_wide_allowed"],
    )
    level = access.Level[expect["level"].upper()]
    assert decision.level == level
    assert (
        access.effective_level(
            case["caller"],
            case["rows"],
            _now(case),
            tenant_wide_allowed=case["tenant_wide_allowed"],
        )
        == level
    )
    assert decision.can_delete is expect["can_delete"]
    assert decision.deleted is expect["deleted"]
    assert decision.source_id == expect["source_id"]

    # The capability helpers follow the documented thresholds. A deleted collection
    # allows only delete (to recover or purge it).
    live = not expect["deleted"]
    assert access.can_read(decision) is (live and level >= access.Level.VIEWER)
    assert access.can_write_contents(decision) is (live and level >= access.Level.CONTRIBUTOR)
    assert access.can_edit(decision) is (live and level >= access.Level.EDITOR)
    assert access.can_share(decision) is (live and level >= access.Level.ADMIN)
    assert access.can_delete(decision) is expect["can_delete"]
    assert access.can_transfer(decision) is (expect["can_delete"] and live)


def test_levels_are_ordered() -> None:
    order = ["none", "viewer", "contributor", "editor", "admin", "owner"]
    assert [access.Level[n.upper()] for n in order] == sorted(access.Level)
    assert list(access.Level) == [access.Level[n.upper()] for n in order]


def test_naive_now_is_read_as_utc() -> None:
    rows = [
        {
            "id": "c",
            "status": "active",
            "owner": {"kind": "user", "id": "o"},
            "parent_id": None,
            "inherit": True,
            "grants": {"users": {"u": {"level": "viewer", "expiresAt": "2026-06-02T00:00:00Z"}}},
        }
    ]
    caller = {"user_id": "u", "tenant_id": "t", "is_tenant_admin": False, "team_roles": {}}
    assert access.effective_level(caller, rows, datetime(2026, 6, 1, 12, 0)) == access.Level.VIEWER
    assert (
        access.effective_level(caller, rows, datetime(2026, 6, 3, tzinfo=UTC)) == access.Level.NONE
    )


def test_inputs_are_not_mutated() -> None:
    case = next(c for c in _CASES if c["name"] == "child raises above parent")
    before = json.dumps(case, sort_keys=True)
    access.effective_access(case["caller"], case["rows"], _now(case))
    assert json.dumps(case, sort_keys=True) == before


def test_module_has_only_standard_library_imports() -> None:
    source = Path(access.__file__).read_text(encoding="utf-8")
    imports = {
        line.split()[1].split(".")[0]
        for line in source.splitlines()
        if line.startswith(("import ", "from "))
    }
    assert imports <= {"__future__", "dataclasses", "datetime", "enum", "typing"}

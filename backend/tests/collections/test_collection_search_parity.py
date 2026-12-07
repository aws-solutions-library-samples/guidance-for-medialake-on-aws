"""The OpenSearch visibility filter must admit exactly what ``can_read`` admits.

The predicate now has two implementations: ``validation.can_read``, which inspects a
record, and ``collection_search.visibility_clauses``, which cannot — evaluating it
per-document would require fetching the documents, which is the scan the index replaces.

Two implementations of one authorization rule is a standing hazard: a divergence is either
a data leak (the query admits what ``can_read`` refuses) or invisible data (the query
refuses what ``can_read`` admits, and collections silently disappear from listings). So
these tests drive BOTH from the same fixtures and evaluate the query clauses against the
same records, rather than asserting on query JSON shape — a shape assertion passes happily
while the meaning drifts.

The evaluator below is a deliberately small, readable interpreter of the clause subset
this module emits. It is not a general OpenSearch implementation, and it should stay
small: if the filter ever needs a clause the evaluator cannot express, that is the signal
the filter has outgrown what can be verified without a real index.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

_src = str(Path(__file__).resolve().parents[2] / "src" / "collections")
if _src not in sys.path:
    sys.path.insert(0, _src)


from domain import collection_search as cs  # noqa: E402
from domain import validation  # noqa: E402
from domain.models import Collection, ShareGrant  # noqa: E402


def _load_index_document():
    """Load the index worker's projection by PATH, not by module name.

    Putting the worker's directory on ``sys.path`` makes the bare name ``handler``
    ambiguous — the API handler and the worker handler are both called that — and it broke
    45 unrelated collections tests that import the API one.
    """
    import importlib.util

    path = Path(_src) / "workers" / "index_collections" / "handler.py"
    spec = importlib.util.spec_from_file_location("collections_index_worker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._document


index_document = _load_index_document()

#: The clock BOTH implementations see.
#:
#: Must be the real current time, not a pinned instant. `can_read` takes no clock and reads
#: the wall clock itself, while the query builder is handed `now=` — so a pinned fixture puts
#: the two sides on different clocks, and the moment real time passes the pinned "future"
#: expiry they disagree for a reason that has nothing to do with either implementation. That
#: is exactly what happened: pinned to 2026-08-19 12:00, a FUTURE of +1 day, and the suite
#: began failing the next afternoon. A parity test compared under two clocks is not a parity
#: test.
#:
#: The ±1 day offsets below are far larger than any plausible test duration, so nothing here
#: is timing-sensitive.
NOW = datetime.now(UTC)
NOW_ISO = NOW.isoformat()
PAST = (NOW - timedelta(days=1)).isoformat()
FUTURE = (NOW + timedelta(days=1)).isoformat()

ME = "user-me"
MY_TEAM = "team-mine"
OTHER_TEAM = "team-other"


# ---------------------------------------------------------------------------
# A minimal evaluator for the clause subset `visibility_clauses` emits
# ---------------------------------------------------------------------------
def _matches(clause: dict[str, Any], doc: dict[str, Any]) -> bool:
    if "term" in clause:
        ((field, expected),) = clause["term"].items()
        return expected in _values(doc, field)
    if "terms" in clause:
        ((field, options),) = clause["terms"].items()
        # A keyword field may hold an ARRAY, and a terms filter matches when ANY element
        # is in the option list. Treating the array as a single value is what made every
        # `readable_by` case look like a refusal.
        return any(value in options for value in _values(doc, field))
    if "exists" in clause:
        return _get(doc, clause["exists"]["field"]) is not None
    if "range" in clause:
        ((field, spec),) = clause["range"].items()
        value = _get(doc, field)
        return value is not None and value > spec["gt"]
    if "nested" in clause:
        path = clause["nested"]["path"]
        return any(
            _matches(clause["nested"]["query"], {**doc, path: [item]})
            for item in (doc.get(path) or [])
        )
    if "bool" in clause:
        body = clause["bool"]
        if any(not _matches(c, doc) for c in body.get("filter", [])):
            return False
        if any(not _matches(c, doc) for c in body.get("must", [])):
            return False
        if any(_matches(c, doc) for c in body.get("must_not", [])):
            return False
        should = body.get("should", [])
        return not (should and not any(_matches(c, doc) for c in should))
    raise AssertionError(f"evaluator cannot express this clause: {clause}")


def _values(doc: dict[str, Any], field: str) -> list[Any]:
    """Field values as a list, since a keyword field may hold one value or many."""
    value = _get(doc, field)
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _get(doc: dict[str, Any], field: str) -> Any:
    """Resolve a field path, including one level of nested-array context."""
    if field.startswith("sharedWith."):
        grants = doc.get("sharedWith") or []
        if not grants:
            return None
        return grants[0].get(field.split(".", 1)[1])
    current: Any = doc
    for part in field.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _admits(doc: dict[str, Any], *, is_tenant_admin: bool = False) -> bool:
    clauses = cs.visibility_clauses(
        user_id=ME, is_tenant_admin=is_tenant_admin, team_ids={MY_TEAM}, now=NOW_ISO
    )
    if clauses is None:
        return True
    return any(_matches(c, doc) for c in clauses)


# ---------------------------------------------------------------------------
# Fixtures spanning every branch of can_read
# ---------------------------------------------------------------------------
def _collection(**over: Any) -> Collection:
    base: dict[str, Any] = {
        "tenant_id": "t1",
        "collection_id": "c1",
        "name": "c",
        "status": "active",
        "owner_id": "someone-else",
        "created_at": NOW_ISO,
        "updated_at": NOW_ISO,
        "created_by": "someone-else",
    }
    base.update(over)
    return Collection.model_validate(base)


def _document(collection: Collection) -> dict[str, Any]:
    """The document the INDEX WORKER actually writes.

    Deliberately the real ``_document``, not a copy. A hand-rolled projection here is how
    this test drifts from production and then agrees with itself about the wrong data —
    which is exactly what happened when ``readable_by`` was added to the worker and this
    file kept building documents without it.
    """
    item: dict[str, Any] = {
        "PK": f"TENANT#{collection.tenant_id}#COLLECTION#{collection.collection_id}",
        "SK": "META#CORE",
        "tenant_id": collection.tenant_id,
        "collection_id": collection.collection_id,
        "status": collection.status,
        "name": collection.name,
    }
    if collection.owner_id:
        item["owner_id"] = collection.owner_id
    if collection.owner_team_id:
        item["owner_team_id"] = collection.owner_team_id
    for attribute in ("shared_with_users", "shared_with_teams"):
        grants = getattr(collection, attribute) or {}
        if grants:
            item[attribute] = {
                principal_id: {
                    "permission": grant.permission,
                    **({"expires_at": grant.expires_at} if grant.expires_at else {}),
                }
                for principal_id, grant in grants.items()
            }
    return index_document(item)


CASES: list[tuple[str, Collection, bool]] = [
    ("owned by me", _collection(owner_id=ME), True),
    ("owned by someone else", _collection(owner_id="other"), False),
    ("owned by my team", _collection(owner_id=None, owner_team_id=MY_TEAM), True),
    ("owned by another team", _collection(owner_id=None, owner_team_id=OTHER_TEAM), False),
    (
        "shared with me, no expiry",
        _collection(shared_with_users={ME: ShareGrant(permission="viewer")}),
        True,
    ),
    (
        "shared with me, expiry in the future",
        _collection(shared_with_users={ME: ShareGrant(permission="viewer", expires_at=FUTURE)}),
        True,
    ),
    (
        "shared with me, EXPIRED",
        _collection(shared_with_users={ME: ShareGrant(permission="viewer", expires_at=PAST)}),
        False,
    ),
    (
        "shared with my team",
        _collection(shared_with_teams={MY_TEAM: ShareGrant(permission="viewer")}),
        True,
    ),
    (
        "shared with my team, EXPIRED",
        _collection(shared_with_teams={MY_TEAM: ShareGrant(permission="viewer", expires_at=PAST)}),
        False,
    ),
    (
        "shared with a team I am not in",
        _collection(shared_with_teams={OTHER_TEAM: ShareGrant(permission="viewer")}),
        False,
    ),
    (
        "shared with another user only",
        _collection(shared_with_users={"someone": ShareGrant(permission="viewer")}),
        False,
    ),
]


@pytest.mark.parametrize(("label", "collection", "expected"), CASES, ids=[c[0] for c in CASES])
class TestVisibilityParity:
    def test_can_read_agrees(self, label: str, collection: Collection, expected: bool) -> None:
        assert validation.can_read(collection, ME, team_roles={MY_TEAM: "viewer"}) is expected, (
            f"can_read disagrees with the fixture for: {label}"
        )

    def test_the_query_filter_agrees(
        self, label: str, collection: Collection, expected: bool
    ) -> None:
        assert _admits(_document(collection)) is expected, (
            f"the index filter disagrees with can_read for: {label}. A false positive is "
            "a data leak; a false negative makes collections vanish from listings."
        )


class TestTenantAdmin:
    def test_admin_is_unrestricted(self) -> None:
        assert cs.visibility_clauses(user_id=ME, is_tenant_admin=True, team_ids={MY_TEAM}) is None

    def test_admin_sees_a_collection_no_one_shared(self) -> None:
        doc = _document(_collection(owner_id="other"))
        assert _admits(doc, is_tenant_admin=True) is True

    def test_a_non_admin_with_no_teams_still_gets_a_usable_filter(self) -> None:
        clauses = cs.visibility_clauses(user_id=ME, is_tenant_admin=False, team_ids=set())
        # Never an empty list: as a `should` with minimum_should_match 1 it would match
        # nothing, hiding the user's OWN collections.
        assert clauses and len(clauses) >= 2


class TestDenormalisedAuthIsExact:
    """`readable_by` is auth as data, so what the worker puts in it is a security decision."""

    def test_an_expiring_share_never_enters_readable_by(self) -> None:
        # A flat list cannot express "until". A principal in here is readable forever as
        # far as the query is concerned, so an expiring grant must stay nested.
        doc = _document(
            _collection(shared_with_users={ME: ShareGrant(permission="viewer", expires_at=FUTURE)})
        )
        assert f"user:{ME}" not in doc["readable_by"]
        assert doc["has_expiring_shares"] is True

    def test_a_permanent_share_does_enter_readable_by(self) -> None:
        doc = _document(_collection(shared_with_users={ME: ShareGrant(permission="viewer")}))
        assert f"user:{ME}" in doc["readable_by"]
        assert doc["has_expiring_shares"] is False

    def test_owner_and_owning_team_are_both_present(self) -> None:
        doc = _document(_collection(owner_id=ME, owner_team_id=MY_TEAM))
        assert set(doc["readable_by"]) == {f"user:{ME}", f"team:{MY_TEAM}"}

    def test_principals_are_prefixed_so_kinds_cannot_cross_match(self) -> None:
        # A team id equal to a user id must not grant user access, or vice versa.
        collision = "same-id"
        doc = _document(_collection(owner_id=None, owner_team_id=collision))
        assert doc["readable_by"] == [f"team:{collision}"]
        tokens = cs.principal_tokens(collision, set())
        assert tokens == [f"user:{collision}"]
        assert not set(tokens) & set(doc["readable_by"])

    def test_the_field_is_stable_across_reindexes(self) -> None:
        """An unstable ordering makes every re-index look like a change."""
        collection = _collection(
            owner_id=ME,
            shared_with_users={
                "z": ShareGrant(permission="viewer"),
                "a": ShareGrant(permission="viewer"),
            },
        )
        assert _document(collection)["readable_by"] == _document(collection)["readable_by"]
        assert _document(collection)["readable_by"] == sorted(_document(collection)["readable_by"])

"""The projection reader: a collection's row plus its path, ordered for the access module.

Backs the decision path of the custom authorizer and the WebSocket subscribe check. Rows
are written with the real mapper and conditional writer (T2.1) into moto's DynamoDB, then
read back, so the reader is tested against the shape the table really holds. Both copies
of the reader (the layer's and the authorizer bundle's) run the same cases.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

_REPO = Path(__file__).resolve().parents[3]
_WORKER = _REPO / "backend" / "src" / "auth" / "workers" / "collection_access"
if str(_WORKER) not in sys.path:
    sys.path.append(str(_WORKER))

import collection_access as access  # noqa: E402  (the authorizer bundle's bare import)
import projection_mapper as mapper  # noqa: E402
import projection_reader as bundle_reader  # noqa: E402
import projection_writer as writer  # noqa: E402

from shared_utilities import authz_projection_reader as layer_reader  # noqa: E402

TABLE = "test-authz-projection"
TENANT = "tenant-1"
NOW = "2026-12-08T10:00:05+00:00"
AT = datetime(2026, 12, 8, 10, 0, 5, tzinfo=UTC)


@pytest.fixture(params=[layer_reader, bundle_reader], ids=["layer", "authorizer-bundle"])
def reader(request):
    return request.param


@pytest.fixture
def ddb():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield resource


def _detail(collection_id: str, **overrides: Any) -> dict:
    detail = {
        "event_id": f"evt-{collection_id}-{overrides.get('version', 1)}",
        "tenant_id": TENANT,
        "collection_id": collection_id,
        "version": 1,
        "pathVersion": 0,
        "status": "active",
        "owner": {"kind": "user", "id": "owner-1"},
        "parent_id": None,
        "path": [],
        "inherit": True,
        "grants": {"users": {}, "teams": {}, "tenant": {}},
    }
    detail.update(overrides)
    return detail


def _put(ddb, collection_id: str, **overrides: Any) -> None:
    row = mapper.map_event(
        "media-lake.collections", "CollectionAccessChanged", _detail(collection_id, **overrides)
    )
    writer.write_row(ddb.Table(TABLE), row, now=NOW)


def _chain(ddb, depth: int, **leaf: Any) -> list[str]:
    """Collections ``c0`` (root) .. ``c{depth}`` (leaf); returns the ids root first."""
    ids = [f"c{i}" for i in range(depth + 1)]
    for index, cid in enumerate(ids):
        extra = leaf if index == depth else {}
        _put(
            ddb,
            cid,
            parent_id=ids[index - 1] if index else None,
            path=ids[:index],
            **extra,
        )
    return ids


def _read(reader, ddb, collection_id: str, tenant: str = TENANT, **kwargs: Any):
    return reader.read_collection_path(ddb, TABLE, tenant, collection_id, **kwargs)


class _CountingResource:
    """Wraps a boto3 resource and records which reads were made, and their consistency."""

    def __init__(self, inner):
        self._inner = inner
        self.calls: list[tuple[str, int, bool]] = []

    def Table(self, name):  # noqa: N802 - boto3 API
        outer, table = self, self._inner.Table(name)

        class _Table:
            def get_item(self, **kwargs):
                outer.calls.append(("get_item", 1, kwargs.get("ConsistentRead") is True))
                return table.get_item(**kwargs)

        return _Table()

    def batch_get_item(self, **kwargs):
        for request in kwargs["RequestItems"].values():
            self.calls.append(
                ("batch_get_item", len(request["Keys"]), request.get("ConsistentRead") is True)
            )
        return self._inner.batch_get_item(**kwargs)


class TestRowsAndOrdering:
    def test_a_root_is_one_get_item_and_no_batch(self, reader, ddb):
        _put(ddb, "root")
        counting = _CountingResource(ddb)
        path = _read(reader, counting, "root")
        assert [r["id"] for r in path.rows] == ["root"]
        assert counting.calls == [("get_item", 1, True)]

    def test_rows_are_the_collection_then_ancestors_nearest_first(self, reader, ddb):
        _chain(ddb, 3)
        path = _read(reader, ddb, "c3")
        assert [r["id"] for r in path.rows] == ["c3", "c2", "c1", "c0"]
        assert [r["parent_id"] for r in path.rows] == ["c2", "c1", "c0", None]

    def test_the_path_is_one_consistent_batch(self, reader, ddb):
        _chain(ddb, 3)
        counting = _CountingResource(ddb)
        _read(reader, counting, "c3")
        assert counting.calls == [("get_item", 1, True), ("batch_get_item", 3, True)]

    def test_rows_have_the_access_module_shape_and_decide(self, reader, ddb):
        _put(ddb, "root", grants={"users": {"u1": {"level": "editor"}}, "teams": {}, "tenant": {}})
        _put(
            ddb,
            "kid",
            parent_id="root",
            path=["root"],
            grants={
                "users": {},
                "teams": {"team-a": {"level": "viewer", "expiresAt": "2099-01-01T00:00:00Z"}},
                "tenant": {},
            },
        )
        path = _read(reader, ddb, "kid")
        caller = {
            "user_id": "u1",
            "tenant_id": TENANT,
            "is_tenant_admin": False,
            "team_roles": {"team-a": "member"},
        }
        decision = access.effective_access(caller, path.rows, AT)
        assert decision.level == access.Level.EDITOR
        assert decision.source_id == "root"
        assert path.rows[0]["grants"]["teams"] == {
            "team-a": {"level": "viewer", "expiresAt": "2099-01-01T00:00:00Z"}
        }

    def test_a_blocked_row_reads_as_blocked_and_the_caller_is_not_found(self, reader, ddb):
        """A move that would pass the safety depth leaves the row on its old path, flagged."""
        _put(ddb, "root")
        _put(ddb, "kid", parent_id="root", path=["root"], pathRewriteBlocked=True)
        _put(ddb, "grandkid", parent_id="kid", path=["root", "kid"])
        caller = {"user_id": "owner-1", "tenant_id": TENANT, "is_tenant_admin": False}
        admin = {**caller, "user_id": "admin", "is_tenant_admin": True}
        for collection, level in (("kid", access.Level.NONE), ("grandkid", access.Level.NONE)):
            path = _read(reader, ddb, collection)
            assert any(row["path_rewrite_blocked"] for row in path.rows)
            assert access.effective_access(caller, path.rows, AT).level == level
            assert access.effective_access(admin, path.rows, AT).level == access.Level.ADMIN
        clear = _read(reader, ddb, "root")
        assert not any(row["path_rewrite_blocked"] for row in clear.rows)
        assert access.effective_access(caller, clear.rows, AT).level == access.Level.OWNER

    def test_a_later_event_without_the_flag_clears_it(self, reader, ddb):
        _put(ddb, "root")
        _put(ddb, "kid", parent_id="root", path=["root"], pathRewriteBlocked=True)
        _put(ddb, "kid", parent_id="root", path=["root"], version=2)
        assert _read(reader, ddb, "kid").rows[0]["path_rewrite_blocked"] is False

    def test_the_owner_decides(self, reader, ddb):
        _put(ddb, "root", owner={"kind": "team", "id": "team-a"})
        path = _read(reader, ddb, "root")
        caller = {
            "user_id": "u9",
            "tenant_id": TENANT,
            "is_tenant_admin": False,
            "team_roles": {"team-a": "member"},
        }
        assert access.effective_level(caller, path.rows, AT) == access.Level.EDITOR

    def test_a_tenant_grant_is_flattened_for_the_access_module(self, reader, ddb):
        _put(
            ddb,
            "root",
            grants={"users": {}, "teams": {}, "tenant": {TENANT: {"level": "viewer"}}},
        )
        path = _read(reader, ddb, "root")
        assert path.rows[0]["grants"]["tenant"] == {"level": "viewer"}
        caller = {"user_id": "u9", "tenant_id": TENANT, "is_tenant_admin": False, "team_roles": {}}
        assert (
            access.effective_level(caller, path.rows, AT, tenant_wide_allowed=True)
            == access.Level.VIEWER
        )
        assert access.effective_level(caller, path.rows, AT) == access.Level.NONE

    def test_a_tenant_grant_for_another_tenant_key_is_ignored(self, reader, ddb):
        _put(
            ddb,
            "root",
            grants={"users": {}, "teams": {}, "tenant": {"someone-else": {"level": "viewer"}}},
        )
        assert _read(reader, ddb, "root").rows[0]["grants"]["tenant"] == {}


class TestMissingRows:
    def test_no_row_is_not_found(self, reader, ddb):
        assert _read(reader, ddb, "nope") is None

    def test_a_missing_ancestor_is_not_found(self, reader, ddb):
        _put(ddb, "kid", parent_id="root", path=["root"])
        assert _read(reader, ddb, "kid") is None

    def test_a_gap_in_the_middle_of_the_path_is_not_found(self, reader, ddb):
        _chain(ddb, 3)
        ddb.Table(TABLE).delete_item(Key={"PK": f"RESOURCE#{TENANT}#Collection#c1", "SK": "ROW"})
        assert _read(reader, ddb, "c3") is None

    def test_a_tombstone_is_a_row_that_decides_not_found(self, reader, ddb):
        _put(ddb, "gone", status="purged")
        path = _read(reader, ddb, "gone")
        caller = {"user_id": "owner-1", "tenant_id": TENANT, "is_tenant_admin": True}
        assert path is not None
        assert access.effective_level(caller, path.rows, AT) == access.Level.NONE

    def test_a_deleted_ancestor_hides_the_collection(self, reader, ddb):
        _put(ddb, "root", status="deleted")
        _put(ddb, "kid", parent_id="root", path=["root"])
        path = _read(reader, ddb, "kid")
        caller = {"user_id": "owner-1", "tenant_id": TENANT, "is_tenant_admin": False}
        assert [r["status"] for r in path.rows] == ["active", "deleted"]
        decision = access.effective_access(caller, path.rows, AT)
        # The owner of ``kid`` may delete it, so only the owner sees it, to recover it.
        assert decision.deleted is True and decision.can_delete is True
        stranger = {"user_id": "u9", "tenant_id": TENANT, "is_tenant_admin": False}
        assert access.effective_level(stranger, path.rows, AT) == access.Level.NONE

    def test_there_is_no_read_of_any_other_table(self, reader, ddb):
        """A miss is a miss: the reader only ever touches the table it was given."""

        class Strict:
            def __init__(self, inner):
                self.inner = inner

            def Table(self, name):  # noqa: N802
                assert name == TABLE
                return self.inner.Table(name)

            def batch_get_item(self, **kwargs):
                assert set(kwargs["RequestItems"]) == {TABLE}
                return self.inner.batch_get_item(**kwargs)

        _put(ddb, "kid", parent_id="root", path=["root"])
        assert _read(reader, Strict(ddb), "kid") is None


class TestTenantIsolation:
    def test_the_key_names_the_callers_tenant(self, reader, ddb):
        _put(ddb, "root")
        assert _read(reader, ddb, "root", tenant="tenant-2") is None

    def test_a_row_of_another_tenant_under_the_key_is_refused(self, reader, ddb):
        ddb.Table(TABLE).put_item(
            Item={
                "PK": "RESOURCE#tenant-2#Collection#x",
                "SK": "ROW",
                "tenant_id": "tenant-1",
                "resource_id": "x",
                "version": 1,
                "path_version": 0,
                "status": "active",
                "path": [],
                "inherit": True,
                "grants": {},
            }
        )
        with pytest.raises(reader.ProjectionUnavailable):
            _read(reader, ddb, "x", tenant="tenant-2")

    @pytest.mark.parametrize("bad", ["", "a#b"])
    def test_an_id_that_could_alias_a_key_is_not_found(self, reader, ddb, bad):
        assert _read(reader, ddb, bad) is None
        assert _read(reader, ddb, "x", tenant=bad) is None


class TestPathLength:
    def test_a_hundred_ancestors_are_one_batch(self, reader, ddb):
        _chain(ddb, 100)
        counting = _CountingResource(ddb)
        path = _read(reader, counting, "c100")
        assert len(path.rows) == 101
        batches = [call for call in counting.calls if call[0] == "batch_get_item"]
        assert batches == [("batch_get_item", 100, True)]

    def test_a_hundred_and_one_ancestors_are_two_batches(self, reader, ddb):
        _chain(ddb, 101)
        counting = _CountingResource(ddb)
        path = _read(reader, counting, "c101")
        assert len(path.rows) == 102
        sizes = [call[1] for call in counting.calls if call[0] == "batch_get_item"]
        assert sizes == [100, 1]
        # Still ordered nearest first across the chunk boundary.
        assert [r["id"] for r in path.rows][:3] == ["c101", "c100", "c99"]
        assert path.rows[-1]["id"] == "c0"


class TestUnprocessedKeys:
    class _Throttled:
        """Returns the first ``rounds`` batches with every key unprocessed."""

        def __init__(self, inner, rounds):
            self.inner, self.rounds, self.sent = inner, rounds, 0

        def Table(self, name):  # noqa: N802
            return self.inner.Table(name)

        def batch_get_item(self, **kwargs):
            self.sent += 1
            if self.sent <= self.rounds:
                return {"Responses": {}, "UnprocessedKeys": kwargs["RequestItems"]}
            return self.inner.batch_get_item(**kwargs)

    def test_unprocessed_keys_are_retried(self, reader, ddb):
        _chain(ddb, 2)
        waits: list[float] = []
        throttled = self._Throttled(ddb, rounds=2)
        path = _read(reader, throttled, "c2", sleep=waits.append)
        assert [r["id"] for r in path.rows] == ["c2", "c1", "c0"]
        assert throttled.sent == 3 and len(waits) == 2

    def test_keys_that_stay_unprocessed_fail_closed(self, reader, ddb):
        _chain(ddb, 2)
        throttled = self._Throttled(ddb, rounds=99)
        with pytest.raises(reader.ProjectionUnavailable):
            _read(reader, throttled, "c2", sleep=lambda _s: None)
        assert throttled.sent == reader.MAX_UNPROCESSED_ROUNDS + 1


class TestFailures:
    def test_a_storage_error_is_unavailable(self, reader):
        class Failing:
            def Table(self, _name):  # noqa: N802
                class _T:
                    def get_item(self, **_):
                        raise ClientError(
                            {"Error": {"Code": "ProvisionedThroughputExceededException"}},
                            "GetItem",
                        )

                return _T()

        with pytest.raises(reader.ProjectionUnavailable):
            _read(reader, Failing(), "x")

    def test_a_timeout_style_error_is_unavailable(self, reader):
        class Slow:
            def Table(self, _name):  # noqa: N802
                class _T:
                    def get_item(self, **_):
                        raise TimeoutError("read timed out")

                return _T()

        with pytest.raises(reader.ProjectionUnavailable):
            _read(reader, Slow(), "x")

    def test_a_cyclic_path_is_unavailable(self, reader, ddb):
        _put(ddb, "a", parent_id="b", path=["b", "a"])
        with pytest.raises(reader.ProjectionUnavailable):
            _read(reader, ddb, "a")

    def test_a_repeated_ancestor_is_unavailable(self, reader, ddb):
        _put(ddb, "a", parent_id="b", path=["b", "b"])
        with pytest.raises(reader.ProjectionUnavailable):
            _read(reader, ddb, "a")


class TestFingerprint:
    def test_it_is_stable_and_sixteen_hex_characters(self, reader, ddb):
        _chain(ddb, 2)
        first = _read(reader, ddb, "c2").fingerprint
        assert first == _read(reader, ddb, "c2").fingerprint
        assert len(first) == 16 and int(first, 16) >= 0

    def test_a_new_version_of_the_collection_changes_it(self, reader, ddb):
        _chain(ddb, 1)
        before = _read(reader, ddb, "c1").fingerprint
        _put(ddb, "c1", version=2, parent_id="c0", path=["c0"])
        assert _read(reader, ddb, "c1").fingerprint != before

    def test_a_new_version_of_an_ancestor_changes_it(self, reader, ddb):
        _chain(ddb, 2)
        before = _read(reader, ddb, "c2").fingerprint
        _put(
            ddb,
            "c0",
            version=2,
            grants={"users": {"u1": {"level": "viewer"}}, "teams": {}, "tenant": {}},
        )
        assert _read(reader, ddb, "c2").fingerprint != before

    def test_a_path_rewrite_changes_it(self, reader, ddb):
        _chain(ddb, 1)
        before = _read(reader, ddb, "c1").fingerprint
        _put(ddb, "c1", pathVersion=1, parent_id="c0", path=["c0"])
        assert _read(reader, ddb, "c1").fingerprint != before

    def test_it_covers_the_row_and_each_ancestor(self, reader, ddb):
        _chain(ddb, 2)
        path = _read(reader, ddb, "c2")
        assert path.versions == (("c2", 1, 0), ("c1", 1, 0), ("c0", 1, 0))


class TestStalePathWindow:
    """A move bumps the moved row at once; its descendants keep the old path until rewritten.

    The old ancestors decide in that window: a reader of the old parent keeps access, and the
    new parent grants nothing yet.
    """

    @staticmethod
    def _moved(ddb):
        viewer = {"users": {"old-reader": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        new_reader = {"users": {"new-reader": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        _put(ddb, "old", grants=viewer)
        _put(ddb, "dest", grants=new_reader)
        # "moved" now sits under "dest" (version 2, path version 1).
        _put(ddb, "moved", version=2, pathVersion=1, parent_id="dest", path=["dest"])
        # "kid" is below it and still holds the path from before the move.
        _put(ddb, "kid", parent_id="moved", path=["old", "moved"])

    @staticmethod
    def _level(path, user):
        caller = {"user_id": user, "tenant_id": TENANT, "is_tenant_admin": False, "team_roles": {}}
        return access.effective_access(caller, path.rows, AT).level

    def test_the_old_ancestors_decide_until_the_rewrite(self, reader, ddb):
        self._moved(ddb)
        path = _read(reader, ddb, "kid")
        assert [r["id"] for r in path.rows] == ["kid", "moved", "old"]
        assert self._level(path, "old-reader") == access.Level.VIEWER

    def test_the_new_parent_grants_nothing_before_the_rewrite(self, reader, ddb):
        self._moved(ddb)
        assert self._level(_read(reader, ddb, "kid"), "new-reader") == access.Level.NONE

    def test_after_the_rewrite_the_new_parent_decides(self, reader, ddb):
        self._moved(ddb)
        _put(ddb, "kid", version=2, pathVersion=1, parent_id="moved", path=["dest", "moved"])
        path = _read(reader, ddb, "kid")
        assert self._level(path, "new-reader") == access.Level.VIEWER
        assert self._level(path, "old-reader") == access.Level.NONE

    def test_a_row_whose_path_does_not_end_at_its_parent_is_not_found(self, reader, ddb):
        self._moved(ddb)
        _put(ddb, "odd", parent_id="dest", path=["old", "moved"])
        assert self._level(_read(reader, ddb, "odd"), "old-reader") == access.Level.NONE


COLLECTIONS = "test-collections"


@pytest.fixture
def both(ddb):
    """The projection table (``ddb`` fixture) plus a Collections table of the stored layout."""
    ddb.create_table(
        TableName=COLLECTIONS,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    return ddb


def _core(collection_id: str, **overrides: Any) -> dict:
    """A Collections core row, as ``CollectionRepository`` stores it (``model_dump(json)``)."""
    item = {
        "PK": f"TENANT#{TENANT}#COLLECTION#{collection_id}",
        "SK": "META#CORE",
        "tenant_id": TENANT,
        "collection_id": collection_id,
        "name": "New",
        "owner": {"kind": "user", "id": "owner-1"},
        "parent_id": None,
        "path": [],
        "path_version": 0,
        "inherit": True,
        "status": "active",
        "grants": {"users": {}, "teams": {}, "tenant": {}},
        "version": 1,
    }
    item.update(overrides)
    return item


def _put_core(both, collection_id: str, **overrides: Any) -> None:
    both.Table(COLLECTIONS).put_item(Item=_core(collection_id, **overrides))


def _fallback(reader, resource, collection_id: str, tenant: str = TENANT):
    return reader.read_collection_path(
        resource, TABLE, tenant, collection_id, collections_table=COLLECTIONS
    )


def _level(path, user: str, **caller: Any) -> int:
    who = {"user_id": user, "tenant_id": TENANT, "is_tenant_admin": False, "team_roles": {}}
    who.update(caller)
    return access.effective_access(who, path.rows, AT).level


class TestCollectionsFallback:
    def test_a_row_in_the_projection_never_reads_the_collections_table(self, reader, both):
        _put(both, "root")

        class Strict:
            def Table(self, name):  # noqa: N802
                assert name == TABLE
                return both.Table(name)

        path = _fallback(reader, Strict(), "root")
        assert path is not None and path.from_fallback is False

    def test_a_miss_reads_the_collections_row_and_the_owner_decides(self, reader, both):
        _put_core(both, "new")
        path = _fallback(reader, both, "new")
        assert path.from_fallback is True
        assert [r["id"] for r in path.rows] == ["new"]
        assert _level(path, "owner-1") == access.Level.OWNER
        assert _level(path, "stranger") == access.Level.NONE

    def test_the_row_has_the_same_shape_as_a_projected_row(self, reader, both):
        grants = {
            "users": {
                "u1": {
                    "grantee_kind": "user",
                    "grantee_id": "u1",
                    "level": "editor",
                    "granted_by": "owner-1",
                    "granted_at": "2026-12-10T10:00:00Z",
                    "expires_at": "2099-01-01T00:00:00Z",
                }
            },
            "teams": {"team-a": {"level": "viewer"}},
            "tenant": {TENANT: {"level": "viewer"}},
        }
        _put_core(both, "new", grants=grants, inherit=False, version=3)
        _put(
            both,
            "new",
            version=3,
            inherit=False,
            grants={
                "users": {"u1": {"level": "editor", "expiresAt": "2099-01-01T00:00:00Z"}},
                "teams": {"team-a": {"level": "viewer"}},
                "tenant": {TENANT: {"level": "viewer"}},
            },
        )
        projected = _read(reader, both, "new")
        both.Table(TABLE).delete_item(Key={"PK": f"RESOURCE#{TENANT}#Collection#new", "SK": "ROW"})
        fallback = _fallback(reader, both, "new")
        assert fallback.rows == projected.rows
        assert fallback.versions == projected.versions
        assert fallback.fingerprint == projected.fingerprint

    def test_it_is_one_consistent_get_item_on_the_collections_table(self, reader, both):
        _put_core(both, "new")
        calls: list[tuple[str, bool]] = []

        class Counting:
            def Table(self, name):  # noqa: N802
                table = both.Table(name)

                class _T:
                    def get_item(self, **kwargs):
                        calls.append((name, kwargs.get("ConsistentRead") is True))
                        return table.get_item(**kwargs)

                return _T()

            def batch_get_item(self, **kwargs):
                raise AssertionError("a root collection has no ancestors to batch")

        assert _fallback(reader, Counting(), "new") is not None
        assert calls == [(TABLE, True), (TABLE, True), (COLLECTIONS, True)]

    def test_inherited_access_comes_from_the_parents_projection_rows(self, reader, both):
        _put(
            both,
            "parent",
            grants={"users": {"reader": {"level": "viewer"}}, "teams": {}, "tenant": {}},
        )
        _put_core(both, "new", parent_id="parent", path=["parent"], version=1)
        path = _fallback(reader, both, "new")
        assert [r["id"] for r in path.rows] == ["new", "parent"]
        assert _level(path, "reader") == access.Level.VIEWER
        assert _level(path, "owner-1") == access.Level.OWNER

    def test_inherit_off_hides_the_parents_grants(self, reader, both):
        _put(
            both,
            "parent",
            grants={"users": {"reader": {"level": "viewer"}}, "teams": {}, "tenant": {}},
        )
        _put_core(both, "new", parent_id="parent", path=["parent"], inherit=False)
        assert _level(_fallback(reader, both, "new"), "reader") == access.Level.NONE

    def test_a_missing_ancestor_is_not_found(self, reader, both):
        _put_core(both, "new", parent_id="parent", path=["parent"])
        assert _fallback(reader, both, "new") is None

    def test_missing_in_both_tables_is_not_found(self, reader, both):
        assert _fallback(reader, both, "nope") is None

    def test_a_deleted_collection_is_not_found(self, reader, both):
        _put_core(both, "gone", status="deleted")
        assert _fallback(reader, both, "gone") is None

    def test_an_erased_tenant_gets_no_fallback(self, reader, both):
        _put_core(both, "new")
        both.Table(TABLE).put_item(Item={"PK": f"TENANT_ERASED#{TENANT}", "SK": "MARKER"})

        class NoCollections:
            def Table(self, name):  # noqa: N802
                assert name == TABLE, "an erased tenant must not read the Collections table"
                return both.Table(name)

        assert _fallback(reader, NoCollections(), "new") is None

    def test_another_tenants_marker_does_not_matter(self, reader, both):
        _put_core(both, "new")
        both.Table(TABLE).put_item(Item={"PK": "TENANT_ERASED#tenant-2", "SK": "MARKER"})
        assert _fallback(reader, both, "new") is not None

    def test_another_tenants_row_is_never_read(self, reader, both):
        _put_core(both, "new")
        assert _fallback(reader, both, "new", tenant="tenant-2") is None

    def test_a_row_that_does_not_match_its_key_is_unavailable(self, reader, both):
        _put_core(both, "new", tenant_id="tenant-2")
        with pytest.raises(reader.ProjectionUnavailable):
            _fallback(reader, both, "new")

    def test_a_storage_error_on_the_collections_table_is_unavailable(self, reader, both):
        class Broken:
            def Table(self, name):  # noqa: N802
                if name == COLLECTIONS:
                    raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetItem")
                return both.Table(name)

        _put_core(both, "new")
        with pytest.raises(reader.ProjectionUnavailable):
            _fallback(reader, Broken(), "new")

    def test_without_a_collections_table_a_miss_is_a_miss(self, reader, both):
        _put_core(both, "new")
        assert _read(reader, both, "new") is None


def _put_core_chain(both, depth: int) -> list[str]:
    """``depth`` Collections rows, none projected: ``c0`` is the root, the last is the leaf."""
    ids = [f"c{i}" for i in range(depth)]
    for index, cid in enumerate(ids):
        _put_core(
            both,
            cid,
            parent_id=ids[index - 1] if index else None,
            path=ids[:index],
            grants={
                "users": {"reader": {"level": "viewer"}} if index == 0 else {},
                "teams": {},
                "tenant": {},
            },
        )
    return ids


class TestAncestorFallback:
    """A parent created a moment ago has no projection row either."""

    def test_parent_and_child_both_missing_the_owner_is_allowed(self, reader, both):
        _put_core(both, "parent", owner={"kind": "user", "id": "owner-1"})
        _put_core(both, "child", parent_id="parent", path=["parent"])
        path = _fallback(reader, both, "child")
        assert path.from_fallback is True
        assert [r["id"] for r in path.rows] == ["child", "parent"]
        assert _level(path, "owner-1") == access.Level.OWNER
        assert _level(path, "stranger") == access.Level.NONE

    def test_a_projected_child_with_a_missing_parent_is_a_fallback_too(self, reader, both):
        _put_core(
            both, "parent", grants={"users": {"r": {"level": "viewer"}}, "teams": {}, "tenant": {}}
        )
        _put(both, "child", parent_id="parent", path=["parent"])
        path = _fallback(reader, both, "child")
        assert path.from_fallback is True
        assert _level(path, "r") == access.Level.VIEWER

    def test_inherited_access_comes_from_the_ancestor_rows_of_the_collections_table(
        self, reader, both
    ):
        ids = _put_core_chain(both, 3)
        assert _level(_fallback(reader, both, ids[-1]), "reader") == access.Level.VIEWER

    def test_five_missing_rows_are_allowed_and_six_are_denied(self, reader, both):
        ids = _put_core_chain(both, 5)
        assert _fallback(reader, both, ids[-1]) is not None
        six = _put_core_chain(both, 6)
        assert _fallback(reader, both, six[-1]) is None

    def test_six_missing_rows_read_no_more_than_the_bound_allows(self, reader, both):
        ids = _put_core_chain(both, 6)
        reads: list[str] = []

        class Counting:
            def Table(self, name):  # noqa: N802
                table = both.Table(name)

                class _T:
                    def get_item(self, **kwargs):
                        if name == COLLECTIONS:
                            reads.append(kwargs["Key"]["PK"])
                        return table.get_item(**kwargs)

                return _T()

            def batch_get_item(self, **kwargs):
                return both.batch_get_item(**kwargs)

        assert _fallback(reader, Counting(), ids[-1]) is None
        assert len(reads) == 1  # the collection itself; its five ancestors are over the bound

    def test_each_missing_row_is_one_consistent_get_item_and_nothing_else(self, reader, both):
        ids = _put_core_chain(both, 3)
        calls: list[tuple[str, str, bool]] = []

        class Counting:
            def Table(self, name):  # noqa: N802
                table = both.Table(name)

                class _T:
                    def get_item(self, **kwargs):
                        calls.append(
                            (name, kwargs["Key"]["PK"], kwargs.get("ConsistentRead") is True)
                        )
                        return table.get_item(**kwargs)

                    def __getattr__(self, attr):
                        raise AssertionError(f"{attr} is not granted")

                return _T()

            def batch_get_item(self, **kwargs):
                return both.batch_get_item(**kwargs)

        assert _fallback(reader, Counting(), ids[-1]) is not None
        collections_reads = [c for c in calls if c[0] == COLLECTIONS]
        assert sorted(pk for _n, pk, _c in collections_reads) == sorted(
            f"TENANT#{TENANT}#COLLECTION#{i}" for i in ids
        )
        assert all(consistent for _n, _pk, consistent in collections_reads)

    def test_an_ancestor_missing_in_both_tables_is_not_found(self, reader, both):
        _put_core(both, "child", parent_id="parent", path=["parent"])
        assert _fallback(reader, both, "child") is None

    def test_a_deleted_ancestor_is_not_found(self, reader, both):
        _put_core(both, "parent", status="deleted")
        _put_core(both, "child", parent_id="parent", path=["parent"])
        assert _fallback(reader, both, "child") is None

    def test_an_erased_tenant_gets_no_ancestor_fallback(self, reader, both):
        _put(both, "child", parent_id="parent", path=["parent"])
        _put_core(both, "parent")
        both.Table(TABLE).put_item(Item={"PK": f"TENANT_ERASED#{TENANT}", "SK": "MARKER"})

        class NoCollections:
            def Table(self, name):  # noqa: N802
                assert name == TABLE, "an erased tenant must not read the Collections table"
                return both.Table(name)

            def batch_get_item(self, **kwargs):
                return both.batch_get_item(**kwargs)

        assert _fallback(reader, NoCollections(), "child") is None

    def test_without_a_collections_table_a_missing_ancestor_is_not_found(self, reader, both):
        _put(both, "child", parent_id="parent", path=["parent"])
        _put_core(both, "parent")
        assert _read(reader, both, "child") is None

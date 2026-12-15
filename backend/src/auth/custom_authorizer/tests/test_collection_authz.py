"""A collection's access level is computed from Auth's projection, and from the Collections
table only for a collection whose projection row has not arrived yet.

Covers ``collection_authz.resolve_collection_access`` (fail-closed outcomes, the level over
projection rows, maps and not lists), the attribute Cedar receives, the decision-cache key
(a revoke changes it) and the handler wiring. Rows are written the way the projection
consumer stores them, into moto's DynamoDB.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError
from moto import mock_aws

import collection_authz as ca
from cache.memory_cache import build_cache_key
from models import AuthStrategy, Principal, PrincipalType
from resilience import CircuitBreakerOpenError
from resource_attributes import FetchStatus

TABLE = "test-authz-projection"
CONFIG_TABLE = "test-config"
TENANT = "tenant-1"
NOW = datetime(2026, 12, 8, 10, 0, 5, tzinfo=UTC)


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AUTHZ_PROJECTION_TABLE_NAME", TABLE)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setattr(ca, "_dynamodb", None)
        monkeypatch.setattr(ca, "_settings", None)
        monkeypatch.setenv("TENANTS_TABLE_NAME", CONFIG_TABLE)
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=CONFIG_TABLE,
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
        yield resource.Table(TABLE)


def _put(table, cid: str, **overrides: Any) -> None:
    item = {
        "PK": f"RESOURCE#{TENANT}#Collection#{cid}",
        "SK": "ROW",
        "entity_type": "Collection",
        "tenant_id": TENANT,
        "resource_id": cid,
        "version": 1,
        "path_version": 0,
        "status": "active",
        "owner_kind": "user",
        "owner_id": "owner-1",
        "parent_id": None,
        "path": [],
        "inherit": True,
        "grants": {"users": {}, "teams": {}, "tenant": {}},
    }
    item.update(overrides)
    table.put_item(Item=item)


def _set_tenant_wide(flag: bool | None) -> None:
    """Store ``collections.tenant_wide_grants_enabled`` (``None``: nothing stored)."""
    item = {"PK": f"TENANT#{TENANT}", "SK": "CONFIG", "status": "active"}
    if flag is not None:
        item["feature_flags"] = {"collections_tenant_wide_grants_enabled": flag}
    boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE).put_item(Item=item)


def _principal(user: str = "user-1", teams: list[str] | None = None, perms=None) -> Principal:
    return Principal(
        principal_type=PrincipalType.USER,
        principal_id=user,
        tenant_id=TENANT,
        teams=teams or [],
        permissions=perms or ["collections:read"],
        auth_strategy=AuthStrategy.JWT,
    )


def _service(on_behalf_of: str | None, teams: list[str] | None = None) -> Principal:
    """``search-service`` calling on behalf of a user (``None``: as itself)."""
    return Principal(
        principal_type=PrincipalType.SERVICE,
        principal_id="search-service",
        tenant_id=TENANT,
        teams=teams or [],
        permissions=["collections:read"],
        auth_strategy=AuthStrategy.IAM,
        metadata={"on_behalf_of": {"user_id": on_behalf_of}} if on_behalf_of else {},
    )


def _resolve(cid: str, principal: Principal | None = None):
    return ca.resolve_collection_access(principal or _principal(), cid, now=NOW)


class TestLevel:
    def test_the_owner_is_owner(self, table):
        _put(table, "c1")
        outcome = _resolve("c1", _principal("owner-1"))
        assert outcome.status == FetchStatus.RESOLVED
        assert outcome.access_level == "owner"
        assert outcome.tenant_id == TENANT

    def test_a_stranger_has_none_but_is_resolved(self, table):
        _put(table, "c1")
        outcome = _resolve("c1")
        assert outcome.is_resolved and outcome.access_level == "none"

    def test_a_user_share_map_gives_its_level(self, table):
        """Defect A: shares are maps. The old list-only reader turned them into ``[]``."""
        _put(
            table,
            "c1",
            grants={"users": {"user-1": {"level": "contributor"}}, "teams": {}, "tenant": {}},
        )
        assert _resolve("c1").access_level == "contributor"

    def test_a_team_share_map_gives_its_level(self, table):
        _put(
            table,
            "c1",
            grants={"users": {}, "teams": {"team-a": {"level": "editor"}}, "tenant": {}},
        )
        assert _resolve("c1", _principal(teams=["team-a"])).access_level == "editor"
        assert _resolve("c1", _principal(teams=["team-b"])).access_level == "none"

    def test_a_team_owned_collection_gives_a_member_editor(self, table):
        _put(table, "c1", owner_kind="team", owner_id="team-a")
        assert _resolve("c1", _principal(teams=["team-a"])).access_level == "editor"

    def test_an_expired_grant_gives_nothing(self, table):
        _put(
            table,
            "c1",
            grants={
                "users": {"user-1": {"level": "admin", "expires_at": "2020-01-01T00:00:00Z"}},
                "teams": {},
                "tenant": {},
            },
        )
        assert _resolve("c1").access_level == "none"

    def test_an_unparseable_expiry_is_expired(self, table):
        _put(
            table,
            "c1",
            grants={
                "users": {"user-1": {"level": "admin", "expires_at": "not-a-date"}},
                "teams": {},
                "tenant": {},
            },
        )
        assert _resolve("c1").access_level == "none"

    def test_a_grant_on_an_ancestor_is_inherited(self, table):
        _put(
            table,
            "root",
            grants={"users": {"user-1": {"level": "editor"}}, "teams": {}, "tenant": {}},
        )
        _put(table, "kid", parent_id="root", path=["root"])
        assert _resolve("kid").access_level == "editor"

    def test_inheritance_stops_at_a_collection_that_does_not_inherit(self, table):
        _put(
            table,
            "root",
            grants={"users": {"user-1": {"level": "editor"}}, "teams": {}, "tenant": {}},
        )
        _put(table, "kid", parent_id="root", path=["root"], inherit=False)
        assert _resolve("kid").access_level == "none"

    def test_a_tenant_admin_is_admin(self, table):
        _put(table, "c1")
        assert _resolve("c1", _principal(perms=["*:*"])).access_level == "admin"

    def _tenant_wide_collection(self, table) -> None:
        _put(
            table,
            "c1",
            grants={"users": {}, "teams": {}, "tenant": {TENANT: {"level": "viewer"}}},
        )

    def test_a_tenant_wide_grant_counts_when_the_tenant_has_no_stored_setting(self, table):
        """The setting defaults to on."""
        self._tenant_wide_collection(table)
        _set_tenant_wide(None)
        assert _resolve("c1").access_level == "viewer"

    def test_a_tenant_wide_grant_counts_when_the_setting_is_on(self, table):
        self._tenant_wide_collection(table)
        _set_tenant_wide(True)
        assert _resolve("c1").access_level == "viewer"

    def test_a_tenant_wide_grant_does_not_count_when_the_setting_is_off(self, table):
        self._tenant_wide_collection(table)
        _set_tenant_wide(False)
        assert _resolve("c1").access_level == "none"

    def test_a_tenant_wide_grant_does_not_count_when_the_setting_cannot_be_read(
        self, table, monkeypatch
    ):
        self._tenant_wide_collection(table)
        _set_tenant_wide(True)
        monkeypatch.setenv("TENANTS_TABLE_NAME", "")
        monkeypatch.setattr(ca, "_settings", None)
        outcome = _resolve("c1")
        assert outcome.is_resolved and outcome.access_level == "none"

    def test_a_failed_setting_read_does_not_hide_the_other_grants(self, table, monkeypatch):
        """Only the tenant-wide part falls back; the caller's own grant still counts."""
        _put(
            table,
            "c1",
            grants={
                "users": {"user-1": {"level": "contributor"}},
                "teams": {},
                "tenant": {TENANT: {"level": "viewer"}},
            },
        )
        monkeypatch.setenv("TENANTS_TABLE_NAME", "")
        monkeypatch.setattr(ca, "_settings", None)
        assert _resolve("c1").access_level == "contributor"

    def test_the_setting_is_cached_for_a_minute_per_tenant(self, table):
        self._tenant_wide_collection(table)
        _set_tenant_wide(True)
        assert _resolve("c1").access_level == "viewer"
        _set_tenant_wide(False)  # not visible until the cache entry expires
        assert _resolve("c1").access_level == "viewer"
        assert ca._settings is not None
        ca._settings._cache.clear()
        assert _resolve("c1").access_level == "none"

    def test_the_tenant_wide_level_is_capped_at_editor_when_on(self, table):
        _put(
            table,
            "c1",
            grants={"users": {}, "teams": {}, "tenant": {TENANT: {"level": "admin"}}},
        )
        _set_tenant_wide(True)
        assert _resolve("c1").access_level == "editor"

    def test_a_deleted_collection_is_not_found_for_a_non_owner(self, table):
        _put(
            table,
            "c1",
            status="deleted",
            grants={"users": {"user-1": {"level": "editor"}}, "teams": {}, "tenant": {}},
        )
        assert _resolve("c1").access_level == "none"

    def test_a_revoke_is_visible_on_the_next_read_and_changes_the_fingerprint(self, table):
        _put(
            table,
            "c1",
            version=1,
            grants={"users": {"user-1": {"level": "editor"}}, "teams": {}, "tenant": {}},
        )
        before = _resolve("c1")
        assert before.access_level == "editor"
        _put(table, "c1", version=2)  # the grant is gone
        after = _resolve("c1")
        assert after.access_level == "none"
        assert after.access_fingerprint != before.access_fingerprint

    def test_the_caller_in_the_access_module_shape(self):
        caller = ca.caller_for(_principal("u", teams=["a", "b"], perms=["*:*"]))
        assert caller == {
            "user_id": "u",
            "tenant_id": TENANT,
            "is_tenant_admin": True,
            "team_roles": {"a": "member", "b": "member"},
        }

    def test_a_relayed_tenant_admin_carries_collections_admin(self):
        caller = ca.caller_for(_principal("u", perms=["collections:read", "collections:admin"]))
        assert caller["is_tenant_admin"] is True

    def test_collections_read_alone_is_not_admin(self):
        assert ca.caller_for(_principal("u"))["is_tenant_admin"] is False

    def test_an_on_behalf_of_call_is_decided_for_the_user_it_names(self):
        # Search asks ``GET /collections/{id}`` signed as ``search-service`` on behalf of the
        # searching user; the level must be that user's, not the service's (found in the
        # deploy validation: every non-admin's collectionId filter matched nothing).
        caller = ca.caller_for(_service("owner-1", teams=["t1"]))
        assert caller["user_id"] == "owner-1"
        assert caller["team_roles"] == {"t1": "member"}

    def test_a_service_acting_as_itself_has_no_user(self):
        assert ca.caller_for(_service(None))["user_id"] == ""


class TestFailClosed:
    def test_a_missing_row_is_not_found(self, table):
        outcome = _resolve("nope")
        assert outcome.is_deny and outcome.status == FetchStatus.DENY_NOT_FOUND
        assert outcome.tenant_id is None and outcome.access_level is None

    def test_a_missing_ancestor_is_not_found(self, table):
        _put(table, "kid", parent_id="root", path=["root"])
        assert _resolve("kid").status == FetchStatus.DENY_NOT_FOUND

    def test_an_unconfigured_table_is_a_deny(self, monkeypatch):
        monkeypatch.delenv("AUTHZ_PROJECTION_TABLE_NAME", raising=False)
        outcome = _resolve("c1")
        assert outcome.status == FetchStatus.DENY_FETCH_ERROR
        assert "unconfigured" in (outcome.reason or "")

    @pytest.mark.parametrize(
        ("error", "status"),
        [
            (ReadTimeoutError(endpoint_url="x"), FetchStatus.DENY_TIMEOUT),
            (ConnectTimeoutError(endpoint_url="x"), FetchStatus.DENY_TIMEOUT),
            (CircuitBreakerOpenError("open"), FetchStatus.DENY_BREAKER_OPEN),
            (
                ClientError({"Error": {"Code": "InternalServerError"}}, "GetItem"),
                FetchStatus.DENY_FETCH_ERROR,
            ),
            (RuntimeError("boom"), FetchStatus.DENY_FETCH_ERROR),
        ],
    )
    def test_every_failure_denies(self, table, monkeypatch, error, status):
        def broken(*_a, **_k):
            raise error

        monkeypatch.setattr(ca._BREAKER, "call", broken)
        outcome = _resolve("c1")
        assert outcome.is_deny and outcome.status == status
        assert outcome.access_level is None and outcome.tenant_id is None

    def test_a_storage_error_inside_the_reader_denies(self, table, monkeypatch):
        class Failing:
            def Table(self, _name):  # noqa: N802
                class _T:
                    def get_item(self, **_):
                        raise ClientError({"Error": {"Code": "InternalServerError"}}, "GetItem")

                return _T()

        monkeypatch.setattr(ca, "_dynamodb", Failing())
        assert _resolve("c1").status == FetchStatus.DENY_FETCH_ERROR

    def test_a_row_of_another_tenant_is_never_read(self, table):
        _put(table, "c1")
        other = Principal(
            principal_type=PrincipalType.USER,
            principal_id="owner-1",
            tenant_id="tenant-2",
            auth_strategy=AuthStrategy.JWT,
        )
        assert ca.resolve_collection_access(other, "c1", now=NOW).status == (
            FetchStatus.DENY_NOT_FOUND
        )


COLLECTIONS = "test-collections"


@pytest.fixture
def both(table, monkeypatch):
    """The projection table plus a Collections table the authorizer is told about."""
    monkeypatch.setenv("COLLECTIONS_TABLE_NAME", COLLECTIONS)
    resource = boto3.resource("dynamodb", region_name="us-east-1")
    resource.create_table(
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
    return resource.Table(COLLECTIONS)


def _put_core(both, cid: str, **overrides: Any) -> None:
    item = {
        "PK": f"TENANT#{TENANT}#COLLECTION#{cid}",
        "SK": "META#CORE",
        "tenant_id": TENANT,
        "collection_id": cid,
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
    both.put_item(Item=item)


class TestCollectionsFallback:
    """A collection created a moment ago has no projection row yet."""

    def test_the_owner_is_allowed_at_once(self, table, both):
        _put_core(both, "new")
        outcome = _resolve("new", _principal("owner-1"))
        assert outcome.status == FetchStatus.RESOLVED
        assert outcome.access_level == "owner"
        assert outcome.tenant_id == TENANT

    def test_a_stranger_has_none(self, table, both):
        _put_core(both, "new")
        outcome = _resolve("new", _principal("stranger"))
        assert outcome.is_resolved and outcome.access_level == "none"

    def test_a_grant_on_the_new_row_counts(self, table, both):
        _put_core(
            both,
            "new",
            grants={
                "users": {"user-1": {"level": "editor", "granted_by": "owner-1"}},
                "teams": {},
                "tenant": {},
            },
        )
        assert _resolve("new").access_level == "editor"

    def test_access_inherited_from_the_parents_projection_rows(self, table, both):
        _put(
            table,
            "parent",
            grants={"users": {"user-1": {"level": "viewer"}}, "teams": {}, "tenant": {}},
        )
        _put_core(both, "new", parent_id="parent", path=["parent"])
        outcome = _resolve("new")
        assert outcome.is_resolved and outcome.access_level == "viewer"

    def test_the_outcome_is_uncacheable_and_a_projected_one_is_not(self, table, both):
        _put_core(both, "new")
        _put(table, "old")
        assert _resolve("new", _principal("owner-1")).access_uncacheable is True
        assert _resolve("old", _principal("owner-1")).access_uncacheable is False

    def test_each_use_emits_the_metric_and_a_projected_read_does_not(self, table, both, capsys):
        import json

        _put_core(both, "new")
        _put(table, "old")
        _resolve("old", _principal("owner-1"))
        assert capsys.readouterr().out == ""
        _resolve("new", _principal("owner-1"))
        _resolve("new", _principal("owner-1"))
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
        assert len(lines) == 2
        emf = lines[0]["_aws"]["CloudWatchMetrics"][0]
        assert emf["Namespace"] == "MediaLake/Authorizer"
        assert emf["Metrics"] == [{"Name": "CollectionAccessProjectionFallback", "Unit": "Count"}]
        assert lines[0]["CollectionAccessProjectionFallback"] == 1

    def test_an_erased_tenant_is_denied_without_reading_collections(self, table, both, monkeypatch):
        _put_core(both, "new")
        table.put_item(Item={"PK": f"TENANT_ERASED#{TENANT}", "SK": "MARKER"})
        tables: list[str] = []
        real = boto3.resource("dynamodb", region_name="us-east-1")

        class Spy:
            def Table(self, name):  # noqa: N802
                tables.append(name)
                return real.Table(name)

            def batch_get_item(self, **kwargs):
                return real.batch_get_item(**kwargs)

        monkeypatch.setattr(ca, "_dynamodb", Spy())
        outcome = _resolve("new", _principal("owner-1"))
        assert outcome.status == FetchStatus.DENY_NOT_FOUND
        assert COLLECTIONS not in tables

    def test_missing_in_both_denies_exactly_as_a_missing_projection_row_does(self, table, both):
        plain = _resolve("nope")
        assert plain.status == FetchStatus.DENY_NOT_FOUND
        assert plain.reason == "resource-not-found"
        assert plain.access_level is None and plain.tenant_id is None

    def test_the_denial_is_identical_with_and_without_the_fallback_configured(
        self, table, both, monkeypatch
    ):
        with_fallback = _resolve("nope")
        monkeypatch.delenv("COLLECTIONS_TABLE_NAME")
        without = _resolve("nope")
        assert with_fallback == without

    def test_a_deleted_collection_denies_the_same_way(self, table, both):
        _put_core(both, "gone", status="deleted")
        outcome = _resolve("gone", _principal("owner-1"))
        assert outcome == _resolve("nope")

    def test_a_missing_ancestor_projection_row_denies(self, table, both):
        _put_core(both, "new", parent_id="parent", path=["parent"])
        assert _resolve("new", _principal("owner-1")).status == FetchStatus.DENY_NOT_FOUND

    def test_a_collection_of_another_tenant_is_never_read(self, table, both):
        _put_core(both, "new", tenant_id="tenant-2")
        # The key is built from the caller's tenant, so the row is simply not there.
        both.delete_item(Key={"PK": f"TENANT#{TENANT}#COLLECTION#new", "SK": "META#CORE"})
        assert _resolve("new", _principal("owner-1")).status == FetchStatus.DENY_NOT_FOUND

    def test_a_storage_error_on_the_collections_table_denies(self, table, both, monkeypatch):
        _put_core(both, "new")
        real = boto3.resource("dynamodb", region_name="us-east-1")

        class Broken:
            def Table(self, name):  # noqa: N802
                if name == COLLECTIONS:
                    raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetItem")
                return real.Table(name)

        monkeypatch.setattr(ca, "_dynamodb", Broken())
        assert _resolve("new", _principal("owner-1")).status == FetchStatus.DENY_FETCH_ERROR

    def test_without_the_collections_table_name_a_miss_is_not_found(self, table, both, monkeypatch):
        _put_core(both, "new")
        monkeypatch.delenv("COLLECTIONS_TABLE_NAME")
        assert _resolve("new", _principal("owner-1")).status == FetchStatus.DENY_NOT_FOUND


class TestFallbackIsNeverCached:
    """The decision cache neither answers from nor stores a decision made from the fallback."""

    @staticmethod
    def _client(monkeypatch):
        import avp_client
        from models import AVPDecision, Decision

        monkeypatch.setattr(avp_client.boto3, "client", lambda *a, **k: MagicMock())
        client = avp_client.AVPClient()
        calls: list[int] = []

        async def fake(*args, **kwargs):
            calls.append(1)
            return AVPDecision(decision=Decision.ALLOW, reasons=[], errors=[])

        monkeypatch.setattr(client, "_call_avp", fake)
        return client, calls

    @staticmethod
    def _ask(client, **attrs):
        return asyncio.run(
            client.is_authorized(
                principal=_principal("owner-1"),
                action="collections:read",
                resource_type="collections",
                resource_id="new",
                resource_attributes={
                    "tenant_id": TENANT,
                    "access_level": "owner",
                    "access_fingerprint": "f" * 16,
                    **attrs,
                },
            )
        )

    def test_an_uncacheable_decision_is_asked_again_every_time(self, monkeypatch):
        client, calls = self._client(monkeypatch)
        self._ask(client, access_uncacheable=True)
        self._ask(client, access_uncacheable=True)
        assert len(calls) == 2
        assert len(client.memory_cache._cache) == 0

    def test_a_cacheable_decision_is_still_cached(self, monkeypatch):
        client, calls = self._client(monkeypatch)
        self._ask(client)
        self._ask(client)
        assert len(calls) == 1

    def test_an_earlier_cached_projected_decision_is_not_served_to_a_fallback_one(
        self, monkeypatch
    ):
        client, calls = self._client(monkeypatch)
        self._ask(client)
        self._ask(client, access_uncacheable=True)
        assert len(calls) == 2

    def test_the_handler_passes_the_flag_on(self):
        from pathlib import Path

        import handler

        text = Path(handler.__file__).read_text(encoding="utf-8")
        assert 'resource_attributes["access_uncacheable"] = True' in text


class TestRouting:
    @pytest.mark.parametrize("resource_id", ["*", "", "/x"])
    def test_list_and_create_routes_read_nothing(self, resource_id, monkeypatch):
        monkeypatch.delenv("AUTHZ_PROJECTION_TABLE_NAME", raising=False)
        assert _resolve(resource_id).status == FetchStatus.NO_FETCH

    def test_an_on_behalf_of_owner_reads_their_collection(self, table):
        _put(table, "c1")
        assert _resolve("c1", _service("owner-1")).access_level == "owner"

    def test_an_on_behalf_of_grantee_gets_the_grant(self, table):
        _put(
            table,
            "c1",
            grants={"users": {"user-1": {"level": "viewer"}}, "teams": {}, "tenant": {}},
        )
        assert _resolve("c1", _service("user-1")).access_level == "viewer"

    def test_a_service_acting_as_itself_has_no_level(self, table):
        _put(table, "c1")
        assert _resolve("c1", _service(None)).access_level == "none"

    def test_a_sub_resource_route_reads_the_collection(self, table):
        _put(table, "c1")
        outcome = _resolve("c1/items", _principal("owner-1"))
        assert outcome.access_level == "owner"

    @pytest.mark.parametrize("noun", ["collections", "collection", "Collections"])
    def test_the_collection_nouns(self, noun):
        assert ca.is_collection_noun(noun)

    @pytest.mark.parametrize("noun", ["assets", "pipelines", "collection-types", "", None])
    def test_other_nouns(self, noun):
        assert not ca.is_collection_noun(noun)


class TestOnlyTheReaderReadsTheCollectionsTable:
    def test_only_the_projection_reader_and_collection_authz_name_the_table(self):
        from pathlib import Path

        root = Path(ca.__file__).parent
        offenders = []
        for path in sorted(root.glob("**/*.py")):
            if "tests" in path.parts or ".venv" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if "COLLECTIONS_TABLE_NAME" in text or "TENANT#{tenant_id}#COLLECTION#" in text:
                offenders.append(path.name)
        assert sorted(offenders) == ["collection_authz.py", "projection_reader.py"]

    def test_there_is_no_collection_fetch_spec(self):
        import resource_attributes as ra

        assert "collections" not in ra._FETCH_SPECS and "collection" not in ra._FETCH_SPECS
        assert not hasattr(ra._FetchSpec, "shared_users_attribute")


class TestCedarAttribute:
    def _call(self, attributes: dict | None) -> dict:
        avp = MagicMock()
        avp.is_authorized.return_value = {
            "decision": "ALLOW",
            "determiningPolicies": [],
            "errors": [],
        }
        with (
            patch.dict("os.environ", {"AVP_POLICY_STORE_ID": "ps-1"}),
            patch("avp_client.boto3.client", return_value=avp),
            patch("avp_client.DynamoDBCache"),
        ):
            from avp_client import AVPClient

            client = AVPClient()
            asyncio.run(
                client.is_authorized(
                    _principal(teams=["team-a"]),
                    "collection:read",
                    "collections",
                    "c1",
                    attributes,
                )
            )
        (call,) = avp.is_authorized.call_args_list
        (resource,) = [
            e
            for e in call.kwargs["entities"]["entityList"]
            if e["identifier"] == {"entityType": "MediaLake::Collection", "entityId": "c1"}
        ]
        return resource["attributes"]

    def test_only_the_level_and_the_tenant_reach_cedar(self):
        attributes = self._call(
            {
                "tenant_id": TENANT,
                "access_level": "editor",
                "access_fingerprint": "0123456789abcdef",
            }
        )
        assert attributes == {"tenant_id": {"string": TENANT}, "access_level": {"string": "editor"}}

    def test_no_level_means_no_attribute(self):
        assert self._call({"tenant_id": TENANT}) == {"tenant_id": {"string": TENANT}}

    def test_owner_and_share_attributes_are_no_longer_sent(self):
        attributes = self._call(
            {
                "tenant_id": TENANT,
                "owner_team": "team-a",
                "shared_with_users": ["u"],
                "shared_with_teams": ["team-a"],
            }
        )
        assert set(attributes) == {"tenant_id"}


class TestDecisionCacheKey:
    _BASE = {
        "tenant_id": TENANT,
        "principal_type": "user",
        "principal_id": "user-1",
        "action": "collection:read",
        "resource_type": "collections",
        "resource_id": "c1",
    }

    def _key(self, **attrs: str) -> str:
        return build_cache_key(**self._BASE, resource_attributes={"tenant_id": TENANT, **attrs})

    def test_the_key_carries_the_row_fingerprint_and_the_level(self):
        key = self._key(access_fingerprint="aaaaaaaaaaaaaaaa", access_level="editor")
        assert key.endswith(":acc:aaaaaaaaaaaaaaaa:editor")

    def test_a_new_row_version_changes_the_key(self):
        assert self._key(access_fingerprint="a" * 16, access_level="editor") != self._key(
            access_fingerprint="b" * 16, access_level="editor"
        )

    def test_a_different_level_changes_the_key(self):
        assert self._key(access_fingerprint="a" * 16, access_level="editor") != self._key(
            access_fingerprint="a" * 16, access_level="viewer"
        )

    def test_without_a_fingerprint_the_key_does_not_claim_freshness(self):
        assert ":acc:" not in self._key(access_level="editor")
        assert ":acc:" not in self._key()

    def test_other_resources_keep_their_key(self):
        key = build_cache_key(**self._BASE, resource_attributes={"tenant_id": TENANT, "owner": "u"})
        assert key.endswith(f":attr:{TENANT}:u") and ":acc:" not in key

    def test_a_revoke_end_to_end_changes_the_key(self, table):
        _put(
            table,
            "c1",
            grants={"users": {"user-1": {"level": "editor"}}, "teams": {}, "tenant": {}},
        )

        def key_now() -> str:
            outcome = _resolve("c1")
            return self._key(
                access_fingerprint=outcome.access_fingerprint, access_level=outcome.access_level
            )

        before = key_now()
        assert key_now() == before  # stable while nothing changes
        _put(table, "c1", version=2)
        assert key_now() != before


class TestHandlerWiring:
    def test_a_collection_route_resolves_through_the_projection(self):
        import handler

        assert handler.is_collection_noun is ca.is_collection_noun
        assert handler.resolve_collection_access is ca.resolve_collection_access


ADMIN_PERMISSION_SETS = [
    (["*:*"], True),
    (["collections:admin"], True),
    (["collections:*"], True),
    (["*:admin"], True),
    (["collections:read", "collections:admin"], True),
    (["collections:read"], False),
    (["collections:read", "collections:update"], False),
    (["assets:*"], False),
    (["*:read"], False),
    (["platform.*:*"], False),
    ([], False),
]


@pytest.mark.parametrize(("permissions", "expected"), ADMIN_PERMISSION_SETS)
def test_collections_admin_predicate_parity_with_the_service(permissions, expected):
    """The edge and the service agree on who a collections tenant admin is.

    The service asks ``ctx.has_permission("collections:admin")``, which is
    ``shared_utilities.permissions.permission_granted``; the authorizer asks its
    byte-identical copy through ``is_collections_admin``. A wildcard role such as
    ``collections:*`` must be an admin in both or in neither.
    """
    from shared_utilities.permissions import permission_granted as service_side

    assert service_side(permissions, "collections:admin") is expected
    assert ca.is_collections_admin(permissions) is expected
    assert ca.caller_for(_principal("u", perms=permissions))["is_tenant_admin"] is expected

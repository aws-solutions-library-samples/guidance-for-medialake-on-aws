"""Moto-backed tests for the dashboard repository.

Covers optimistic concurrency (VersionConflictError), the COW pointer race
(PointerExistsError), version-preserving banner dismissal, the batched
resolution read, and owner/tenant scoping (F4.9).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from botocore.exceptions import ClientError
from infra.repositories import (
    DashboardRepository,
    PointerExistsError,
    VersionConflictError,
)

from .conftest import TEST_TENANT_ID, TEST_USER_ID

TABLE = "test-dashboard-table"


def _repo(ddb) -> DashboardRepository:
    return DashboardRepository(TABLE, dynamodb_resource=ddb)


def _dashboard(dashboard_id="d-1", name="My Dashboard", **extra):
    return {
        "dashboard_id": dashboard_id,
        "tenant_id": TEST_TENANT_ID,
        "user_id": TEST_USER_ID,
        "name": name,
        "widgets": [],
        "layouts": {"lg": [], "md": [], "sm": []},
        **extra,
    }


def _seed_tenant_standard(ddb, tenant_id=TEST_TENANT_ID, version=1):
    ddb.Table(TABLE).put_item(
        Item={
            "PK": f"TENANT#{tenant_id}",
            "SK": "DASHBOARD#standard",
            "tenant_id": tenant_id,
            "version": version,
            "widgets": [],
            "enforcement": {"allow_user_customization": True},
        }
    )


def _seed_platform_default(ddb, version=1):
    ddb.Table(TABLE).put_item(
        Item={
            "PK": "PLATFORM",
            "SK": "DASHBOARD#default",
            "version": version,
            "widgets": [],
            "enforcement": {"allow_tenant_standard": True, "allow_user_customization": True},
        }
    )


class TestCrud:
    def test_create_and_get_roundtrip(self, ddb_resource):
        repo = _repo(ddb_resource)
        written = repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard())
        assert written["version"] == 1
        assert "PK" not in written and "SK" not in written
        assert "entity_type" not in written

        fetched = repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        assert fetched is not None
        assert fetched["name"] == "My Dashboard"
        assert "PK" not in fetched and "entity_type" not in fetched

    def test_get_missing_returns_none(self, ddb_resource):
        repo = _repo(ddb_resource)
        assert repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "nope") is None

    def test_list_dashboards_excludes_pointer(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        items, cursor = repo.list_dashboards(TEST_TENANT_ID, TEST_USER_ID)
        assert {i["dashboard_id"] for i in items} == {"d-1", "d-2"}
        assert cursor is None

    def test_list_pagination_cursor(self, ddb_resource):
        repo = _repo(ddb_resource)
        for i in range(5):
            repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard(f"d-{i}"))

        page1, cursor1 = repo.list_dashboards(TEST_TENANT_ID, TEST_USER_ID, limit=3)
        assert len(page1) == 3
        assert cursor1 is not None

        page2, _ = repo.list_dashboards(TEST_TENANT_ID, TEST_USER_ID, limit=3, cursor=cursor1)
        seen = {i["dashboard_id"] for i in page1} | {i["dashboard_id"] for i in page2}
        assert seen == {f"d-{i}" for i in range(5)}

    def test_count_dashboards(self, ddb_resource):
        repo = _repo(ddb_resource)
        assert repo.count_dashboards(TEST_TENANT_ID, TEST_USER_ID) == 0
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        assert repo.count_dashboards(TEST_TENANT_ID, TEST_USER_ID) == 2

    def test_delete_returns_true_then_false(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard())
        assert repo.delete_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1") is True
        assert repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1") is None
        assert repo.delete_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1") is False


class TestVersionConflict:
    def test_create_when_exists_raises(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard())
        with pytest.raises(VersionConflictError):
            repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard())

    def test_update_with_matching_version_increments(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard())
        updated = repo.put_dashboard(
            TEST_TENANT_ID,
            TEST_USER_ID,
            _dashboard(name="Renamed"),
            expected_version=1,
        )
        assert updated["version"] == 2
        assert updated["name"] == "Renamed"

    def test_stale_version_raises_conflict(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard())
        repo.put_dashboard(
            TEST_TENANT_ID, TEST_USER_ID, _dashboard(name="Second"), expected_version=1
        )
        # Another writer still holding version 1 loses.
        with pytest.raises(VersionConflictError):
            repo.put_dashboard(
                TEST_TENANT_ID, TEST_USER_ID, _dashboard(name="Stale"), expected_version=1
            )
        # The winning write is intact.
        current = repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        assert current["name"] == "Second"
        assert current["version"] == 2

    def test_update_of_missing_dashboard_raises_conflict(self, ddb_resource):
        repo = _repo(ddb_resource)
        with pytest.raises(VersionConflictError):
            repo.put_dashboard(
                TEST_TENANT_ID, TEST_USER_ID, _dashboard("ghost"), expected_version=1
            )


class TestDefaultPointer:
    def test_pointer_roundtrip(self, ddb_resource):
        repo = _repo(ddb_resource)
        assert repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) is None
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        assert repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) == "d-1"

    def test_set_pointer_overwrites(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-2")
        assert repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) == "d-2"

    def test_clear_pointer(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        repo.clear_default_pointer(TEST_TENANT_ID, TEST_USER_ID)
        assert repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) is None
        # Idempotent when unset.
        repo.clear_default_pointer(TEST_TENANT_ID, TEST_USER_ID)


class TestCowPointerRace:
    def test_create_with_pointer_writes_both(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-cow"))
        assert repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) == "d-cow"
        created = repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-cow")
        assert created is not None
        assert created["version"] == 1

    def test_pointer_race_raises_and_creates_nothing(self, ddb_resource):
        """When the DEFAULT pointer already exists (another request won the
        COW race), the whole transaction fails — no orphan dashboard."""
        repo = _repo(ddb_resource)
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-first"))

        with pytest.raises(PointerExistsError):
            repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-second"))

        # Pointer still points at the winner; the loser's record was not created.
        assert repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) == "d-first"
        assert repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-second") is None


class TestDismissUpdate:
    def test_dismiss_persists_without_bumping_version(self, ddb_resource):
        """Dismissal is UI state, not a content edit — it must not advance
        ``version`` or ``updated_at`` (no spurious 409s for other sessions)."""
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard())
        before = repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        repo.dismiss_update(TEST_TENANT_ID, TEST_USER_ID, "d-1", governing_version=5)

        after = repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        assert after["dismissed_governing_version"] == 5
        assert after["version"] == before["version"]
        assert after["updated_at"] == before["updated_at"]

        # A writer holding the pre-dismissal version still succeeds.
        repo.put_dashboard(
            TEST_TENANT_ID, TEST_USER_ID, _dashboard(name="Post-dismiss"), expected_version=1
        )

    def test_dismiss_missing_dashboard_fails(self, ddb_resource):
        repo = _repo(ddb_resource)
        with pytest.raises(ClientError):
            repo.dismiss_update(TEST_TENANT_ID, TEST_USER_ID, "ghost", governing_version=5)


class TestResolveBatch:
    def test_all_tiers_present(self, ddb_resource):
        repo = _repo(ddb_resource)
        _seed_tenant_standard(ddb_resource, version=3)
        _seed_platform_default(ddb_resource, version=7)
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"]["dashboard_id"] == "d-1"
        assert result["personal"]["dashboard_id"] == "d-1"
        assert result["tenant_standard"]["version"] == 3
        assert result["platform_default"]["version"] == 7
        # Structural keys are stripped everywhere.
        for record in result.values():
            assert "PK" not in record and "SK" not in record

    def test_empty_table_returns_all_none(self, ddb_resource):
        repo = _repo(ddb_resource)
        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result == {
            "pointer": None,
            "personal": None,
            "tenant_standard": None,
            "platform_default": None,
        }

    def test_dangling_pointer_yields_none_personal(self, ddb_resource):
        """Pointer exists but its dashboard was deleted → personal is None."""
        repo = _repo(ddb_resource)
        _seed_platform_default(ddb_resource)
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-deleted")

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"]["dashboard_id"] == "d-deleted"
        assert result["personal"] is None
        assert result["platform_default"] is not None

    def test_no_pointer_skips_personal_read(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"] is None
        assert result["personal"] is None


class TestOwnerScoping:
    """F4.9: repository methods key exclusively off the caller's partition —
    cross-tenant and cross-user reads/writes touch nothing."""

    def test_cross_user_reads_return_nothing(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, "user-a", _dashboard())

        assert repo.get_dashboard(TEST_TENANT_ID, "user-b", "d-1") is None
        items, _ = repo.list_dashboards(TEST_TENANT_ID, "user-b")
        assert items == []
        assert repo.count_dashboards(TEST_TENANT_ID, "user-b") == 0

    def test_cross_tenant_reads_return_nothing(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard("tenant-a", TEST_USER_ID, _dashboard())

        assert repo.get_dashboard("tenant-b", TEST_USER_ID, "d-1") is None
        items, _ = repo.list_dashboards("tenant-b", TEST_USER_ID)
        assert items == []

    def test_cross_partition_delete_is_a_noop(self, ddb_resource):
        """Deleting with another user's or tenant's context returns False and
        leaves the owner's record intact."""
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, "user-a", _dashboard())

        assert repo.delete_dashboard(TEST_TENANT_ID, "user-b", "d-1") is False
        assert repo.delete_dashboard("tenant-other", "user-a", "d-1") is False
        assert repo.get_dashboard(TEST_TENANT_ID, "user-a", "d-1") is not None

    def test_pointers_are_per_user(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.set_default_pointer(TEST_TENANT_ID, "user-a", "d-1")
        assert repo.get_default_pointer(TEST_TENANT_ID, "user-b") is None
        assert repo.get_default_pointer("tenant-other", "user-a") is None

    def test_tenant_standard_is_per_tenant(self, ddb_resource):
        repo = _repo(ddb_resource)
        _seed_tenant_standard(ddb_resource, tenant_id="tenant-a")
        assert repo.get_tenant_standard("tenant-a") is not None
        assert repo.get_tenant_standard("tenant-b") is None

    def test_resolve_batch_is_partition_scoped(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_with_pointer(TEST_TENANT_ID, "user-a", _dashboard("d-a"))
        _seed_tenant_standard(ddb_resource, tenant_id=TEST_TENANT_ID)

        other = repo.resolve_batch(TEST_TENANT_ID, "user-b")
        assert other["pointer"] is None
        assert other["personal"] is None
        # Governing tiers are shared within the tenant.
        assert other["tenant_standard"] is not None

        foreign = repo.resolve_batch("tenant-other", "user-a")
        assert foreign["pointer"] is None
        assert foreign["tenant_standard"] is None


class TestCowMarshalledTransaction:
    """Verify create_with_pointer uses properly marshalled items for the
    low-level TransactWriteItems call (no plain Python dicts)."""

    def test_create_with_pointer_handles_decimal_and_nested_types(self, ddb_resource):
        """The transaction must handle Decimal values from _dynamo_safe and
        nested structures without parameter validation errors."""
        from decimal import Decimal

        repo = _repo(ddb_resource)
        dashboard = {
            "dashboard_id": "d-marshal",
            "tenant_id": TEST_TENANT_ID,
            "user_id": TEST_USER_ID,
            "name": "Marshalled",
            "widgets": [{"id": "w-1", "type": "favorites", "config": {"maxItems": Decimal("10")}}],
            "layouts": {"lg": [{"i": "w-1", "x": 0, "y": 0, "w": Decimal("6"), "h": Decimal("4")}]},
            "version": 1,
        }
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, dashboard)

        created = repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-marshal")
        assert created is not None
        assert created["name"] == "Marshalled"
        assert created["widgets"][0]["config"]["maxItems"] == 10
        assert repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) == "d-marshal"

    def test_create_with_pointer_handles_float_values(self, ddb_resource):
        """Floats in widget config are converted to Decimal before marshalling."""
        repo = _repo(ddb_resource)
        dashboard = {
            "dashboard_id": "d-float",
            "tenant_id": TEST_TENANT_ID,
            "user_id": TEST_USER_ID,
            "name": "Float Test",
            "widgets": [{"id": "w-1", "type": "favorites", "config": {"ratio": 0.75}}],
            "layouts": {"lg": []},
            "version": 1,
        }
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, dashboard)

        created = repo.get_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-float")
        assert created is not None
        assert created["widgets"][0]["config"]["ratio"] == Decimal("0.75")


class TestResolveBatchSingleRoundTrip:
    """Resolve_batch must fetch all data in a single BatchGetItem call
    (no separate GetItem for the personal dashboard)."""

    def test_resolve_uses_shadow_not_get_dashboard(self, ddb_resource, monkeypatch):
        """Patching get_dashboard to raise ensures resolve_batch never calls it."""
        repo = _repo(ddb_resource)
        _seed_platform_default(ddb_resource, version=2)
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))

        def _must_not_call(*args, **kwargs):
            raise AssertionError("resolve_batch must not call get_dashboard")

        monkeypatch.setattr(repo, "get_dashboard", _must_not_call)

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"]["dashboard_id"] == "d-1"
        assert result["personal"]["dashboard_id"] == "d-1"
        assert result["platform_default"]["version"] == 2

    def test_shadow_updated_on_put_dashboard(self, ddb_resource, monkeypatch):
        """Writing a dashboard that is the current default updates the shadow."""
        repo = _repo(ddb_resource)
        _seed_platform_default(ddb_resource)
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))

        updated = repo.put_dashboard(
            TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1", name="Renamed"), expected_version=1
        )
        assert updated["name"] == "Renamed"

        def _must_not_call(*args, **kwargs):
            raise AssertionError("resolve_batch must not call get_dashboard")

        monkeypatch.setattr(repo, "get_dashboard", _must_not_call)

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["personal"]["name"] == "Renamed"
        assert result["personal"]["version"] == 2

    def test_shadow_cleared_on_clear_pointer(self, ddb_resource, monkeypatch):
        """Clearing the pointer also removes the shadow record."""
        repo = _repo(ddb_resource)
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.clear_default_pointer(TEST_TENANT_ID, TEST_USER_ID)

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"] is None
        assert result["personal"] is None


def _get_shadow(ddb, tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID):
    """Read the raw DEFAULT#DASHBOARD shadow record (or None)."""
    response = ddb.Table(TABLE).get_item(
        Key={"PK": f"TENANT#{tenant_id}#USER#{user_id}", "SK": "DEFAULT#DASHBOARD"},
    )
    return response.get("Item")


class TestPointerShadowConsistency:
    """The DEFAULT pointer and DEFAULT#DASHBOARD shadow must move together —
    every mutation path commits them in one transaction, so a batch read can
    never observe a pointer for one dashboard and a shadow of another."""

    def test_switching_default_moves_shadow(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1", name="First"))
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2", name="Second"))

        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-2")

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"]["dashboard_id"] == "d-2"
        assert result["personal"]["dashboard_id"] == "d-2"
        assert result["personal"]["name"] == "Second"

    def test_updating_current_default_refreshes_shadow(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        repo.put_dashboard(
            TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1", name="Edited"), expected_version=1
        )

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["personal"]["name"] == "Edited"
        assert result["personal"]["version"] == 2

    def test_updating_non_default_leaves_shadow_untouched(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1", name="Default"))
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2", name="Other"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        repo.put_dashboard(
            TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2", name="Other v2"), expected_version=1
        )

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["personal"]["dashboard_id"] == "d-1"
        assert result["personal"]["name"] == "Default"

    def test_dismiss_on_current_default_updates_shadow(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        repo.dismiss_update(TEST_TENANT_ID, TEST_USER_ID, "d-1", governing_version=7)

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["personal"]["dismissed_governing_version"] == 7

    def test_dismiss_on_non_default_leaves_shadow_untouched(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        repo.dismiss_update(TEST_TENANT_ID, TEST_USER_ID, "d-2", governing_version=7)

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert "dismissed_governing_version" not in result["personal"]

    def test_deleting_current_default_clears_pointer_and_shadow(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_with_pointer(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))

        assert repo.delete_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-1") is True

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"] is None
        assert result["personal"] is None
        assert _get_shadow(ddb_resource) is None

    def test_deleting_non_default_leaves_pointer_and_shadow(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        assert repo.delete_dashboard(TEST_TENANT_ID, TEST_USER_ID, "d-2") is True

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"]["dashboard_id"] == "d-1"
        assert result["personal"]["dashboard_id"] == "d-1"

    def test_set_pointer_to_missing_dashboard_removes_stale_shadow(self, ddb_resource):
        """Repointing at a dashboard that does not exist must not leave the
        previous default's shadow behind — resolve would serve the wrong one."""
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-ghost")

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"]["dashboard_id"] == "d-ghost"
        assert result["personal"] is None
        assert _get_shadow(ddb_resource) is None

    def test_stale_source_read_fails_without_moving_pointer(self, ddb_resource, monkeypatch):
        """Failure path: the shadow content read is stale (a concurrent edit
        bumped the dashboard between read and commit). The transaction's
        version ConditionCheck must fail the whole write — the pointer is
        never advanced with a stale shadow."""
        repo = _repo(ddb_resource)
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1", name="Old default"))
        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-2", name="Current"))
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")

        real_get = repo.get_dashboard

        def _stale_get(tenant_id, user_id, dashboard_id):
            item = real_get(tenant_id, user_id, dashboard_id)
            # Simulate a concurrent edit landing after our read: the item we
            # hold no longer matches the stored version.
            return {**item, "version": int(item["version"]) + 1, "name": "Phantom"}

        monkeypatch.setattr(repo, "get_dashboard", _stale_get)

        with pytest.raises(ClientError):
            repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-2")

        # Pointer and shadow are unchanged and still consistent with each other.
        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["pointer"]["dashboard_id"] == "d-1"
        assert result["personal"]["dashboard_id"] == "d-1"
        assert result["personal"]["name"] == "Old default"

    def test_create_default_dashboard_backfills_shadow(self, ddb_resource):
        """Creating a dashboard whose id an existing pointer already targets
        (dangling pointer healed) writes the shadow in the same transaction."""
        repo = _repo(ddb_resource)
        repo.set_default_pointer(TEST_TENANT_ID, TEST_USER_ID, "d-1")
        assert _get_shadow(ddb_resource) is None

        repo.put_dashboard(TEST_TENANT_ID, TEST_USER_ID, _dashboard("d-1", name="Healed"))

        result = repo.resolve_batch(TEST_TENANT_ID, TEST_USER_ID)
        assert result["personal"]["dashboard_id"] == "d-1"
        assert result["personal"]["name"] == "Healed"


class TestGoverningTierReads:
    def test_get_platform_default(self, ddb_resource):
        repo = _repo(ddb_resource)
        assert repo.get_platform_default() is None
        _seed_platform_default(ddb_resource, version=4)
        record = repo.get_platform_default()
        assert record["version"] == 4
        assert "PK" not in record


def _governance_record(**extra):
    return {
        "widgets": [],
        "layouts": {"lg": [], "md": [], "sm": []},
        "enforcement": {"allow_user_customization": True},
        "last_modified_via": "api",
        **extra,
    }


class TestGovernanceAtomicHistory:
    """History snapshot + version increment happen atomically
    under the same expected-version condition — a stale write mutates nothing."""

    def test_stale_tenant_standard_put_writes_no_history(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_tenant_standard(TEST_TENANT_ID, _governance_record())  # v1
        repo.put_tenant_standard(TEST_TENANT_ID, _governance_record(), expected_version=1)  # v2

        with pytest.raises(VersionConflictError):
            repo.put_tenant_standard(TEST_TENANT_ID, _governance_record(), expected_version=1)

        # Only the legitimate v1 snapshot exists; the stale write added nothing.
        versions = repo.list_tenant_standard_versions(TEST_TENANT_ID)
        assert [int(v["snapshot_version"]) for v in versions] == [1]
        assert repo.get_tenant_standard(TEST_TENANT_ID)["version"] == 2

    def test_stale_platform_default_put_writes_no_history(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_platform_default(_governance_record())  # v1
        repo.put_platform_default(_governance_record(), expected_version=1)  # v2

        with pytest.raises(VersionConflictError):
            repo.put_platform_default(_governance_record(), expected_version=1)

        versions = repo.list_platform_default_versions()
        assert [int(v["snapshot_version"]) for v in versions] == [1]
        assert repo.get_platform_default()["version"] == 2

    def test_update_of_missing_tenant_standard_raises_without_history(self, ddb_resource):
        repo = _repo(ddb_resource)
        with pytest.raises(VersionConflictError):
            repo.put_tenant_standard(TEST_TENANT_ID, _governance_record(), expected_version=3)
        assert repo.list_tenant_standard_versions(TEST_TENANT_ID) == []


class TestGovernanceHistoryNumericOrdering:
    """History sort must be numeric on snapshot_version, not
    lexicographic on the ``...#v{n}`` sort key (where v9 > v10)."""

    def _bump_tenant_standard(self, repo, times):
        repo.put_tenant_standard(TEST_TENANT_ID, _governance_record())  # v1
        for i in range(1, times + 1):
            repo.put_tenant_standard(TEST_TENANT_ID, _governance_record(), expected_version=i)

    def test_list_tenant_standard_versions_numeric_desc(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._bump_tenant_standard(repo, 11)  # snapshots v1..v11, record v12

        versions = repo.list_tenant_standard_versions(TEST_TENANT_ID)
        assert [int(v["snapshot_version"]) for v in versions] == [11, 10, 9, 8, 7]

    def test_prune_keeps_five_highest_numeric_versions(self, ddb_resource):
        from boto3.dynamodb.conditions import Key

        repo = _repo(ddb_resource)
        self._bump_tenant_standard(repo, 11)

        response = ddb_resource.Table(TABLE).query(
            KeyConditionExpression=(
                Key("PK").eq(f"TENANT#{TEST_TENANT_ID}")
                & Key("SK").begins_with("DASHBOARD#standard#v")
            ),
        )
        retained = sorted(int(i["snapshot_version"]) for i in response["Items"])
        assert retained == [7, 8, 9, 10, 11]

    def test_list_platform_default_versions_numeric_desc(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.put_platform_default(_governance_record())
        for i in range(1, 12):
            repo.put_platform_default(_governance_record(), expected_version=i)

        versions = repo.list_platform_default_versions()
        assert [int(v["snapshot_version"]) for v in versions] == [11, 10, 9, 8, 7]

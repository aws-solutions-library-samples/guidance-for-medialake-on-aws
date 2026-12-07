"""Unit tests for Me Service repository fixes.

Tests verify:
- get_favorites uses tenant-prefixed PK
- remove_favorite passes tenant_id to _find_favorite
- update_settings passes tenant_id to get_settings
- reset_settings passes tenant_id to get_settings
- Round-trip: add favorite then read it back
- Cross-tenant isolation for favorites

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE_NAME = "test-me-table"


def _create_table():
    """Create the mocked DynamoDB table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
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


def _repo():
    from me.api.repository import MeRepository

    return MeRepository(table_name=TABLE_NAME)


def _scan(table) -> list[dict]:
    return table.scan().get("Items", [])


# =========================================================================
# get_favorites — tenant-prefixed PK
# =========================================================================


class TestGetFavoritesTenantPK:
    @mock_aws
    def test_returns_favorites_at_tenant_scoped_pk(self):
        """get_favorites with tenant-prefixed PK returns correct results."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        tenant_id, user_id = "t-alpha", "user-001"

        table.put_item(
            Item={
                "PK": f"TENANT#{tenant_id}#USER#{user_id}",
                "SK": "FAV#asset#9999999990000",
                "favorite_id": "fav-1",
                "item_id": "asset-42",
                "item_type": "asset",
                "added_at": "2024-06-01T00:00:00+00:00",
            }
        )

        repo = _repo()
        favorites, cursor = repo.get_favorites(tenant_id, user_id)

        assert len(favorites) == 1
        assert favorites[0].itemId == "asset-42"
        assert favorites[0].itemType == "asset"

    @mock_aws
    def test_old_pk_pattern_returns_empty(self):
        """get_favorites with old USER#{id} PK returns empty — proves tenant scoping."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        tenant_id, user_id = "t-alpha", "user-001"

        # Seed under the OLD (wrong) PK pattern
        table.put_item(
            Item={
                "PK": f"USER#{user_id}",
                "SK": "FAV#asset#9999999990000",
                "favorite_id": "fav-old",
                "item_id": "asset-old",
                "item_type": "asset",
                "added_at": "2024-01-01T00:00:00+00:00",
            }
        )

        repo = _repo()
        favorites, _ = repo.get_favorites(tenant_id, user_id)

        assert len(favorites) == 0, "Old PK pattern should not be visible via tenant-scoped query"


# =========================================================================
# remove_favorite — tenant-scoped lookup and delete
# =========================================================================


class TestRemoveFavoriteTenantPropagation:
    @mock_aws
    def test_remove_favorite_finds_and_deletes_via_tenant_scoped_pk(self):
        """remove_favorite correctly finds and deletes via tenant-scoped PK."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        tenant_id, user_id = "t-beta", "user-002"
        pk = f"TENANT#{tenant_id}#USER#{user_id}"

        repo = _repo()
        repo.add_favorite(tenant_id, user_id, "col-99", "collection")
        assert {i["PK"] for i in _scan(table)} == {pk}

        result = repo.remove_favorite(tenant_id, user_id, "col-99", "collection")

        assert result is True
        # Both the favorite and its lookup marker are gone.
        assert _scan(table) == []

    @mock_aws
    def test_remove_favorite_returns_false_when_not_found(self):
        """remove_favorite returns False when favorite doesn't exist."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()

        repo = _repo()
        result = repo.remove_favorite("t-beta", "user-002", "nonexistent", "asset")

        assert result is False


# =========================================================================
# update_settings — passes tenant_id to get_settings
# =========================================================================


class TestUpdateSettingsTenantPropagation:
    @mock_aws
    def test_update_settings_reads_existing_via_tenant_scoped_pk(self):
        """update_settings reads existing settings via tenant-scoped PK before merging."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        tenant_id, user_id = "t-gamma", "user-003"
        pk = f"TENANT#{tenant_id}#USER#{user_id}"

        # Seed existing settings
        table.put_item(
            Item={
                "PK": pk,
                "SK": "SETTINGS",
                "user_id": user_id,
                "onboarding": {"welcomeSeenAt": "2026-01-01T00:00:00Z"},
            }
        )

        repo = _repo()
        result = repo.update_settings(tenant_id, user_id, {"onboarding": {"promptsDisabled": True}})

        # The existing value is preserved (merged), the new one added
        assert result["onboarding"]["promptsDisabled"] is True
        assert result["onboarding"]["welcomeSeenAt"] == "2026-01-01T00:00:00Z"

    @mock_aws
    def test_update_settings_writes_to_tenant_scoped_pk(self):
        """update_settings writes the merged result under tenant-scoped PK."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        tenant_id, user_id = "t-gamma", "user-003"
        pk = f"TENANT#{tenant_id}#USER#{user_id}"

        repo = _repo()
        repo.update_settings(tenant_id, user_id, {"onboarding": {"promptsDisabled": True}})

        items = [i for i in _scan(table) if i["SK"] == "SETTINGS"]
        assert len(items) == 1
        assert items[0]["PK"] == pk
        assert items[0]["onboarding"]["promptsDisabled"] is True

    @mock_aws
    def test_language_is_stored_once_for_the_person(self):
        """Localization follows the person: PK=USER#{user_id}, the same in every tenant."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _repo()
        repo.update_settings("t-gamma", "user-003", {"localization": {"language": "fr"}})

        items = [i for i in _scan(table) if i["SK"] == "SETTINGS"]
        assert [i["PK"] for i in items] == ["USER#user-003"]
        assert repo.get_settings("t-other", "user-003")["localization"]["language"] == "fr"


# =========================================================================
# Round-trip: add_favorite then get_favorites
# =========================================================================


class TestFavoriteRoundTrip:
    """Round-trip test: add a favorite then read it back."""

    @mock_aws
    def test_add_then_get_returns_added_item(self):
        """add_favorite followed by get_favorites returns the added item."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        tenant_id, user_id = "t-echo", "user-005"

        repo = _repo()
        added = repo.add_favorite(tenant_id, user_id, item_id="wf-77", item_type="workflow")

        favorites, _ = repo.get_favorites(tenant_id, user_id)

        assert len(favorites) == 1
        assert favorites[0].itemId == "wf-77"
        assert favorites[0].itemType == "workflow"
        assert favorites[0].favoriteId == added.favoriteId


# =========================================================================
# Cross-tenant isolation
# =========================================================================


class TestCrossTenantIsolation:
    """Favorites added under tenant A are not visible under tenant B."""

    @mock_aws
    def test_favorites_isolated_between_tenants(self):
        """Favorites added under tenant A are invisible to tenant B."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        user_id = "user-shared"
        tenant_a, tenant_b = "t-tenant-a", "t-tenant-b"

        repo = _repo()
        repo.add_favorite(tenant_a, user_id, item_id="asset-1", item_type="asset")
        repo.add_favorite(tenant_b, user_id, item_id="asset-2", item_type="asset")

        favs_a, _ = repo.get_favorites(tenant_a, user_id)
        favs_b, _ = repo.get_favorites(tenant_b, user_id)

        assert len(favs_a) == 1
        assert favs_a[0].itemId == "asset-1"

        assert len(favs_b) == 1
        assert favs_b[0].itemId == "asset-2"


# =========================================================================
# Onboarding settings namespace (per-user walkthrough progress)
# =========================================================================


class TestOnboardingSettingsNamespace:
    """The 'onboarding' settings namespace persists and deep-merges correctly."""

    @mock_aws
    def test_get_settings_returns_onboarding_defaults(self):
        """A user with no stored settings gets the onboarding defaults (no legacy tracks)."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()

        onboarding = _repo().get_settings("t-onb", "user-onb")["onboarding"]
        assert onboarding["version"] == 2
        assert "productTour" not in onboarding and "systemSetup" not in onboarding

    @mock_aws
    def test_onboarding_update_does_not_disturb_appearance(self):
        """Writing onboarding state leaves other namespaces (appearance) at defaults."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()

        repo = _repo()
        result = repo.update_settings(
            "t-onb", "user-onb", {"onboarding": {"welcomeSeenAt": "2026-10-02"}}
        )

        assert result["onboarding"]["welcomeSeenAt"] == "2026-10-02"
        assert result["appearance"]["mode"] == "dark"
        assert result["appearance"]["theme"] == "slate"


# =========================================================================
# Onboarding v2 — keyed tour / checklist / sample-data state
# =========================================================================


class TestOnboardingV2:
    """Keyed maps deep-merge per key; sampleData is replaced wholesale."""

    @mock_aws
    def test_defaults_include_empty_v2_maps(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()

        onboarding = _repo().get_settings("t-v2", "u-v2")["onboarding"]
        assert onboarding["tours"] == {}
        assert onboarding["checklists"] == {}
        assert onboarding["offered"] == {}
        assert onboarding["sampleData"] is None
        assert onboarding["welcomeSeenAt"] is None

    @mock_aws
    def test_writing_one_tour_keeps_the_others(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.update_settings(
            "t-v2",
            "u-v2",
            {"onboarding": {"tours": {"basics": {"status": "completed", "version": 1}}}},
        )
        result = repo.update_settings(
            "t-v2",
            "u-v2",
            {"onboarding": {"tours": {"assets": {"status": "dismissed", "version": 1}}}},
        )

        tours = result["onboarding"]["tours"]
        assert tours["basics"]["status"] == "completed"
        assert tours["assets"]["status"] == "dismissed"

    @mock_aws
    def test_checklist_manual_ticks_accumulate(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.update_settings(
            "t-v2",
            "u-v2",
            {"onboarding": {"checklists": {"platform": {"manual": {"regions": True}}}}},
        )
        result = repo.update_settings(
            "t-v2",
            "u-v2",
            {"onboarding": {"checklists": {"platform": {"manual": {"observability": True}}}}},
        )

        manual = result["onboarding"]["checklists"]["platform"]["manual"]
        assert manual == {"regions": True, "observability": True}

    @mock_aws
    def test_sample_data_round_trip_and_clear(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        sample = {
            "loadedAt": "2026-10-02T00:00:00+00:00",
            "assetIds": ["a1", "a2"],
            "collectionIds": ["c1"],
            "entityIds": [],
        }
        loaded = repo.update_settings("t-v2", "u-v2", {"onboarding": {"sampleData": sample}})
        assert loaded["onboarding"]["sampleData"]["assetIds"] == ["a1", "a2"]

        cleared = repo.update_settings("t-v2", "u-v2", {"onboarding": {"sampleData": None}})
        assert cleared["onboarding"]["sampleData"] is None
        # Clearing sample data leaves the rest of the namespace alone.
        assert cleared["onboarding"]["version"] == 2

    @mock_aws
    def test_onboarding_state_is_per_tenant(self):
        """The settings PK carries the tenant: progress in one tenant is not another's."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        repo.update_settings(
            "t-a",
            "u-1",
            {"onboarding": {"tours": {"basics": {"status": "completed", "version": 1}}}},
        )
        other = repo.get_settings("t-b", "u-1")
        assert other["onboarding"]["tours"] == {}


# =========================================================================
# Settings writes are atomic per namespace (no lost updates)
# =========================================================================


class TestSettingsWriteConcurrency:
    """Interleave a second writer between a write's read and its update.

    The old update_settings read the whole item, merged, and put_item'd it back
    unconditionally, so whichever of two concurrent writes landed second erased
    the other. These tests run the second write INSIDE the first one's read
    window and require both to survive.
    """

    def _interleave(self, repo, tenant_id, user_id, other_write):
        """Run ``other_write`` once, right after the next settings read."""
        real_read = repo._read_settings_item
        fired = {"done": False}

        def read_then_interfere(key):
            item = real_read(key)
            if not fired["done"]:
                fired["done"] = True
                other_write()
            return item

        return patch.object(repo, "_read_settings_item", side_effect=read_then_interfere)

    @mock_aws
    def test_writes_to_different_namespaces_both_survive(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        t, u = "t-race", "u-race"

        with self._interleave(
            repo,
            t,
            u,
            lambda: MeRepository_update(repo, t, u, {"appearance": {"mode": "light"}}),
        ):
            repo.update_settings(t, u, {"onboarding": {"welcomeSeenAt": "2026-10-02"}})

        final = repo.get_settings(t, u)
        assert final["appearance"]["mode"] == "light"
        assert final["onboarding"]["welcomeSeenAt"] == "2026-10-02"

    @mock_aws
    def test_concurrent_writes_to_the_same_namespace_both_survive(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        t, u = "t-race2", "u-race2"
        repo.update_settings(t, u, {"onboarding": {"tours": {}}})  # an existing record

        with self._interleave(
            repo,
            t,
            u,
            lambda: MeRepository_update(repo, t, u, {"onboarding": {"offered": {"assets": True}}}),
        ):
            result = repo.update_settings(
                t, u, {"onboarding": {"tours": {"assets": {"status": "dismissed", "version": 1}}}}
            )

        # The returned settings and the stored ones both carry BOTH writes.
        for view in (result, repo.get_settings(t, u)):
            assert view["onboarding"]["offered"] == {"assets": True}
            assert view["onboarding"]["tours"]["assets"]["status"] == "dismissed"

    @mock_aws
    def test_gives_up_with_a_conflict_after_bounded_retries(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        t, u = "t-race4", "u-race4"
        from shared_utilities.exceptions import ConflictError

        real_read = repo._read_settings_item
        calls = {"n": 0}

        def always_interfere(key):
            item = real_read(key)
            calls["n"] += 1
            MeRepository_update(repo, t, u, {"appearance": {"mode": f"m{calls['n']}"}})
            return item

        with patch.object(repo, "_read_settings_item", side_effect=always_interfere):
            with pytest.raises(ConflictError):
                repo.update_settings(t, u, {"appearance": {"theme": "slate"}})
        assert calls["n"] == repo._SETTINGS_WRITE_ATTEMPTS

    @mock_aws
    def test_revision_bookkeeping_never_reaches_the_api(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        result = repo.update_settings("t-r5", "u-r5", {"appearance": {"mode": "light"}})
        assert not any(k.startswith("rev_") for k in result)
        assert not any(k.startswith("rev_") for k in repo.get_settings("t-r5", "u-r5"))


def MeRepository_update(repo, tenant_id, user_id, updates):
    """A second writer using the real (un-patched) write path."""
    from me.api.repository import MeRepository

    return MeRepository.update_settings(_unpatched(repo), tenant_id, user_id, updates)


def _unpatched(repo):
    """A view of ``repo`` whose reads are not intercepted (same table)."""
    from me.api.repository import MeRepository

    clone = MeRepository.__new__(MeRepository)
    clone._dynamodb = repo._dynamodb
    clone._table = repo._table
    return clone


# ---------------------------------------------------------------------------
# Favorites: ordering, type filter, cursor scope, failures
# ---------------------------------------------------------------------------


def _fav(table, tenant_id, user_id, item_type, reverse_ts, item_id):
    from shared_utilities.tenant_keys import user_pk  # noqa: PLC0415

    table.put_item(
        Item={
            "PK": user_pk(tenant_id, user_id),
            "SK": f"FAV#{item_type}#{reverse_ts}",
            "favorite_id": f"f-{item_id}",
            "item_id": item_id,
            "item_type": item_type,
            "added_at": "2026-01-01T00:00:00+00:00",
        }
    )


class TestFavoritesQuery:
    @mock_aws
    def test_newest_first(self):
        """The SK holds a reverse timestamp, so ascending order is newest first."""
        table = _create_table()
        _fav(table, "t1", "u1", "asset", "9999999990000", "older")
        _fav(table, "t1", "u1", "asset", "9999999980000", "newer")

        favorites, _ = _repo().get_favorites("t1", "u1")
        assert [f.itemId for f in favorites] == ["newer", "older"]

    @mock_aws
    def test_type_filter_fills_the_page(self):
        """Filtering after the read left pages short while more matches existed."""
        table = _create_table()
        for i in range(5):
            _fav(table, "t1", "u1", "asset", f"99999999{i:05d}", f"a{i}")
            _fav(table, "t1", "u1", "collection", f"99999999{i:05d}", f"c{i}")

        favorites, cursor = _repo().get_favorites("t1", "u1", item_type="collection", limit=3)
        assert [f.itemType for f in favorites] == ["collection"] * 3
        assert cursor is not None
        rest, _ = _repo().get_favorites("t1", "u1", item_type="collection", limit=3, cursor=cursor)
        assert {f.itemId for f in favorites + rest} == {f"c{i}" for i in range(5)}

    @mock_aws
    def test_cursor_from_another_user_is_rejected(self):
        table = _create_table()
        for i in range(3):
            _fav(table, "t1", "someone-else", "asset", f"99999999{i:05d}", f"x{i}")
        _, foreign = _repo().get_favorites("t1", "someone-else", limit=1)
        assert foreign

        # A client error (400), not a 500: ValidationError.
        from shared_utilities.exceptions import ValidationError

        with pytest.raises(ValidationError, match="Invalid pagination cursor"):
            _repo().get_favorites("t1", "u1", cursor=foreign)

    @mock_aws
    def test_read_errors_propagate(self):
        from botocore.exceptions import ClientError

        _create_table()
        repo = _repo()

        def boom(**_kwargs):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                "Query",
            )

        with patch.object(repo._table, "query", side_effect=boom), pytest.raises(ClientError):
            repo.get_favorites("t1", "u1")

    @mock_aws
    def test_same_millisecond_adds_keep_both_and_duplicates_are_refused(self):
        """Time-led keys include the item id, so two items added together both survive."""
        from datetime import UTC, datetime

        _create_table()
        repo = _repo()
        fixed = datetime(2026, 1, 1, tzinfo=UTC)

        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):  # noqa: ARG003 - matches datetime.now's signature
                return fixed

        with patch("me.api.repository.datetime", _Frozen):
            repo.add_favorite("t1", "u1", "item-1", "asset")
            repo.add_favorite("t1", "u1", "item-2", "asset")
            with pytest.raises(ValueError, match="DUPLICATE_FAVORITE"):
                repo.add_favorite("t1", "u1", "item-1", "asset")

        favorites, _ = repo.get_favorites("t1", "u1")
        assert sorted(f.itemId for f in favorites) == ["item-1", "item-2"]

    @mock_aws
    def test_unfiltered_list_is_newest_first_across_types(self):
        """A type-first key listed every asset before any collection, whatever its age."""
        _create_table()
        repo = _repo()
        stamps = iter([1000, 2000, 3000])

        from datetime import UTC, datetime

        class _Clock(datetime):
            @classmethod
            def now(cls, tz=None):  # noqa: ARG003
                return datetime.fromtimestamp(next(stamps), tz=UTC)

        with patch("me.api.repository.datetime", _Clock):
            repo.add_favorite("t1", "u1", "a-old", "asset")
            repo.add_favorite("t1", "u1", "c-mid", "collection")
            repo.add_favorite("t1", "u1", "a-new", "asset")

        favorites, _ = repo.get_favorites("t1", "u1")
        assert [f.itemId for f in favorites] == ["a-new", "c-mid", "a-old"]

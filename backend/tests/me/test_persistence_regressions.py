"""Regression tests for Me persistence defects.

Each test reproduces a defect that was demonstrated against the previous code
(favourite overwrite and filtered paging, fail-open reads, bad cursors as empty
pages, unstorable floats, saved-search resurrection, unclearable preferences,
expired history, swallowed partial clears).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import mock

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from moto import mock_aws

TABLE = "test-me-persistence"
T, U = "t-1", "u-1"
PK = f"TENANT#{T}#USER#{U}"


@pytest.fixture
def repo():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        from repository import MeRepository

        yield MeRepository(TABLE)


def _rows(repo, prefix: str) -> list[dict]:
    return repo._table.query(
        KeyConditionExpression=Key("PK").eq(PK) & Key("SK").begins_with(prefix)
    )["Items"]


def _throttled(*_args, **_kwargs):
    raise ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "slow down"}},
        "Query",
    )


class TestFavorites:
    def test_two_favorites_in_the_same_millisecond_both_survive(self, repo):
        frozen = datetime(2026, 1, 1, tzinfo=UTC)
        with mock.patch("repository.datetime") as clock:
            clock.now.return_value = frozen
            repo.add_favorite(T, U, "asset-a", "asset")
            repo.add_favorite(T, U, "asset-b", "asset")
        assert sorted(r["item_id"] for r in _rows(repo, "FAV#")) == ["asset-a", "asset-b"]

    def test_type_filter_is_a_key_condition_not_a_post_limit_filter(self, repo):
        for i in range(4):
            repo.add_favorite(T, U, f"asset-{i}", "asset")
        for i in range(3):
            repo.add_favorite(T, U, f"wf-{i}", "workflow")
        page, cursor = repo.get_favorites(T, U, item_type="asset", limit=3)
        assert [f.itemType for f in page] == ["asset"] * 3
        rest, end = repo.get_favorites(T, U, item_type="asset", limit=3, cursor=cursor)
        assert len(rest) == 1 and end is None

    def test_duplicate_is_rejected_by_the_write_itself(self, repo):
        repo.add_favorite(T, U, "asset-a", "asset")
        with pytest.raises(ValueError, match="DUPLICATE_FAVORITE"):
            repo.add_favorite(T, U, "asset-a", "asset")
        assert len(_rows(repo, "FAV#")) == 1

    def test_any_favorite_can_be_removed_without_a_search(self, repo):
        for i in range(60):
            repo.add_favorite(T, U, f"asset-{i:02d}", "asset")
        with mock.patch.object(repo._table, "query", wraps=repo._table.query) as query:
            assert repo.remove_favorite(T, U, "asset-59", "asset") is True
        query.assert_not_called()
        assert repo.remove_favorite(T, U, "asset-59", "asset") is False

    def test_favorite_id_is_stable(self, repo):
        added = repo.add_favorite(T, U, "asset-a", "asset")
        (listed,), _ = repo.get_favorites(T, U)
        assert added.favoriteId == listed.favoriteId


class TestReadsFailClosed:
    def test_favorites_read_failure_is_not_an_empty_list(self, repo):
        with (
            mock.patch.object(repo._table, "query", side_effect=_throttled),
            pytest.raises(ClientError),
        ):
            repo.get_favorites(T, U)

    def test_settings_read_failure_is_not_defaults(self, repo):
        with (
            mock.patch.object(repo._table, "get_item", side_effect=_throttled),
            pytest.raises(ClientError),
        ):
            repo.get_settings(T, U)


class TestCursors:
    @pytest.mark.parametrize("cursor", ["not-base64!!", "e30=", "WzFd"])  # junk, {}, [1]
    def test_malformed_cursor_is_a_client_error(self, repo, cursor):
        from shared_utilities.exceptions import ValidationError

        with pytest.raises(ValidationError):
            repo.get_favorites(T, U, cursor=cursor)

    def test_cursor_for_another_partition_is_rejected(self, repo):
        from shared_utilities.exceptions import ValidationError

        foreign = repo._encode_cursor({"PK": "TENANT#t-2#USER#u-9", "SK": "FAV#asset#x"})
        with pytest.raises(ValidationError):
            repo.list_saved_searches(T, U, cursor=foreign)


class TestStorableInput:
    def test_float_in_filters_is_stored_as_a_decimal(self, repo):
        saved = repo.create_saved_search(T, U, name="n", query="q", filters={"ratio": 1.5})
        (row,) = _rows(repo, "SAVEDSEARCH#")
        assert row["filters"] == {"ratio": Decimal("1.5")}
        assert saved.filters == {"ratio": 1.5}

    def test_non_finite_number_is_a_client_error(self, repo):
        from shared_utilities.exceptions import ValidationError

        with pytest.raises(ValidationError):
            repo.record_search_history(T, U, query="q", filters={"x": float("nan")})

    def test_blank_saved_query_is_rejected(self):
        from pydantic import ValidationError

        from models import CreateSavedSearchRequest

        with pytest.raises(ValidationError):
            CreateSavedSearchRequest.model_validate({"name": "n", "query": "   "})


class TestSavedSearches:
    def test_listing_is_newest_first(self, repo):
        first = repo.create_saved_search(T, U, name="first", query="q")
        later = datetime.now(UTC) + timedelta(seconds=1)
        with mock.patch("repository.datetime") as clock:
            clock.now.return_value = later
            second = repo.create_saved_search(T, U, name="second", query="q")
        listed, _ = repo.list_saved_searches(T, U)
        assert [s.savedSearchId for s in listed] == [second.savedSearchId, first.savedSearchId]


class TestSearchHistory:
    def test_expired_entries_are_not_returned(self, repo):
        repo.record_search_history(T, U, query="fresh")
        stale = repo.record_search_history(T, U, query="stale")
        repo._table.update_item(
            Key={"PK": PK, "SK": f"SEARCHHIST#{stale.historyId}"},
            UpdateExpression="SET #t = :past",
            ExpressionAttributeNames={"#t": "ttl"},
            ExpressionAttributeValues={":past": 1},
        )
        entries, _ = repo.get_search_history(T, U)
        assert [e.query for e in entries] == ["fresh"]

    def test_limit_counts_returned_entries(self, repo):
        for q in ("a", "b", "c"):
            repo.record_search_history(T, U, query=q)
        page, cursor = repo.get_search_history(T, U, limit=2)
        assert len(page) == 2 and cursor is not None
        rest, _ = repo.get_search_history(T, U, limit=2, cursor=cursor)
        assert len(rest) == 1

    def test_a_failed_clear_is_reported_not_swallowed(self, repo):
        repo.record_search_history(T, U, query="a")
        with (
            mock.patch.object(repo._table, "query", side_effect=_throttled),
            pytest.raises(ClientError),
        ):
            repo.clear_search_history(T, U)


class TestRecentAssets:
    def test_retouching_a_recent_asset_skips_the_eviction_scan(self, repo):
        repo.record_recent_asset(T, U, asset_id="a-1", name="One")
        with mock.patch.object(repo, "_evict_recent_assets_beyond_cap") as evict:
            again = repo.record_recent_asset(T, U, asset_id="a-1")
            evict.assert_not_called()
            repo.record_recent_asset(T, U, asset_id="a-2")
            evict.assert_called_once()
        # The snapshot from the first touch is kept when a touch carries none.
        assert again.name == "One"


class TestFavoriteRemovalIsAtomic:
    def test_a_failed_removal_leaves_the_favorite_and_its_marker(self, repo):
        repo.add_favorite(T, U, "asset-a", "asset")
        client = repo._table.meta.client
        with (
            mock.patch.object(client, "transact_write_items", side_effect=_throttled),
            pytest.raises(ClientError),
        ):
            repo.remove_favorite(T, U, "asset-a", "asset")
        (still,), _ = repo.get_favorites(T, U)
        assert still.itemId == "asset-a"

    def test_removed_favorite_can_be_added_again(self, repo):
        repo.add_favorite(T, U, "asset-a", "asset")
        assert repo.remove_favorite(T, U, "asset-a", "asset") is True
        assert repo.get_favorites(T, U)[0] == []
        repo.add_favorite(T, U, "asset-a", "asset")
        assert len(repo.get_favorites(T, U)[0]) == 1
        assert repo.remove_favorite(T, U, "asset-a", "asset") is True
        assert repo.remove_favorite(T, U, "asset-a", "asset") is False


class TestFavoriteLookupByItem:
    """Hearts on cards ask about the items on screen, not the first page of the list."""

    def test_answers_for_items_past_the_first_page(self, repo):
        for n in range(120):
            repo.add_favorite(T, U, f"asset-{n:03d}", "asset")
        first_page, _ = repo.get_favorites(T, U, item_type="asset", limit=50)
        oldest = "asset-000"
        assert oldest not in {f.itemId for f in first_page}

        found = repo.get_favorites_for_items(T, U, "asset", [oldest, "asset-119", "asset-x"])
        assert [f.itemId for f in found] == [oldest, "asset-119"]
        assert all(f.favoriteId and f.addedAt for f in found)

    def test_is_scoped_to_type_user_and_tenant(self, repo):
        repo.add_favorite(T, U, "a-1", "asset")
        assert repo.get_favorites_for_items(T, U, "collection", ["a-1"]) == []
        assert repo.get_favorites_for_items(T, "someone-else", "asset", ["a-1"]) == []
        assert repo.get_favorites_for_items("other-tenant", U, "asset", ["a-1"]) == []

    def test_reflects_a_removal_at_once(self, repo):
        repo.add_favorite(T, U, "a-1", "asset")
        repo.remove_favorite(T, U, "a-1", "asset")
        assert repo.get_favorites_for_items(T, U, "asset", ["a-1"]) == []

    def test_matches_the_listed_favorite(self, repo):
        added = repo.add_favorite(T, U, "a-1", "asset")
        (found,) = repo.get_favorites_for_items(T, U, "asset", ["a-1", "a-1"])
        assert (found.favoriteId, found.addedAt) == (added.favoriteId, added.addedAt)

    def test_rejects_more_than_100_ids(self, repo):
        from shared_utilities.exceptions import ValidationError

        with pytest.raises(ValidationError):
            repo.get_favorites_for_items(T, U, "asset", [f"a-{n}" for n in range(101)])

    def test_unprocessed_keys_are_retried_then_fail(self, repo):
        repo.add_favorite(T, U, "a-1", "asset")
        key = {"PK": f"TENANT#{T}#USER#{U}", "SK": "FAVKEY#asset#a-1"}
        stuck = {"Responses": {}, "UnprocessedKeys": {TABLE: {"Keys": [key]}}}
        with (
            mock.patch.object(repo._dynamodb, "batch_get_item", return_value=stuck),
            mock.patch("repository.time.sleep"),
            pytest.raises(ClientError),
        ):
            repo.get_favorites_for_items(T, U, "asset", ["a-1"])

    def test_a_marker_without_the_favorites_fields_still_answers(self, repo):
        added = repo.add_favorite(T, U, "a-1", "asset")
        repo._table.update_item(
            Key={"PK": f"TENANT#{T}#USER#{U}", "SK": "FAVKEY#asset#a-1"},
            UpdateExpression="REMOVE favorite_id, added_at, item_id, item_type",
        )
        (found,) = repo.get_favorites_for_items(T, U, "asset", ["a-1"])
        assert found.itemId == "a-1"
        assert abs((found.addedAt - added.addedAt).total_seconds()) < 0.01

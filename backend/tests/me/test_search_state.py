"""Per-user search state — preferences, history and saved searches (plan C.8).

The important properties, each of which would be a silent bug:

* History is newest-first FROM THE SORT KEY (the favorites `reverse_ts` pattern),
  not from an in-memory sort. If the SK were forward-ordered, page 1 of a paginated
  read would return the OLDEST entries while looking perfectly fine.
* History rows carry a real DynamoDB `ttl`. That attribute is net-new on this
  table, so nothing else proves it is written.
* Preference updates are PARTIAL. The search page writes only `lastUsedProfileId`
  after every query; a full-document replace would silently erase the user's
  default set on another device.
* Every read and write is scoped to the caller's own partition — a guessed id from
  another user must not resolve.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import boto3
from boto3.dynamodb.conditions import Key
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE_NAME = "test-me-search-state"


def _create_table():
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


class TestSearchHistory:
    @mock_aws
    def test_two_searches_in_the_same_millisecond_are_both_kept(self):
        """The uniqueness property of the sort key.

        `reverse_ts` has millisecond resolution, and a user can trigger two
        searches inside one millisecond (autocomplete, a double-submit, or any
        programmatic caller). With the SK ending at the timestamp, both rows had
        the SAME key and the unconditional `put_item` silently overwrote the
        first — a search the user ran simply vanished from history. The other
        tests in this class sleep 2ms specifically to dodge this, which is why it
        stayed invisible.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        # Recent, not a fixed date: the read drops rows whose TTL has passed, so a fixed
        # instant turns this test red once the history retention elapses after it.
        frozen = datetime.now(UTC).replace(microsecond=123456)
        with mock.patch("me.api.repository.datetime") as clock:
            clock.now.return_value = frozen
            first = repo.record_search_history("t-1", "u-1", query="sunset")
            second = repo.record_search_history("t-1", "u-1", query="sunrise")
            # Read at the same frozen instant: the read drops rows whose 90-day
            # TTL has passed, so a read on the real clock would expire these
            # fixed-date rows once that date is 90 days behind today.
            entries, _ = repo.get_search_history("t-1", "u-1")

        # Distinct identities, written at the same instant.
        assert first.historyId != second.historyId
        assert sorted(e.query for e in entries) == ["sunrise", "sunset"]

    @mock_aws
    def test_the_sort_key_keeps_the_timestamp_first_so_ordering_survives(self):
        """Uniqueness must not cost ordering.

        The tie-breaker is APPENDED, so the fixed-width reverse timestamp still
        leads the key and DynamoDB keeps returning newest-first from the index.
        A key like `SEARCHHIST#{uuid}#{ts}` would be unique and useless.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _repo()
        entry = repo.record_search_history("t-1", "u-1", query="ordered")

        items = table.query(KeyConditionExpression=Key("PK").eq("TENANT#t-1#USER#u-1"))["Items"]
        row = next(i for i in items if i["SK"].startswith("SEARCHHIST#"))
        prefix, history_id = row["SK"].split("#")
        reverse_ts, _uuid = history_id.split("_")
        assert prefix == "SEARCHHIST"
        assert reverse_ts.isdigit() and len(reverse_ts) == 13
        # The id IS the sort-key suffix, so one entry is a single key operation.
        assert history_id == entry.historyId

    @mock_aws
    def test_a_same_millisecond_entry_is_still_individually_deletable(self):
        """Delete resolves by `history_id`, so the new key shape must not break it."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        frozen = datetime.now(UTC).replace(microsecond=500000)
        with mock.patch("me.api.repository.datetime") as clock:
            clock.now.return_value = frozen
            keep = repo.record_search_history("t-1", "u-1", query="keep")
            drop = repo.record_search_history("t-1", "u-1", query="drop")
            # Delete and read at the frozen instant too, so the TTL filter on the
            # read never expires these fixed-date rows (see the test above).
            assert repo.delete_search_history_entry("t-1", "u-1", drop.historyId) is True
            entries, _ = repo.get_search_history("t-1", "u-1")

        assert [e.query for e in entries] == ["keep"]
        assert entries[0].historyId == keep.historyId

    @mock_aws
    def test_history_is_newest_first_from_the_sort_key(self):
        """Reads rely on SK ordering, so a forward-ordered key would silently
        return the oldest entries on page 1."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()

        for q in ("first", "second", "third"):
            repo.record_search_history("t-1", "u-1", query=q)
            time.sleep(0.002)  # distinct millisecond → distinct reverse_ts

        entries, _ = repo.get_search_history("t-1", "u-1")
        assert [e.query for e in entries] == ["third", "second", "first"]

    @mock_aws
    def test_a_history_row_carries_a_real_ttl(self):
        """`ttl` is net-new on this table — nothing else proves it is written."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _repo()
        repo.record_search_history("t-1", "u-1", query="expiring")

        items = table.query(KeyConditionExpression=Key("PK").eq("TENANT#t-1#USER#u-1"))["Items"]
        row = next(i for i in items if i["SK"].startswith("SEARCHHIST#"))
        assert "ttl" in row
        # Epoch SECONDS, in the future — milliseconds would expire the row
        # immediately (the value would be ~1970 in seconds terms).
        assert int(row["ttl"]) > int(time.time())

    @mock_aws
    def test_the_same_query_twice_is_two_entries(self):
        """A search is an event, not an entity — there is nothing to upsert."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        repo.record_search_history("t-1", "u-1", query="sunset")
        time.sleep(0.002)
        repo.record_search_history("t-1", "u-1", query="sunset")
        entries, _ = repo.get_search_history("t-1", "u-1")
        assert len(entries) == 2

    @mock_aws
    def test_an_entry_round_trips_its_profile_filters_and_count(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        repo.record_search_history(
            "t-1",
            "u-1",
            query="sunset",
            profile_id="system-asset-keyword",
            result_count=5,
            filters={"values": {"asset.assetType": ["image"]}},
        )
        entry = repo.get_search_history("t-1", "u-1")[0][0]
        assert entry.profileId == "system-asset-keyword"
        assert entry.resultCount == 5
        assert entry.filters == {"values": {"asset.assetType": ["image"]}}

    @mock_aws
    def test_delete_one_entry_by_id(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        keep = repo.record_search_history("t-1", "u-1", query="keep")
        time.sleep(0.002)
        drop = repo.record_search_history("t-1", "u-1", query="drop")

        assert repo.delete_search_history_entry("t-1", "u-1", drop.historyId) is True
        remaining = [e.query for e in repo.get_search_history("t-1", "u-1")[0]]
        assert remaining == ["keep"]
        assert keep.historyId  # unaffected

    @mock_aws
    def test_delete_an_entry_that_is_not_the_newest_row(self):
        """`Limit` bounds the rows READ, and `FilterExpression`
        is applied afterwards.

        The delete looked up the row with `Limit=1` plus a filter on `history_id`, so
        it read only the single newest `SEARCHHIST#` row and tested the id against
        that one row. Every entry except the most recent reported "not found", and the
        route answered 404 for an entry the user was looking at on screen.

        The pre-existing coverage deleted the entry recorded LAST — which, under the
        reverse-timestamp SK, is the first row read. That is why the defect was
        invisible: the one case that worked was the one under test. This deletes the
        OLDEST of three, and also the middle one, so no single-row read can satisfy it.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        oldest = repo.record_search_history("t-1", "u-1", query="oldest")
        time.sleep(0.002)
        middle = repo.record_search_history("t-1", "u-1", query="middle")
        time.sleep(0.002)
        repo.record_search_history("t-1", "u-1", query="newest")

        assert repo.delete_search_history_entry("t-1", "u-1", oldest.historyId) is True
        assert [e.query for e in repo.get_search_history("t-1", "u-1")[0]] == [
            "newest",
            "middle",
        ]

        assert repo.delete_search_history_entry("t-1", "u-1", middle.historyId) is True
        assert [e.query for e in repo.get_search_history("t-1", "u-1")[0]] == ["newest"]

    @mock_aws
    def test_delete_is_one_key_operation_even_for_the_oldest_entry(self):
        """Delete addresses the entry by key; it never pages through history.

        The old shape kept the id outside the sort key, so deleting the oldest entry
        meant reading every newer one first (and a Limit=1 version of that answered
        404 for anything but the newest).
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        target = repo.record_search_history("t-1", "u-1", query="oldest")
        time.sleep(0.002)
        repo.record_search_history("t-1", "u-1", query="middle")
        time.sleep(0.002)
        repo.record_search_history("t-1", "u-1", query="newest")

        with mock.patch.object(repo._table, "query", wraps=repo._table.query) as query:
            assert repo.delete_search_history_entry("t-1", "u-1", target.historyId) is True
        query.assert_not_called()

        assert [e.query for e in repo.get_search_history("t-1", "u-1")[0]] == [
            "newest",
            "middle",
        ]

    @mock_aws
    def test_deleting_an_unknown_entry_reports_false(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        assert _repo().delete_search_history_entry("t-1", "u-1", "no-such-id") is False

    @mock_aws
    def test_one_user_cannot_delete_anothers_entry(self):
        """The key includes the caller's partition, so another user's id does not resolve."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        theirs = repo.record_search_history("t-1", "u-2", query="theirs")

        assert repo.delete_search_history_entry("t-1", "u-1", theirs.historyId) is False
        assert len(repo.get_search_history("t-1", "u-2")[0]) == 1

    @mock_aws
    def test_clear_removes_only_the_callers_history(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        repo.record_search_history("t-1", "u-1", query="mine")
        repo.record_search_history("t-1", "u-2", query="theirs")

        assert repo.clear_search_history("t-1", "u-1") == 1
        assert repo.get_search_history("t-1", "u-1")[0] == []
        assert len(repo.get_search_history("t-1", "u-2")[0]) == 1

    @mock_aws
    def test_clearing_history_leaves_saved_searches_and_favorites_intact(self):
        """`SEARCHHIST#` is a prefix scan — a too-broad one would wipe the
        user's whole partition."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        repo.add_favorite("t-1", "u-1", item_id="a-1", item_type="asset")
        repo.create_saved_search("t-1", "u-1", name="Keep me", query="q")
        repo.record_search_history("t-1", "u-1", query="transient")

        repo.clear_search_history("t-1", "u-1")

        assert len(repo.get_favorites("t-1", "u-1")[0]) == 1
        assert len(repo.list_saved_searches("t-1", "u-1")[0]) == 1


class TestSavedSearches:
    @mock_aws
    def test_deleting_an_unknown_id_reports_absence(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        assert _repo().delete_saved_search("t-1", "u-1", "nope") is False

    @mock_aws
    def test_create_list_round_trip(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        created = repo.create_saved_search(
            "t-1",
            "u-1",
            name="Sunsets",
            query="sunset",
            profile_id="system-asset-keyword",
            filters={"values": {"asset.assetType": ["image"]}},
        )
        assert created.name == "Sunsets"

        (fetched,) = repo.list_saved_searches("t-1", "u-1")[0]
        assert fetched.savedSearchId == created.savedSearchId
        assert fetched.query == "sunset"
        assert fetched.filters == {"values": {"asset.assetType": ["image"]}}

    @mock_aws
    def test_one_user_cannot_read_or_delete_anothers_saved_search(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        theirs = repo.create_saved_search("t-1", "u-2", name="Theirs", query="q")

        assert repo.list_saved_searches("t-1", "u-1")[0] == []
        assert repo.delete_saved_search("t-1", "u-1", theirs.savedSearchId) is False
        assert len(repo.list_saved_searches("t-1", "u-2")[0]) == 1

    @mock_aws
    def test_delete_removes_it(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _repo()
        created = repo.create_saved_search("t-1", "u-1", name="Temp", query="q")
        assert repo.delete_saved_search("t-1", "u-1", created.savedSearchId) is True
        assert repo.list_saved_searches("t-1", "u-1")[0] == []

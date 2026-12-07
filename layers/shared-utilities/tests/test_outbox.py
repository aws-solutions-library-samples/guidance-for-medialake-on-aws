"""Transactional outbox (shared_utilities.outbox).

What the tests pin:

* the outbox row is written in the SAME transaction as the domain change: if the
  change is refused, no event is recorded;
* a committed event whose publish fails keeps its row, and the sweeper publishes it
  later with the SAME ``event_id`` (so EventsV2 deduplicates a repeat);
* accepted events' rows are deleted; rows are never deleted unpublished;
* a row that keeps failing is counted as stuck, not dropped;
* one aggregate's events share a shard and are swept oldest first.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import boto3
import pytest
import shared_utilities.outbox as outbox
from botocore.exceptions import ClientError
from moto import mock_aws
from shared_utilities.request_context import clear_request_context

OUTBOX = "test-outbox"
DOMAIN = "test-domain"


@dataclass
class AssetMovedToTrash:
    asset_id: str
    tenant_id: str = "t-1"
    rev: int = 1
    source: str = "media-lake.assets"
    detail_type: str = "AssetMovedToTrash"


@pytest.fixture
def tables():
    clear_request_context()
    outbox._table_resource.clear()
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        for name in (OUTBOX, DOMAIN):
            ddb.create_table(
                TableName=name,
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
        yield ddb
    outbox._table_resource.clear()


def _rows(ddb) -> list[dict]:
    return ddb.scan(TableName=OUTBOX)["Items"]


def _commit(ddb, entry, *, condition_ok=True):
    """A domain write plus its outbox row, in one transaction."""
    ddb.transact_write_items(
        TransactItems=[
            {
                "Put": {
                    "TableName": DOMAIN,
                    "Item": {"PK": {"S": "A"}, "SK": {"S": "CORE"}},
                    "ConditionExpression": (
                        "attribute_not_exists(PK)" if condition_ok else "attribute_exists(PK)"
                    ),
                }
            },
            entry.transact_put(OUTBOX),
        ]
    )


def test_a_refused_change_records_no_event(tables):
    entry = outbox.entry_for(AssetMovedToTrash(asset_id="a-1"))
    with pytest.raises(ClientError):
        _commit(tables, entry, condition_ok=False)
    assert _rows(tables) == []


def test_an_accepted_publish_clears_the_row(tables):
    entry = outbox.entry_for(AssetMovedToTrash(asset_id="a-1"))
    _commit(tables, entry)
    assert len(_rows(tables)) == 1
    with patch.object(outbox, "publish_prepared", return_value=[True]) as publish:
        left = outbox.publish_and_clear([entry], table_name=OUTBOX)
    assert left == 0
    assert _rows(tables) == []
    sent = publish.call_args.args[0][0]
    assert sent.event_id == entry.event.event_id
    detail = json.loads(sent.detail_json)
    assert detail["asset_id"] == "a-1" and detail["event_id"] == entry.event.event_id


def test_a_failed_publish_keeps_the_row_and_never_raises(tables):
    entry = outbox.entry_for(AssetMovedToTrash(asset_id="a-1"))
    _commit(tables, entry)
    with patch.object(outbox, "publish_prepared", side_effect=RuntimeError("bus down")):
        assert outbox.publish_and_clear([entry], table_name=OUTBOX) == 1
    with patch.object(outbox, "publish_prepared", return_value=[False]):
        assert outbox.publish_and_clear([entry], table_name=OUTBOX) == 1
    assert len(_rows(tables)) == 1


def test_the_sweeper_republishes_the_same_event_once_it_is_old_enough(tables):
    then = datetime.now(UTC) - timedelta(minutes=5)
    entry = outbox.entry_for(AssetMovedToTrash(asset_id="a-1"), at=then)
    _commit(tables, entry)
    young = outbox.entry_for(AssetMovedToTrash(asset_id="a-2"))
    tables.put_item(
        TableName=OUTBOX, Item=young.transact_put(OUTBOX)["Put"]["Item"]
    )  # written just now: its writer may still be publishing it

    with patch.object(outbox, "publish_prepared", side_effect=lambda evs: [True] * len(evs)) as p:
        result = outbox.sweep(table_name=OUTBOX)

    assert (result.published, result.failed, result.errors) == (1, 0, [])
    swept = [e for call in p.call_args_list for e in call.args[0]]
    assert [e.event_id for e in swept] == [entry.event.event_id]  # same identity: dedup
    assert [r["event_id"]["S"] for r in _rows(tables)] == [young.event.event_id]


def test_a_row_that_keeps_failing_is_counted_and_kept(tables):
    then = datetime.now(UTC) - timedelta(hours=1)
    entry = outbox.entry_for(AssetMovedToTrash(asset_id="a-1"), at=then)
    _commit(tables, entry)
    with patch.object(outbox, "publish_prepared", side_effect=lambda evs: [False] * len(evs)):
        for _ in range(outbox.STUCK_ATTEMPTS):
            result = outbox.sweep(table_name=OUTBOX)
    assert result.failed == 1 and result.stuck == 1
    assert result.oldest_pending_seconds >= 3600
    (row,) = _rows(tables)
    assert int(row["attempts"]["N"]) == outbox.STUCK_ATTEMPTS


def test_one_aggregates_events_share_a_shard_and_sweep_oldest_first(tables):
    base = datetime.now(UTC) - timedelta(minutes=10)
    first = outbox.entry_for(AssetMovedToTrash(asset_id="a-1", rev=1), at=base)
    second = outbox.entry_for(
        AssetMovedToTrash(asset_id="a-1", rev=2), at=base + timedelta(seconds=1)
    )
    assert first.pk == second.pk
    for entry in (second, first):  # written out of order
        tables.put_item(TableName=OUTBOX, Item=entry.transact_put(OUTBOX)["Put"]["Item"])
    with patch.object(outbox, "publish_prepared", side_effect=lambda evs: [True] * len(evs)) as p:
        outbox.sweep(table_name=OUTBOX)
    swept = [json.loads(e.detail_json)["rev"] for call in p.call_args_list for e in call.args[0]]
    assert swept == [1, 2]


def test_no_table_configured_is_reported_not_raised(monkeypatch):
    monkeypatch.delenv(outbox.OUTBOX_TABLE_ENV, raising=False)
    assert outbox.sweep().errors == ["no outbox table configured"]


def test_the_writer_and_the_sweeper_send_one_deduplication_id(tables, monkeypatch):
    """End to end through the EventsV2 transport: the copy the writer sent and the copy
    the sweeper sends later are one event to the bus."""
    from unittest.mock import MagicMock

    import shared_utilities.events as events_mod

    v2 = MagicMock()
    v2.put_events.return_value = {
        "FailedEntryCount": 0,
        "Entries": [{"EventId": "e", "SuccessCode": "PUBLISHED"}],
    }
    monkeypatch.setattr(events_mod, "_events_v2_client", v2)
    monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
    monkeypatch.setenv(
        "EVENT_BUS_ARN",
        "arn:aws:events:us-east-1:123456789012:event-busv2/ml-dev-events/abcdefghijklmnopqrstuvwxy",
    )
    entry = outbox.entry_for(
        AssetMovedToTrash(asset_id="a-1"), at=datetime.now(UTC) - timedelta(minutes=2)
    )
    _commit(tables, entry)
    # The writer's publish reached the bus but its row delete was lost.
    with patch.object(outbox, "_delete", return_value=False):
        outbox.publish_and_clear([entry], table_name=OUTBOX)
    outbox.sweep(table_name=OUTBOX)

    sent = [c.kwargs["Entries"][0] for c in v2.put_events.call_args_list]
    assert len(sent) == 2
    assert sent[0]["SystemMetadata"] == sent[1]["SystemMetadata"]
    assert json.loads(sent[0]["Detail"]) == json.loads(sent[1]["Detail"])
    assert _rows(tables) == []

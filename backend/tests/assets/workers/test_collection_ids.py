"""The asset's local copy of its collections: the consumer, the row, and the documents.

The repository runs on moto so the conditional write is the real one. The indexers are
exercised through their document builders, which is where ``collection_ids`` is produced.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
from moto import mock_aws

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

TABLE = "test-assets-collection-ids"
TENANT = "t-1"
ASSET = "ast-1"


def _create_table(ddb):
    ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    with mock_aws():
        _create_table(boto3.resource("dynamodb", region_name="us-east-1"))
        import infra.repositories as repo_mod

        repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        repository = AssetRepository(TABLE)
        repository.put_meta_core(
            TENANT, ASSET, {"asset_id": ASSET, "title": "A", "status": "active", "rev": 1}
        )
        yield repository


def _items(repo) -> dict:
    return (repo.find_meta_core(TENANT, ASSET) or {}).get("collection_items") or {}


def _entry(collection="col-1", version=1, present=True):
    return {"c": collection, "v": version, "p": present}


class TestTheRowKeepsTheNewestVersionPerItem:
    def test_the_first_event_creates_the_map_and_the_entry(self, repo):
        assert repo.apply_collection_item(TENANT, ASSET, "col-1|ASSET#ast-1", _entry()) is True
        assert _items(repo)["col-1|ASSET#ast-1"] == {"c": "col-1", "v": 1, "p": True}

    def test_a_newer_version_replaces_the_entry(self, repo):
        key = "col-1|ASSET#ast-1"
        repo.apply_collection_item(TENANT, ASSET, key, _entry(version=1))
        assert repo.apply_collection_item(TENANT, ASSET, key, _entry(version=2, present=False))
        assert _items(repo)[key] == {"c": "col-1", "v": 2, "p": False}

    def test_a_redelivered_event_changes_nothing(self, repo):
        key = "col-1|ASSET#ast-1"
        repo.apply_collection_item(TENANT, ASSET, key, _entry(version=2))
        assert repo.apply_collection_item(TENANT, ASSET, key, _entry(version=2)) is False
        assert _items(repo)[key]["v"] == 2

    def test_an_older_added_cannot_undo_a_newer_removal(self, repo):
        key = "col-1|ASSET#ast-1"
        repo.apply_collection_item(TENANT, ASSET, key, _entry(version=5, present=False))
        assert repo.apply_collection_item(TENANT, ASSET, key, _entry(version=4)) is False
        assert _items(repo)[key] == {"c": "col-1", "v": 5, "p": False}

    def test_items_of_one_asset_are_independent(self, repo):
        repo.apply_collection_item(TENANT, ASSET, "col-1|ASSET#ast-1", _entry(version=3))
        repo.apply_collection_item(TENANT, ASSET, "col-1|SEGMENT#ast-1#0-5", _entry(version=1))
        repo.apply_collection_item(TENANT, ASSET, "col-2|ASSET#ast-1", _entry("col-2", 1))
        assert set(_items(repo)) == {
            "col-1|ASSET#ast-1",
            "col-1|SEGMENT#ast-1#0-5",
            "col-2|ASSET#ast-1",
        }

    def test_a_missing_asset_is_not_created(self, repo):
        assert repo.apply_collection_item(TENANT, "gone", "col-1|ASSET#gone", _entry()) is False
        assert repo.find_meta_core(TENANT, "gone") is None

    def test_the_other_core_attributes_are_untouched(self, repo):
        repo.apply_collection_item(TENANT, ASSET, "col-1|ASSET#ast-1", _entry())
        core = repo.find_meta_core(TENANT, ASSET)
        assert core["title"] == "A" and core["rev"] == 1


def _record(detail_type, detail, message_id="m1"):
    body = {"source": "media-lake.collections", "detail-type": detail_type, "detail": detail}
    return {"messageId": message_id, "body": json.dumps(body)}


def _detail(**over):
    detail = {
        "event_id": "evt-1",
        "tenant_id": TENANT,
        "collection_id": "col-1",
        "ref": {"kind": "asset", "assetId": ASSET},
        "ref_key": f"ASSET#{ASSET}",
        "kind": "asset",
        "asset_id": ASSET,
        "itemVersion": 1,
    }
    detail.update(over)
    return detail


@pytest.fixture
def worker(repo, monkeypatch):
    monkeypatch.setenv("INDEX_QUEUE_URL", "https://sqs.example/index")
    from workers.collection_ids import handler

    sqs = MagicMock()
    with patch.object(handler, "_repository", repo), patch.object(handler, "_sqs", sqs):
        yield handler, sqs


def _process(handler, records):
    from aws_lambda_powertools.utilities.batch import process_partial_response

    return process_partial_response(
        event={"Records": list(records)},
        record_handler=handler.record_handler,
        processor=handler.processor,
        context=MagicMock(),
    )


class TestTheConsumer:
    def test_an_added_event_updates_the_row_and_requests_a_rebuild(self, worker, repo):
        handler, sqs = worker
        result = _process(handler, [_record("CollectionItemAdded", _detail())])
        assert result == {"batchItemFailures": []}
        assert _items(repo)[f"col-1|ASSET#{ASSET}"]["p"] is True
        sent = sqs.send_message.call_args.kwargs
        assert sent["QueueUrl"] == "https://sqs.example/index"
        envelope = json.loads(sent["MessageBody"])
        assert envelope["detail-type"] == "CollectionIdsChanged"
        assert envelope["detail"] == {"tenant_id": TENANT, "asset_id": ASSET}
        assert envelope["id"]

    def test_a_removed_event_marks_the_item_absent(self, worker, repo):
        handler, _sqs = worker
        _process(handler, [_record("CollectionItemAdded", _detail(itemVersion=1))])
        _process(handler, [_record("CollectionItemRemoved", _detail(itemVersion=2))])
        assert _items(repo)[f"col-1|ASSET#{ASSET}"] == {"c": "col-1", "v": 2, "p": False}

    def test_a_segment_item_rebuilds_the_owning_asset(self, worker, repo):
        handler, sqs = worker
        detail = _detail(
            kind="asset_segment",
            ref={"kind": "asset_segment", "assetId": ASSET},
            ref_key=f"SEGMENT#{ASSET}#0-5000",
        )
        _process(handler, [_record("CollectionItemAdded", detail)])
        assert f"col-1|SEGMENT#{ASSET}#0-5000" in _items(repo)
        assert (
            json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["detail"]["asset_id"]
            == ASSET
        )

    def test_an_entity_item_is_ignored(self, worker, repo):
        handler, sqs = worker
        detail = _detail(
            kind="entity", ref={"kind": "entity", "entityId": "e1"}, ref_key="ENTITY#e1"
        )
        del detail["asset_id"]
        _process(handler, [_record("CollectionItemAdded", detail)])
        sqs.send_message.assert_not_called()
        assert _items(repo) == {}

    def test_a_late_older_event_leaves_the_newer_state(self, worker, repo):
        handler, _sqs = worker
        _process(handler, [_record("CollectionItemRemoved", _detail(itemVersion=4))])
        _process(handler, [_record("CollectionItemAdded", _detail(itemVersion=3))])
        assert _items(repo)[f"col-1|ASSET#{ASSET}"] == {"c": "col-1", "v": 4, "p": False}

    def test_a_redelivery_still_requests_the_rebuild(self, worker):
        handler, sqs = worker
        record = _record("CollectionItemAdded", _detail())
        _process(handler, [record])
        _process(handler, [record])
        assert sqs.send_message.call_count == 2

    def test_a_failed_rebuild_request_fails_the_record_for_redelivery(self, worker):
        handler, sqs = worker
        sqs.send_message.side_effect = RuntimeError("throttled")
        with pytest.raises(BatchProcessingError):
            _process(handler, [_record("CollectionItemAdded", _detail(), message_id="m9")])

    def test_a_malformed_event_fails_the_record(self, worker):
        handler, _sqs = worker
        detail = _detail()
        del detail["itemVersion"]
        with pytest.raises(BatchProcessingError):
            _process(handler, [_record("CollectionItemAdded", detail, message_id="m2")])


class TestTheDocumentsCarryCollectionIds:
    def _tree(self, **over):
        tree = {"tenant_id": TENANT, "asset_id": ASSET, "projects": ["p1"]}
        tree.update(over)
        return tree

    def test_the_asset_document_lists_collections_with_a_present_item(self):
        from workers.index_assets.logic import _build_index_document

        items = {
            "col-b|ASSET#ast-1": {"c": "col-b", "v": 1, "p": True},
            "col-a|SEGMENT#ast-1#0-5": {"c": "col-a", "v": 2, "p": True},
            "col-c|ASSET#ast-1": {"c": "col-c", "v": 3, "p": False},
        }
        doc = _build_index_document(self._tree(collection_items=items))
        assert doc["collection_ids"] == ["col-a", "col-b"]

    def test_an_asset_in_no_collection_has_an_empty_list(self):
        from workers.index_assets.logic import _build_index_document

        assert _build_index_document(self._tree())["collection_ids"] == []

    def test_the_access_envelope_no_longer_carries_collection_ids(self):
        from workers.index_assets.logic import _build_index_document

        items = {"col-a|ASSET#ast-1": {"c": "col-a", "v": 1, "p": True}}
        doc = _build_index_document(self._tree(collection_items=items))
        assert "collection_ids" not in doc["access"]
        assert "collections" not in doc

    def test_the_legacy_free_string_list_is_ignored(self):
        from workers.index_assets.logic import _build_index_document

        doc = _build_index_document(self._tree(collections=["legacy"]))
        assert doc["collection_ids"] == []

    def test_the_segment_facets_carry_the_owning_assets_collections(self):
        from workers.index_segments import logic

        core = {
            "asset_type": "video",
            "status": "active",
            "title": "A",
            "collection_items": {"col-a|ASSET#ast-1": {"c": "col-a", "v": 1, "p": True}},
        }
        repo = MagicMock()
        repo.find_meta_core.return_value = core
        with (
            patch.object(logic, "_repository", repo),
            patch.object(logic, "_current_doc_seq", return_value=1),
        ):
            facets, access = logic._asset_facets_and_access(TENANT, ASSET)
        assert facets["collection_ids"] == ["col-a"]
        assert "collection_ids" not in access

    def test_a_change_of_membership_re_indexes_the_segments(self):
        from workers.index_segments.logic import _DENORMALISED_CORE_ATTRIBUTES

        assert "collection_items" in _DENORMALISED_CORE_ATTRIBUTES
        assert "collections" not in _DENORMALISED_CORE_ATTRIBUTES


_FIXTURES = Path(__file__).resolve().parents[4] / "contracts" / "events" / "fixtures"


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text())


class TestTheGoldenFixtures:
    """The contract's own fixtures are the events the consumer receives."""

    def test_the_fixture_is_ours(self):
        from shared_utilities.collection_membership import ASSET_KINDS, parse_change

        event = _fixture("collection-item-added.valid.json")
        change = parse_change(event["detail-type"], event["detail"], kinds=ASSET_KINDS)
        assert change is not None

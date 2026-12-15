"""The entity's local copy of its collections: the consumer, the row, and the document."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
from moto import mock_aws

from tests._support.entity_tables import create_entity_tables

TENANT = "t-1"
ENTITY = "ent-1"


@pytest.fixture()
def repo(monkeypatch):
    from infra import entity_writes, repositories

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(repositories, "_dynamodb_client", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        create_entity_tables(monkeypatch)
        from shared_utilities import entity_keys as ek

        repositories._table().put_item(
            Item={
                "PK": ek.entity_pk(TENANT, ENTITY),
                "SK": ek.CORE,
                "tenant_id": TENANT,
                "entity_id": ENTITY,
                "name": "Ada",
                "status": "active",
            }
        )
        yield repositories.EntityRepository()


def _entry(collection="col-1", version=1, present=True):
    return {"c": collection, "v": version, "p": present}


class TestTheRowKeepsTheNewestVersionPerItem:
    def test_the_first_event_creates_the_row(self, repo):
        assert repo.apply_collection_item(TENANT, ENTITY, "col-1|ENTITY#ent-1", _entry()) is True
        assert repo.collection_ids(TENANT, ENTITY) == ["col-1"]

    def test_a_removal_drops_the_collection(self, repo):
        key = "col-1|ENTITY#ent-1"
        repo.apply_collection_item(TENANT, ENTITY, key, _entry(version=1))
        assert repo.apply_collection_item(TENANT, ENTITY, key, _entry(version=2, present=False))
        assert repo.collection_ids(TENANT, ENTITY) == []

    def test_a_redelivered_event_changes_nothing(self, repo):
        key = "col-1|ENTITY#ent-1"
        repo.apply_collection_item(TENANT, ENTITY, key, _entry(version=2))
        assert repo.apply_collection_item(TENANT, ENTITY, key, _entry(version=2)) is False

    def test_an_older_added_cannot_undo_a_newer_removal(self, repo):
        key = "col-1|ENTITY#ent-1"
        repo.apply_collection_item(TENANT, ENTITY, key, _entry(version=5, present=False))
        assert repo.apply_collection_item(TENANT, ENTITY, key, _entry(version=4)) is False
        assert repo.collection_ids(TENANT, ENTITY) == []

    def test_collections_are_sorted_and_distinct(self, repo):
        repo.apply_collection_item(TENANT, ENTITY, "col-b|ENTITY#ent-1", _entry("col-b"))
        repo.apply_collection_item(TENANT, ENTITY, "col-a|ENTITY#ent-1", _entry("col-a"))
        assert repo.collection_ids(TENANT, ENTITY) == ["col-a", "col-b"]

    def test_an_entity_with_no_row_is_in_no_collection(self, repo):
        assert repo.collection_ids(TENANT, "other") == []

    def test_a_missing_entity_gets_no_row(self, repo):
        assert repo.apply_collection_item(TENANT, "gone", "col-1|ENTITY#gone", _entry()) is False
        assert repo.collection_ids(TENANT, "gone") == []

    def test_the_core_row_is_untouched(self, repo):
        from shared_utilities import entity_keys as ek

        before = repo.get(TENANT, ENTITY, with_metadata=False)
        repo.apply_collection_item(TENANT, ENTITY, "col-1|ENTITY#ent-1", _entry())
        assert repo.get(TENANT, ENTITY, with_metadata=False) == before
        assert ek.COLLECTIONS not in before

    def test_the_membership_row_is_in_the_partition_the_purge_clears(self, repo):
        from shared_utilities import entity_keys as ek

        repo.apply_collection_item(TENANT, ENTITY, "col-1|ENTITY#ent-1", _entry())
        sks = {k["SK"] for k in repo.partition_page(TENANT, ENTITY)}
        assert ek.COLLECTIONS in sks


def _record(detail_type, detail, message_id="m1"):
    body = {"source": "media-lake.collections", "detail-type": detail_type, "detail": detail}
    return {"messageId": message_id, "body": json.dumps(body)}


def _detail(**over):
    detail = {
        "event_id": "evt-1",
        "tenant_id": TENANT,
        "collection_id": "col-1",
        "ref": {"kind": "entity", "entityId": ENTITY},
        "ref_key": f"ENTITY#{ENTITY}",
        "kind": "entity",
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
        assert repo.collection_ids(TENANT, ENTITY) == ["col-1"]
        sent = sqs.send_message.call_args.kwargs
        assert sent["QueueUrl"] == "https://sqs.example/index"
        envelope = json.loads(sent["MessageBody"])
        assert envelope["detail-type"] == "CollectionIdsChanged"
        assert envelope["detail"] == {"tenant_id": TENANT, "entity_id": ENTITY}

    def test_a_removed_event_drops_the_collection(self, worker, repo):
        handler, _sqs = worker
        _process(handler, [_record("CollectionItemAdded", _detail(itemVersion=1))])
        _process(handler, [_record("CollectionItemRemoved", _detail(itemVersion=2))])
        assert repo.collection_ids(TENANT, ENTITY) == []

    def test_an_asset_item_is_ignored(self, worker, repo):
        handler, sqs = worker
        detail = _detail(
            kind="asset",
            ref={"kind": "asset", "assetId": "a1"},
            ref_key="ASSET#a1",
            asset_id="a1",
        )
        _process(handler, [_record("CollectionItemAdded", detail)])
        sqs.send_message.assert_not_called()
        assert repo.collection_ids(TENANT, ENTITY) == []

    def test_a_late_older_event_leaves_the_newer_state(self, worker, repo):
        handler, _sqs = worker
        _process(handler, [_record("CollectionItemRemoved", _detail(itemVersion=4))])
        _process(handler, [_record("CollectionItemAdded", _detail(itemVersion=3))])
        assert repo.collection_ids(TENANT, ENTITY) == []

    def test_a_failed_rebuild_request_fails_the_record_for_redelivery(self, worker):
        handler, sqs = worker
        sqs.send_message.side_effect = RuntimeError("throttled")
        with pytest.raises(BatchProcessingError):
            _process(handler, [_record("CollectionItemAdded", _detail(), message_id="m9")])


class TestTheDocumentCarriesCollectionIds:
    def test_the_live_document_lists_the_collections(self):
        from workers.index_entities import logic

        doc = logic._build_doc({"entity_id": ENTITY, "tenant_id": TENANT}, ["col-a", "col-b"])
        assert doc["collection_ids"] == ["col-a", "col-b"]

    def test_the_default_is_no_collections(self):
        from workers.index_entities import logic

        assert logic._build_doc({"entity_id": ENTITY, "tenant_id": TENANT})["collection_ids"] == []

    def test_a_reindex_reads_the_local_copy_for_a_live_entity(self):
        from workers.index_entities import logic

        repo = MagicMock()
        repo.next_doc_seq.return_value = 3
        repo.get.return_value = {
            "entity_id": ENTITY,
            "tenant_id": TENANT,
            "name": "Ada",
            "status": "active",
        }
        repo.collection_ids.return_value = ["col-a"]
        with (
            patch.object(logic, "_repository", repo),
            patch.object(logic, "_index_document") as index,
            patch.object(logic, "_metadata_field_rows", return_value=[]),
            patch.object(logic, "_thumbnail_field_for", return_value=None),
        ):
            logic.process_event("evt", TENANT, "CollectionIdsChanged", {"entity_id": ENTITY})
        repo.collection_ids.assert_called_once_with(TENANT, ENTITY)
        assert index.call_args.args[2]["collection_ids"] == ["col-a"]


_FIXTURES = Path(__file__).resolve().parents[4] / "contracts" / "events" / "fixtures"


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text())


class TestTheGoldenFixtures:
    """The contract's own fixtures are the events the consumer receives."""

    def test_the_fixture_is_ours(self):
        from shared_utilities.collection_membership import ENTITY_KINDS, parse_change

        event = _fixture("collection-item-removed.valid.json")
        change = parse_change(event["detail-type"], event["detail"], kinds=ENTITY_KINDS)
        assert change is not None

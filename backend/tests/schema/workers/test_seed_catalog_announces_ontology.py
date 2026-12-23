"""The catalog seeder writes and announces the ontology half of every block.

The Entity Service builds its `ENTITYTYPE#` / `RELTYPE#` catalogs from
`BlockVersionPublished` alone. So for `entity.person` and the relationship types to exist on
a fresh account, the seeder has to (a) store the block's scope, display name and
presentation and the version's relationship contract and key policy, and (b) put the same
fields on the announcement the publish route sends. A seeded field reference that resolves
to no stored field is a hard failure: the alternative was a published major with fewer fields
than the catalog declares and no error anywhere.

"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.catalog import ONTOLOGY_BLOCK_IDS, SYSTEM_BLOCKS, block_by_namespace
from domain.vocabulary import Scope
from infra.constants import SYSTEM_TENANT_ID
from workers.seed_catalog.handler import seed

from .test_seed_catalog import _FakeDynamo, _FakeTable


@pytest.fixture
def repository():
    from infra.record_repository import RecordRepository

    return RecordRepository(table_name="fake", dynamodb_resource=_FakeDynamo(_FakeTable()))


def _announcements(repository) -> dict[str, object]:
    with patch("workers.seed_catalog.handler.record_event") as emit:
        summary = seed(repository)
    assert summary["blocks"]["announce_failures"] == 0
    return {call.args[0].namespace: call.args[0] for call in emit.call_args_list}


class TestTheStoredRecordsCarryTheOntologyHalf:
    def test_an_entity_block_stores_scope_label_and_presentation(self, repository):
        _announcements(repository)
        catalog = block_by_namespace("entity.person")
        stored = repository.get_block(SYSTEM_TENANT_ID, catalog.block_id)
        assert stored.scope is Scope.ENTITY
        assert stored.display_name == "Person"
        assert stored.presentation.plural_display_name == "People"
        assert stored.presentation.derived_pointers()["title_field"] == "name"
        version = repository.get_block_version(SYSTEM_TENANT_ID, catalog.block_id, 1)
        assert list(version.key_policy) == ["slug", "name"]
        assert version.content_hash
        required = {ref.name for ref in version.fields if ref.required}
        assert required == {"name", "identityKind"}

    def test_a_relationship_block_stores_its_contract(self, repository):
        _announcements(repository)
        catalog = block_by_namespace("relationship.part-of")
        stored = repository.get_block(SYSTEM_TENANT_ID, catalog.block_id)
        assert stored.scope is Scope.RELATIONSHIP
        version = repository.get_block_version(SYSTEM_TENANT_ID, catalog.block_id, 1)
        assert version.relationship.hierarchy is True
        assert version.relationship.source_types == ["location", "production-location"]

    def test_a_media_block_keeps_its_namespace_label(self, repository):
        _announcements(repository)
        catalog = block_by_namespace("descriptive.base")
        stored = repository.get_block(SYSTEM_TENANT_ID, catalog.block_id)
        assert stored.scope is Scope.ASSET
        assert stored.display_name == "descriptive.base"


class TestTheAnnouncementCarriesTheOntologyHalf:
    def test_every_ontology_block_is_announced(self, repository):
        events = _announcements(repository)
        ontology = {b.namespace for b in SYSTEM_BLOCKS if b.block_id in ONTOLOGY_BLOCK_IDS}
        assert ontology <= set(events)

    def test_the_entity_announcement_names_its_type(self, repository):
        event = _announcements(repository)["entity.person"]
        assert event.scope == "entity"
        assert event.display_name == "Person"
        assert event.presentation["plural_display_name"] == "People"
        assert event.presentation["title_field"] == "name"
        assert event.updated_at, "the type catalog orders projections by this stamp"
        assert event.tenant_id == SYSTEM_TENANT_ID

    def test_the_relationship_announcement_carries_a_snake_case_contract(self, repository):
        """Snake case is what the event consumers read; the camelCase HTTP shape would
        leave `source_types` empty on the consumer side."""
        event = _announcements(repository)["relationship.depicts"]
        assert event.scope == "relationship"
        assert "person" in event.relationship["source_types"]
        assert event.relationship["reverse_label"] == "depictedBy"
        # The pairs are the enforcement copy: each stamps the edge value it determines.
        pairs = {
            (pair["source"], pair["target"]): pair["edge_values"]
            for pair in event.relationship["endpoint_pairs"]
        }
        assert pairs[("person", "character")] == {"depictionType": "portrayal"}
        assert pairs[("production-location", "narrative-location")] == {
            "depictionType": "depiction"
        }

    def test_a_media_announcement_carries_no_contract(self, repository):
        event = _announcements(repository)["descriptive.base"]
        assert event.scope == "asset"
        assert event.relationship == {}

    def test_a_re_run_announces_the_same_stamp(self, repository):
        first = _announcements(repository)["entity.location"].updated_at
        second = _announcements(repository)["entity.location"].updated_at
        assert first == second


class TestTheAnnouncementCarriesTheFieldSummary:
    """The type catalog stores the announcement's ``fields`` on the ``ENTITYTYPE#`` and
    ``RELTYPE#`` rows, and ``fieldFormats`` is built from that copy. A seeded type announced
    without it reaches every screen with no types, units or value names."""

    _KEYS = {
        "name",
        "display_name",
        "type",
        "unit",
        "value_names",
        "allowed_values",
        "required",
        "editable",
        "system_defined",
    }

    def test_an_entity_announcement_summarises_every_field(self, repository):
        event = _announcements(repository)["entity.person"]
        version = repository.get_block_version(
            SYSTEM_TENANT_ID, block_by_namespace("entity.person").block_id, 1
        )
        assert event.fields is not None, "a seeded entity type must carry its field summary"
        assert [f["name"] for f in event.fields] == [ref.name for ref in version.fields]
        for summary in event.fields:
            assert set(summary) == self._KEYS
        by_name = {f["name"]: f for f in event.fields}
        assert by_name["name"]["type"] == "string"
        assert by_name["name"]["required"] is True
        assert by_name["name"]["unit"] is None
        kind = by_name["identityKind"]
        assert kind["type"] == "enum"
        assert kind["value_names"]["human_person"] == {"en": "Person", "fr": "Personne"}
        assert "human_person" in kind["allowed_values"]

    def test_every_entity_and_relationship_announcement_carries_a_summary(self, repository):
        events = _announcements(repository)
        for catalog in SYSTEM_BLOCKS:
            if catalog.block_id not in ONTOLOGY_BLOCK_IDS:
                continue
            assert events[catalog.namespace].fields, catalog.namespace

    def test_a_media_announcement_carries_no_summary(self, repository):
        assert _announcements(repository)["descriptive.base"].fields is None


class TestAMissingSnapshotFieldIsRefused:
    def test_the_seeder_raises_instead_of_dropping_the_field(self, repository):
        """A block referencing a field the field pass never stored stops the seed. Simulated by
        dropping `mapView` (referenced by `entity.location` only) from what the pass reports."""
        from domain.catalog import field_by_name
        from workers.seed_catalog import handler as seeder

        real = seeder._seed_fields
        missing = field_by_name("mapView").field_id

        def _lossy(repo, now, stored_fields):
            summary = real(repo, now, stored_fields)
            stored_fields.pop(missing)
            return summary

        with (
            patch.object(seeder, "_seed_fields", side_effect=_lossy),
            patch.object(seeder, "record_event"),
            pytest.raises(RuntimeError, match="entity.location"),
        ):
            seed(repository)

    def test_the_snapshot_is_what_the_field_pass_stored(self, repository):
        """Not a read-back: a store whose reads lag its writes still snapshots every field."""
        with (
            patch.object(repository, "get_field", return_value=None),
            patch("workers.seed_catalog.handler.record_event"),
        ):
            seed(repository)
        catalog_block = block_by_namespace("entity.location")
        version = repository.get_block_version(SYSTEM_TENANT_ID, catalog_block.block_id, 1)
        assert [f.field_id for f in version.field_snapshot] == list(catalog_block.field_ids)


class TestTheAnnouncementGoesThroughTheOutbox:
    """Each new major and its announcement commit together; a refused publish
    leaves the announcement for the relay."""

    @pytest.fixture
    def moto_repository(self, monkeypatch):
        import boto3
        from infra.record_repository import RecordRepository
        from moto import mock_aws

        import shared_utilities.outbox as outbox_mod
        from tests.schema.infra.test_conditional_writes import TABLE_NAME, _create_table

        monkeypatch.setenv("OUTBOX_TABLE_NAME", "test-schema-outbox")
        with mock_aws():
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            _create_table(dynamodb)
            dynamodb.create_table(
                TableName="test-schema-outbox",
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
            monkeypatch.setattr(outbox_mod, "_table_resource", {})
            yield RecordRepository(table_name=TABLE_NAME, dynamodb_resource=dynamodb), dynamodb

    def test_a_refused_publish_leaves_one_outbox_row_per_major(self, moto_repository):
        import json

        repository, dynamodb = moto_repository
        client = repository.table.meta.client
        real = client.transact_write_items
        transactions: list[list[dict]] = []

        def spy(**kwargs):
            transactions.append(kwargs["TransactItems"])
            return real(**kwargs)

        client.transact_write_items = spy
        with patch(
            "shared_utilities.outbox.publish_prepared",
            side_effect=lambda events: [False] * len(events),
        ):
            summary = seed(repository)

        assert summary["blocks"]["announce_pending"] == len(SYSTEM_BLOCKS)
        rows = dynamodb.Table("test-schema-outbox").scan(ConsistentRead=True)["Items"]
        assert len(rows) == len(SYSTEM_BLOCKS)
        details = [json.loads(r["detail_json"]) for r in rows]
        assert {r["detail_type"] for r in rows} == {"BlockVersionPublished"}
        assert {d["tenant_id"] for d in details} == {SYSTEM_TENANT_ID}
        assert {d["namespace"] for d in details} == {b.namespace for b in SYSTEM_BLOCKS}

        # Every new major was written in the same transaction as its outbox row.
        version_writes = [
            t
            for t in transactions
            if any(
                str(i.get("Put", {}).get("Item", {}).get("SK", "")).startswith("BLOCK#")
                and "#VER#" in str(i.get("Put", {}).get("Item", {}).get("SK", ""))
                for i in t
            )
        ]
        assert len(version_writes) == len(SYSTEM_BLOCKS)
        for items in version_writes:
            assert {i["Put"]["TableName"] for i in items} == {
                repository.table.table_name,
                "test-schema-outbox",
            }

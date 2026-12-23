"""Unit tests for the project_read_plane worker.

Covers the projection routing per event kind (doc build with binding
resolution, both-direction display embedding, tombstones with retained
snapshots, 404-safe deletes, update_by_query re-projection, the
BlockVersionPublished scope=entity / scope=asset paths incl. the
capabilities cold-path + default fallback), the rebuild direct-invoke branch,
malformed-record batch failures — and the N+1 pin: ONE search call
returns render-ready rows with counterpart display embedded, zero entity
reads in the read phase.

"""

import json
from unittest.mock import MagicMock, patch

import pytest

_TENANT_ID = "tnt_0123456789abcdef"
_OTHER_TENANT = "tnt_fedcba9876543210"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_repository():
    """Patch the worker's module-level EntityRepository instance."""
    with patch("workers.project_read_plane.logic._repository") as mock:
        mock.get_asset_predicate_fields.return_value = None
        yield mock


@pytest.fixture
def mock_gateway():
    """Patch the worker's search gateway module wholesale."""
    with patch("workers.project_read_plane.logic.search_gateway") as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_assets():
    """Patch the assets API client; the tombstone display stays the real one."""
    from workers.project_read_plane import assets_gateway

    with patch("workers.project_read_plane.logic.assets_gateway") as mock:
        mock.tombstone_display.side_effect = assets_gateway.tombstone_display
        mock.fetch_link_snapshot.return_value = None
        yield mock


@pytest.fixture
def mock_capabilities():
    """Patch the capabilities gateway module wholesale."""
    with patch("workers.project_read_plane.logic.capabilities_gateway") as mock:
        yield mock


def _make_sqs_event(envelopes: list[dict]) -> dict:
    return {
        "Records": [
            {
                "messageId": f"msg-{i}",
                "body": json.dumps(env),
                "receiptHandle": f"handle-{i}",
                "eventSource": "aws:sqs",
            }
            for i, env in enumerate(envelopes)
        ]
    }


def _envelope(detail_type: str, detail: dict, source: str = "media-lake.entities") -> dict:
    return {
        "id": "evt-1",
        "source": source,
        "detail-type": detail_type,
        "detail": detail,
        "time": "2024-01-01T00:00:00Z",
    }


def _person_type_row() -> dict:
    return {
        "entity_type_id": "person",
        "title_field": "name",
        "subtitle_field": "role",
        "thumbnail_field": "headshot",
    }


def _entity_item(entity_id: str, name: str, *, status: str = "active") -> dict:
    return {
        "entity_id": entity_id,
        "tenant_id": _TENANT_ID,
        "entity_type_id": "person",
        "name": name,
        "status": status,
        "metadata": {"role": f"{name} role", "headshot": f"https://img/{entity_id}.jpg"},
    }


def _forward_row(
    relationship_id: str = "rel-1",
    source_id: str = "e-src",
    target_id: str = "e-tgt",
    *,
    source_type: str = "person",
    target_type: str = "person",
    metadata: dict | None = None,
) -> dict:
    return {
        "tenant_id": _TENANT_ID,
        "relationship_id": relationship_id,
        "relationship_type": "memberOf",
        "source_id": source_id,
        "source_type": source_type,
        "target_id": target_id,
        "target_type": target_type,
        "metadata": metadata or {"since": "2020"},
        "created_at": "2024-01-01T00:00:00+00:00",
        "created_by": "user-1",
    }


def _snapshot(
    asset_id: str = "a-1", *, status: str = "active", predicates: dict | None = None
) -> dict:
    """The assets API's link snapshot of one asset."""
    return {
        "display": {
            "title": "Sunset Shot",
            "subtitle": None,
            "thumbnail": f"/media/thumb/{asset_id}.jpg",
            "type": "image",
            "tombstone": status in {"trashed", "purging", "deleted"},
            "status": status,
        },
        "predicates": predicates if predicates is not None else {},
    }


class TestRelationshipCreated:
    """RelationshipCreated → forward-row read → both-direction display embed."""

    def test_projects_doc_with_resolved_bindings_both_directions(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_repository.get_relationship.return_value = _forward_row()
        items = {"e-src": _entity_item("e-src", "Jane"), "e-tgt": _entity_item("e-tgt", "Acme")}
        mock_repository.get.side_effect = lambda _t, eid: items.get(eid)
        mock_repository.get_entity_type_by_slug.return_value = _person_type_row()

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-1",
            "source_id": "e-src",
            "target_id": "e-tgt",
            "relationship_type": "memberOf",
        }
        result = handler(
            _make_sqs_event([_envelope("RelationshipCreated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.get_relationship.assert_called_once_with(_TENANT_ID, "e-src", "rel-1")
        mock_gateway.index_relationship.assert_called_once()
        doc = mock_gateway.index_relationship.call_args[0][0]
        assert doc["tenant_id"] == _TENANT_ID
        assert doc["relationship_id"] == "rel-1"
        assert doc["relationship_type"] == "memberOf"
        assert doc["edge_metadata"] == {"since": "2020"}
        # Every projected doc is stamped with the projection instant (the
        # rebuild's stale-doc sweep keys on it).
        assert doc["projected_at"].endswith("Z")
        # Per-invocation type-row cache: both endpoints share one type, so the
        # linear-scan slug lookup runs ONCE per event.
        mock_repository.get_entity_type_by_slug.assert_called_once_with(_TENANT_ID, "person")
        # Binding resolution: title from top-level `name`, subtitle/thumbnail
        # from the metadata dict — for BOTH directions.
        assert doc["source_display"] == {
            "title": "Jane",
            "subtitle": "Jane role",
            "thumbnail": "https://img/e-src.jpg",
            "type": "person",
            "tombstone": False,
            # The endpoint's lifecycle, so a link to Trash can read "In trash".
            "status": "active",
        }
        assert doc["target_display"]["title"] == "Acme"
        assert doc["target_display"]["tombstone"] is False

    def test_missing_forward_row_is_skipped(self, mock_repository, mock_gateway, lambda_context):
        """Event outran the read (or link already deleted) — idempotent skip."""
        from workers.project_read_plane.handler import handler

        mock_repository.get_relationship.return_value = None

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-x", "source_id": "e-src"}
        result = handler(
            _make_sqs_event([_envelope("RelationshipCreated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_gateway.index_relationship.assert_not_called()

    def test_dangling_endpoint_projects_tombstone_row(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """A missing target still projects — tombstone: true."""
        from workers.project_read_plane.handler import handler

        mock_repository.get_relationship.return_value = _forward_row()
        mock_repository.get.side_effect = lambda _t, eid: (
            _entity_item("e-src", "Jane") if eid == "e-src" else None
        )
        mock_repository.get_entity_type_by_slug.return_value = _person_type_row()

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-1", "source_id": "e-src"}
        handler(_make_sqs_event([_envelope("RelationshipCreated", detail)]), lambda_context)

        doc = mock_gateway.index_relationship.call_args[0][0]
        assert doc["target_display"]["tombstone"] is True
        assert doc["target_display"]["type"] == "person"  # known from the edge


class TestAssetRelationshipCreated:
    """AssetRelationshipCreated → assets API snapshot → source_display + predicates."""

    def test_projects_an_asset_sourced_edge_from_the_snapshot(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_repository.get_asset_relationship.return_value = _forward_row(
            "rel-9", "a-1", "e-page", source_type="asset", metadata={"scene": "3"}
        )
        mock_repository.get_asset_predicate_fields.return_value = {
            "fields": ["title", "tags", "type", "id", "externalId"],
            "source": "capabilities",
        }
        predicates = {"title": "Sunset Shot", "tags": ["b-roll", "sunset"], "type": "image"}
        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1", predicates=predicates)

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-9", "asset_id": "a-1"}
        result = handler(
            _make_sqs_event([_envelope("AssetRelationshipCreated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_repository.get_asset_relationship.assert_called_once_with(_TENANT_ID, "a-1", "rel-9")
        # The tenant's predicate-field set is what the snapshot is asked for.
        mock_assets.fetch_link_snapshot.assert_called_once_with(
            _TENANT_ID, "a-1", ["title", "tags", "type", "id", "externalId"]
        )
        mock_gateway.index_relationship.assert_called_once()
        doc = mock_gateway.index_relationship.call_args[0][0]
        assert doc["document_kind"] == "relationship"
        assert (doc["source_type"], doc["source_id"]) == ("asset", "a-1")
        assert doc["target_id"] == "e-page"
        assert doc["edge_metadata"] == {"scene": "3"}
        assert doc["source_display"] == {
            "title": "Sunset Shot",
            "subtitle": None,
            "thumbnail": "/media/thumb/a-1.jpg",
            "type": "image",
            "tombstone": False,
            "status": "active",
        }
        # The snapshot's predicates verbatim, plus the word-search text built from them.
        assert doc["predicates"] == predicates
        assert doc["source_search_text"] == "Sunset Shot b-roll sunset image"
        assert doc["projected_at"].endswith("Z")

    def test_empty_predicate_row_is_authoritative_no_default_leak(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """An EXISTING ASSETPRED# row with fields=[] is used verbatim — the
        platform default applies only when NO row exists."""
        from workers.project_read_plane.handler import handler

        mock_repository.get_asset_relationship.return_value = _forward_row(
            "rel-9", "a-1", "e-page", source_type="asset"
        )
        mock_repository.get_asset_predicate_fields.return_value = {
            "fields": [],
            "source": "capabilities",
        }
        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1")

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-9", "asset_id": "a-1"}
        result = handler(
            _make_sqs_event([_envelope("AssetRelationshipCreated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        # The snapshot is asked for no fields: the default set leaking would ask for them.
        assert mock_assets.fetch_link_snapshot.call_args.args[2] == []

    def test_missing_asset_projects_tombstone_display(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_repository.get_asset_relationship.return_value = _forward_row(
            "rel-9", "a-1", "e-page", source_type="asset"
        )
        mock_assets.fetch_link_snapshot.return_value = None

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-9", "asset_id": "a-1"}
        handler(_make_sqs_event([_envelope("AssetRelationshipCreated", detail)]), lambda_context)

        doc = mock_gateway.index_relationship.call_args[0][0]
        assert doc["source_display"]["tombstone"] is True
        assert doc["source_display"]["status"] == "gone"
        assert doc["predicates"] == {}

    def test_a_trashed_asset_reads_in_trash(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_repository.get_asset_relationship.return_value = _forward_row(
            "rel-9", "a-1", "e-page", source_type="asset"
        )
        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1", status="trashed")

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-9", "asset_id": "a-1"}
        handler(_make_sqs_event([_envelope("AssetRelationshipCreated", detail)]), lambda_context)

        display = mock_gateway.index_relationship.call_args[0][0]["source_display"]
        assert (display["status"], display["tombstone"]) == ("trashed", True)

    def test_an_unreachable_assets_api_fails_the_record(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """Retry rather than project an empty snapshot."""
        from workers.project_read_plane.assets_gateway import AssetSnapshotUnavailable
        from workers.project_read_plane.handler import handler

        mock_repository.get_asset_relationship.return_value = _forward_row(
            "rel-9", "a-1", "e-page", source_type="asset"
        )
        mock_assets.fetch_link_snapshot.side_effect = AssetSnapshotUnavailable("down")

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-9", "asset_id": "a-1"}
        result = handler(
            _make_sqs_event(
                [
                    _envelope("AssetRelationshipCreated", detail),
                    _envelope("EntityCreated", {"tenant_id": _TENANT_ID, "entity_id": "e"}),
                ]
            ),
            lambda_context,
        )

        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["msg-0"]
        mock_gateway.index_relationship.assert_not_called()


class TestRelationshipDeleted:
    def test_deletes_the_relationship_document(self, mock_repository, mock_gateway, lambda_context):
        from workers.project_read_plane.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "relationship_id": "rel-1",
            "source_id": "e-src",
            "target_id": "e-tgt",
        }
        result = handler(
            _make_sqs_event([_envelope("RelationshipDeleted", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        mock_gateway.delete_relationship.assert_called_once_with(_TENANT_ID, "rel-1")


class TestEntityDisplayRefresh:
    """EntityUpdated / EntityMetadataUpdated → one update per index side."""

    def test_entity_updated_refreshes_both_sides(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_repository.get.return_value = _entity_item("e-1", "Jane")
        mock_repository.get_entity_type_by_slug.return_value = _person_type_row()

        detail = {"tenant_id": _TENANT_ID, "entity_id": "e-1"}
        result = handler(_make_sqs_event([_envelope("EntityUpdated", detail)]), lambda_context)

        assert result["batchItemFailures"] == []
        calls = mock_gateway.update_endpoint_display.call_args_list
        assert [(c.args[0], c.args[1], c.args[2]) for c in calls] == [
            (_TENANT_ID, "e-1", "source"),
            (_TENANT_ID, "e-1", "target"),
        ]
        display = calls[0].args[3]
        assert display["title"] == "Jane"
        assert display["subtitle"] == "Jane role"
        assert display["tombstone"] is False

    def test_entity_metadata_updated_uses_resource_id(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """EntityMetadataUpdated carries the entity id as resource_id (contract)."""
        from workers.project_read_plane.handler import handler

        mock_repository.get.return_value = _entity_item("e-1", "Jane")
        mock_repository.get_entity_type_by_slug.return_value = None  # defaults: title=name

        detail = {"tenant_id": _TENANT_ID, "resource_id": "e-1", "scope": "entity"}
        result = handler(
            _make_sqs_event([_envelope("EntityMetadataUpdated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        assert mock_gateway.update_endpoint_display.call_count == 2
        display = mock_gateway.update_endpoint_display.call_args_list[0].args[3]
        assert display["title"] == "Jane"
        assert display["subtitle"] is None  # no bindings row → no subtitle binding

    def test_metadata_alias_updated_refreshes_display(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """An alias move repoints the production metadata mirror → re-display.

        The contract (metadata-alias-updated.schema.json) carries the entity
        id as ``resource_id`` — same extraction as EntityMetadataUpdated.
        """
        from workers.project_read_plane.handler import handler

        mock_repository.get.return_value = _entity_item("e-1", "Jane")
        mock_repository.get_entity_type_by_slug.return_value = _person_type_row()

        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "entity",
            "grain": "whole",
            "resource_id": "e-1",
            "namespace": "person-core",
            "alias": "production",
            "action": "promoted",
            "from_version": 1,
            "to_version": 2,
        }
        result = handler(
            _make_sqs_event([_envelope("MetadataAliasUpdated", detail)]), lambda_context
        )

        assert result["batchItemFailures"] == []
        calls = mock_gateway.update_endpoint_display.call_args_list
        assert [(c.args[0], c.args[1], c.args[2]) for c in calls] == [
            (_TENANT_ID, "e-1", "source"),
            (_TENANT_ID, "e-1", "target"),
        ]

    def test_update_for_vanished_entity_tombstones(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_repository.get.return_value = None

        detail = {"tenant_id": _TENANT_ID, "entity_id": "e-gone"}
        handler(_make_sqs_event([_envelope("EntityUpdated", detail)]), lambda_context)

        assert mock_gateway.tombstone_endpoint.call_count == 2
        mock_gateway.update_endpoint_display.assert_not_called()


class TestTombstones:
    """EntityDeleted / EntityMerged tombstone the endpoint — never delete docs."""

    def test_entity_deleted_tombstones_both_sides(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        # The entity row is gone (purged), so nothing can be rebuilt: tombstone.
        mock_repository.get.return_value = None
        detail = {"tenant_id": _TENANT_ID, "entity_id": "e-1"}
        result = handler(_make_sqs_event([_envelope("EntityDeleted", detail)]), lambda_context)

        assert result["batchItemFailures"] == []
        calls = mock_gateway.tombstone_endpoint.call_args_list
        assert [c.kwargs["status"] for c in calls] == ["gone", "gone"]
        assert [(c.args[0], c.args[1], c.args[2]) for c in calls] == [
            (_TENANT_ID, "e-1", "source"),
            (_TENANT_ID, "e-1", "target"),
        ]
        # Tombstone, never delete — relationship docs are retained.
        mock_gateway.delete_relationship.assert_not_called()

    def test_entity_merged_tombstones_merged_endpoint(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        detail = {
            "tenant_id": _TENANT_ID,
            "canonical_entity_id": "e-keep",
            "merged_entity_id": "e-gone",
        }
        result = handler(_make_sqs_event([_envelope("EntityMerged", detail)]), lambda_context)

        assert result["batchItemFailures"] == []
        touched = {c.args[1] for c in mock_gateway.tombstone_endpoint.call_args_list}
        assert touched == {"e-gone"}

    def test_entity_merged_missing_id_fails_record(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """Malformed EntityMerged (no merged_entity_id) → batch failure, like siblings."""
        from workers.project_read_plane.handler import handler

        good = {
            "tenant_id": _TENANT_ID,
            "canonical_entity_id": "e-keep",
            "merged_entity_id": "e-gone",
        }
        bad = {"tenant_id": _TENANT_ID, "canonical_entity_id": "e-keep"}  # no merged id
        result = handler(
            _make_sqs_event([_envelope("EntityMerged", good), _envelope("EntityMerged", bad)]),
            lambda_context,
        )

        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["msg-1"]
        # Only the well-formed record tombstoned.
        touched = {c.args[1] for c in mock_gateway.tombstone_endpoint.call_args_list}
        assert touched == {"e-gone"}

    def test_soft_deleted_item_display_carries_tombstone_flag(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """A status=deleted item keeps its snapshot but flags tombstone: true."""
        from workers.project_read_plane.handler import handler

        mock_repository.get_relationship.return_value = _forward_row()
        mock_repository.get.side_effect = lambda _t, eid: _entity_item(
            eid, "Jane", status="deleted" if eid == "e-tgt" else "active"
        )
        mock_repository.get_entity_type_by_slug.return_value = _person_type_row()

        detail = {"tenant_id": _TENANT_ID, "relationship_id": "rel-1", "source_id": "e-src"}
        handler(_make_sqs_event([_envelope("RelationshipCreated", detail)]), lambda_context)

        doc = mock_gateway.index_relationship.call_args[0][0]
        assert doc["target_display"]["tombstone"] is True
        assert doc["target_display"]["title"] == "Jane"  # snapshot retained


def _reconciled(
    family: str,
    *,
    state: str = "active",
    tenant_id: str = _TENANT_ID,
    trigger: str | None = "platform-publish",
) -> dict:
    detail = {
        "tenant_id": tenant_id,
        "family": family,
        "state": state,
        "revision": 4,
        "paths_added": [],
        "paths_ready": [],
        "flagged_paths": {},
    }
    if trigger is not None:
        detail["trigger"] = trigger
    return _envelope("ContentIndexReconciled", detail, "media-lake.indexes")


class TestBlockSettingsUpdated:
    """An index flag turned on in place can add a filterable asset field."""

    def _event(self, scope: str, tenant_id: str = _TENANT_ID) -> dict:
        return _envelope(
            "BlockSettingsUpdated",
            {
                "tenant_id": tenant_id,
                "block_id": "blk-1",
                "namespace": "acme.editorial",
                "scope": scope,
                "publish_seq": 5,
                "changed": ["indexing"],
            },
            "media-lake.schema",
        )

    def test_an_asset_block_refreshes_the_tenants_asset_predicates(
        self, mock_repository, mock_gateway, mock_capabilities, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_capabilities.fetch_capabilities_document.return_value = {
            "resolvableTypes": {"asset": {"keys": {"title": {"filterable": True}}}}
        }
        mock_gateway.iter_distinct_ids.return_value = iter(["a-1"])
        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1", predicates={"title": "t"})

        result = handler(_make_sqs_event([self._event("asset")]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_repository.upsert_asset_predicate_fields.assert_called_once_with(
            _TENANT_ID, fields=["title"], source="capabilities"
        )

    @pytest.mark.parametrize("scope", ["entity", "relationship", "collection", "representation"])
    def test_other_scopes_change_nothing_this_projector_keeps(
        self, scope, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        result = handler(_make_sqs_event([self._event(scope)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_capabilities.fetch_capabilities_document.assert_not_called()
        mock_repository.upsert_asset_predicate_fields.assert_not_called()


class TestContentIndexReconciled:
    """The tenant-scoped signal that follows a SYSTEM block publish.

    A SYSTEM publish names the reserved partition and is skipped above, so a tenant's asset
    predicates and relationship display values are refreshed when its own index is reconciled.
    """

    def test_assets_family_refreshes_the_tenants_asset_predicates(
        self, mock_repository, mock_gateway, mock_capabilities, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_capabilities.fetch_capabilities_document.return_value = {
            "resolvableTypes": {"asset": {"keys": {"title": {"filterable": True}}}}
        }
        mock_gateway.iter_distinct_ids.return_value = iter(["a-1"])
        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1", predicates={"title": "t"})

        result = handler(_make_sqs_event([_reconciled("assets")]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_capabilities.fetch_capabilities_document.assert_called_once_with(_TENANT_ID)
        mock_repository.upsert_asset_predicate_fields.assert_called_once_with(
            _TENANT_ID, fields=["title"], source="capabilities"
        )
        mock_gateway.update_asset_source.assert_called_once()

    def test_entities_family_redisplays_every_type_of_the_tenant(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        tenant_type = {**_person_type_row(), "entity_type_id": "person"}
        platform_type = {"entity_type_id": "place", "title_field": "label"}
        mock_repository.list_entity_types.side_effect = lambda partition: (
            [tenant_type] if partition == _TENANT_ID else [platform_type]
        )
        mock_gateway.iter_distinct_ids.side_effect = lambda *a, **k: iter([])

        result = handler(_make_sqs_event([_reconciled("entities")]), lambda_context)

        assert result["batchItemFailures"] == []
        swept = {
            call.args[2]["term"]["source_type"]
            for call in mock_gateway.iter_distinct_ids.call_args_list
            if call.args[1] == "source_id"
        }
        assert swept == {"person", "place"}

    def test_a_type_shadowed_by_the_tenant_is_swept_once(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_repository.list_entity_types.side_effect = lambda partition: [_person_type_row()]
        mock_gateway.iter_distinct_ids.side_effect = lambda *a, **k: iter([])

        handler(_make_sqs_event([_reconciled("entities")]), lambda_context)

        sources = [
            c for c in mock_gateway.iter_distinct_ids.call_args_list if c.args[1] == "source_id"
        ]
        assert len(sources) == 1

    def test_a_reconcile_sweep_is_not_skipped_by_the_presentation_watermark(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """The event has no timestamp, so there is nothing to order it against.

        A watermark newer than anything the reconcile could carry must not skip it, and the
        reconcile must not move the watermark either.
        """
        from workers.project_read_plane.handler import handler

        mock_repository.list_entity_types.side_effect = lambda partition: (
            [_person_type_row()] if partition == _TENANT_ID else []
        )
        mock_repository.display_sweep_watermark.return_value = "2999-01-01T00:00:00+00:00"
        mock_gateway.iter_distinct_ids.side_effect = lambda *a, **k: iter([])

        handler(_make_sqs_event([_reconciled("entities")]), lambda_context)

        assert mock_gateway.iter_distinct_ids.called
        mock_repository.advance_display_sweep_watermark.assert_not_called()

    @pytest.mark.parametrize("family", ["assets", "entities"])
    @pytest.mark.parametrize(
        "trigger", ["sweep", "publish", "lifecycle", "deploy", "event", "", None]
    )
    def test_a_run_that_does_not_follow_a_platform_publish_is_ignored(
        self, family, trigger, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        """The event is also emitted by the 15-minute sweep for every tenant; only the
        platform-publish fan-out needs the sweeps, and an event with no trigger names none."""
        from workers.project_read_plane.handler import handler

        result = handler(_make_sqs_event([_reconciled(family, trigger=trigger)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()
        mock_repository.list_entity_types.assert_not_called()
        mock_capabilities.fetch_capabilities_document.assert_not_called()

    @pytest.mark.parametrize("family", ["vectors", "documents", ""])
    def test_another_family_is_ignored(
        self, family, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        result = handler(_make_sqs_event([_reconciled(family)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()
        mock_repository.list_entity_types.assert_not_called()
        mock_capabilities.fetch_capabilities_document.assert_not_called()

    @pytest.mark.parametrize("family", ["assets", "entities"])
    @pytest.mark.parametrize("state", ["pending-schemas", "refused-capacity"])
    def test_a_run_that_mapped_nothing_is_ignored(
        self, family, state, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        result = handler(_make_sqs_event([_reconciled(family, state=state)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()
        mock_capabilities.fetch_capabilities_document.assert_not_called()

    def test_a_publish_of_the_platform_partition_is_still_skipped(
        self, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        detail = {"tenant_id": "SYSTEM", "block_id": "blk-seeded", "scope": "asset"}
        handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail, "media-lake.schema")]),
            lambda_context,
        )

        mock_capabilities.fetch_capabilities_document.assert_not_called()


class TestBlockVersionPublished:
    def test_scope_entity_redisplays_entities_of_type(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """Bindings from the event's presentation; distinct ids paged per side."""
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.side_effect = [iter(["e-1"]), iter([])]
        mock_repository.get.return_value = _entity_item("e-1", "Jane")

        detail = {
            "tenant_id": _TENANT_ID,
            "block_id": "sch-person",
            "scope": "entity",
            "namespace": "entity.person",
            "presentation": {"title_field": "name", "subtitle_field": "role"},
        }
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail, "media-lake.schema")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        # Distinct-id paging is type-scoped per side.
        agg_calls = mock_gateway.iter_distinct_ids.call_args_list
        assert agg_calls[0].args[1] == "source_id"
        assert agg_calls[0].args[2] == {"term": {"source_type": "person"}}
        assert agg_calls[1].args[1] == "target_id"
        mock_gateway.update_endpoint_display.assert_called_once()
        side, display = (
            mock_gateway.update_endpoint_display.call_args.args[2],
            mock_gateway.update_endpoint_display.call_args.args[3],
        )
        assert side == "source"
        assert display["subtitle"] == "Jane role"  # event presentation applied
        # The event's presentation was authoritative — no catalog read needed.
        mock_repository.get_entity_type_by_slug.assert_not_called()

    def test_scope_asset_refreshes_predicate_set_from_capabilities(
        self, mock_repository, mock_gateway, mock_capabilities, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_capabilities.fetch_capabilities_document.return_value = {
            "resolvableTypes": {
                "asset": {
                    "keys": {
                        "id": {"filterable": True},
                        "type": {"filterable": True},
                        "externalId": {"filterable": True},
                        "title": {"filterable": False},
                    }
                }
            }
        }
        mock_gateway.iter_distinct_ids.return_value = iter(["a-1"])
        mock_assets.fetch_link_snapshot.return_value = _snapshot(
            "a-1", predicates={"type": "image", "id": "a-1"}
        )

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-video", "scope": "asset"}
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail, "media-lake.schema")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        mock_capabilities.fetch_capabilities_document.assert_called_once_with(_TENANT_ID)
        mock_repository.upsert_asset_predicate_fields.assert_called_once_with(
            _TENANT_ID, fields=["externalId", "id", "type"], source="capabilities"
        )
        # Linked assets are the sources of asset-sourced edges...
        assert mock_gateway.iter_distinct_ids.call_args.args == (
            _TENANT_ID,
            "source_id",
            {"term": {"source_type": "asset"}},
        )
        # ...and each is re-projected with the fresh set.
        mock_assets.fetch_link_snapshot.assert_called_once_with(
            _TENANT_ID, "a-1", ["externalId", "id", "type"]
        )
        args = mock_gateway.update_asset_source.call_args.args
        assert args[1] == "a-1"
        assert args[3] == {"type": "image", "id": "a-1"}

    def test_scope_asset_unavailable_capabilities_pins_default_set(
        self, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        """No row + unavailable capabilities → seeder-derived default, pinned."""
        from domain.read_plane import DEFAULT_ASSET_PREDICATE_FIELDS
        from workers.project_read_plane.handler import handler

        mock_capabilities.fetch_capabilities_document.return_value = None
        mock_repository.get_asset_predicate_fields.return_value = None
        mock_gateway.iter_distinct_ids.return_value = iter([])

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-video", "scope": "asset"}
        handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail, "media-lake.schema")]),
            lambda_context,
        )

        mock_repository.upsert_asset_predicate_fields.assert_called_once_with(
            _TENANT_ID,
            fields=["title", "externalId", "tags", "language", "contentDate"],
            source="default",
        )
        assert DEFAULT_ASSET_PREDICATE_FIELDS == (
            "title",
            "externalId",
            "tags",
            "language",
            "contentDate",
        )

    def test_scope_asset_unavailable_capabilities_keeps_existing_row(
        self, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        """Unavailability never erases a previously-authoritative set."""
        from workers.project_read_plane.handler import handler

        mock_capabilities.fetch_capabilities_document.return_value = None
        mock_repository.get_asset_predicate_fields.return_value = {
            "fields": ["title"],
            "source": "capabilities",
        }
        mock_gateway.iter_distinct_ids.return_value = iter([])

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-video", "scope": "asset"}
        handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail, "media-lake.schema")]),
            lambda_context,
        )

        mock_repository.upsert_asset_predicate_fields.assert_not_called()

    def test_other_scopes_are_ignored(self, mock_repository, mock_gateway, lambda_context):
        from workers.project_read_plane.handler import handler

        detail = {"tenant_id": _TENANT_ID, "block_id": "sch-rel", "scope": "relationship"}
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail, "media-lake.schema")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        mock_gateway.update_endpoint_display.assert_not_called()
        mock_repository.upsert_asset_predicate_fields.assert_not_called()

    @pytest.mark.parametrize("partition", ["SYSTEM", "PLATFORM", "system"])
    @pytest.mark.parametrize(
        "detail_extra",
        [
            {"scope": "asset"},
            {"scope": "entity", "namespace": "entity.person", "presentation": {}},
        ],
        ids=["asset", "entity"],
    )
    def test_platform_partition_publish_is_acknowledged_without_a_sweep(
        self,
        partition,
        detail_extra,
        mock_repository,
        mock_gateway,
        mock_capabilities,
        lambda_context,
    ):
        """The catalog seeder publishes under SYSTEM; the content index refuses it as a tenant."""
        from workers.project_read_plane.handler import handler

        detail = {"tenant_id": partition, "block_id": "blk-seeded", **detail_extra}
        result = handler(
            _make_sqs_event([_envelope("BlockVersionPublished", detail, "media-lake.schema")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()
        mock_capabilities.fetch_capabilities_document.assert_not_called()
        mock_repository.upsert_asset_predicate_fields.assert_not_called()
        mock_repository.advance_display_sweep_watermark.assert_not_called()

    @pytest.mark.parametrize("detail_type", ["BlockPresentationUpdated", "SomeFutureSchemaEvent"])
    def test_platform_partition_presentation_and_unknown_events_are_acknowledged(
        self, detail_type, mock_repository, mock_gateway, mock_capabilities, lambda_context
    ):
        """Nearby inputs: a SYSTEM presentation edit and an unrecognised detail-type ack too."""
        from workers.project_read_plane.handler import handler

        detail = {
            "tenant_id": "SYSTEM",
            "block_id": "blk-seeded",
            "scope": "entity",
            "namespace": "entity.person",
            "presentation": {"title_field": "name"},
            "previous_presentation": {"title_field": "label"},
        }
        result = handler(
            _make_sqs_event([_envelope(detail_type, detail, "media-lake.schema")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()


class TestAssetFamily:
    def test_asset_metadata_updated_refreshes_link_docs(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1")
        detail = {"tenant_id": _TENANT_ID, "asset_id": "a-1", "updated_fields": ["title"]}
        result = handler(
            _make_sqs_event([_envelope("AssetMetadataUpdated", detail, "media-lake.assets")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        args = mock_gateway.update_asset_source.call_args.args
        assert args[0] == _TENANT_ID
        assert args[1] == "a-1"
        assert args[2]["title"] == "Sunset Shot"
        assert args[2]["tombstone"] is False

    def test_representation_registered_refreshes_link_docs(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        """A pipeline landing a thumbnail/proxy AFTER link time must refresh the
        source_display snapshot — otherwise an asset linked before its pipeline
        ran keeps a null thumbnail forever (blank Related Assets row, permanently
        monogrammed entity card)."""
        from workers.project_read_plane.handler import handler

        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1")
        detail = {
            "tenant_id": _TENANT_ID,
            "asset_id": "a-1",
            "representation_id": "rep-thumb",
            "purposes": ["thumbnail"],
        }
        result = handler(
            _make_sqs_event([_envelope("RepresentationRegistered", detail, "media-lake.assets")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        args = mock_gateway.update_asset_source.call_args.args
        assert args[0] == _TENANT_ID
        assert args[1] == "a-1"
        assert args[2]["tombstone"] is False

    def test_asset_trash_and_purge_tombstone_display(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        for detail_type, status in (
            ("AssetMovedToTrash", "trashed"),
            ("AssetPermanentlyDeleted", "gone"),
        ):
            mock_gateway.reset_mock()
            detail = {"tenant_id": _TENANT_ID, "asset_id": "a-1"}
            result = handler(
                _make_sqs_event([_envelope(detail_type, detail, "media-lake.assets")]),
                lambda_context,
            )
            assert result["batchItemFailures"] == []
            mock_gateway.tombstone_endpoint.assert_called_once_with(
                _TENANT_ID, "a-1", "source", status=status
            )
            # Tombstone only — the link documents are never deleted.
            mock_gateway.delete_relationship.assert_not_called()

    def test_asset_restore_refreshes_from_the_assets_api(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1")
        detail = {"tenant_id": _TENANT_ID, "asset_id": "a-1", "restored_status": "active"}
        result = handler(
            _make_sqs_event([_envelope("AssetRestoredFromTrash", detail, "media-lake.assets")]),
            lambda_context,
        )

        assert result["batchItemFailures"] == []
        mock_gateway.update_asset_source.assert_called_once()


class TestRoutingAndErrors:
    def test_missing_tenant_reports_only_that_record(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        good = {"tenant_id": _TENANT_ID, "entity_id": "e-1"}
        bad = {"entity_id": "e-2"}  # no tenant_id
        mock_repository.get.return_value = _entity_item("e-1", "Jane")
        mock_repository.get_entity_type_by_slug.return_value = None

        result = handler(
            _make_sqs_event([_envelope("EntityUpdated", good), _envelope("EntityUpdated", bad)]),
            lambda_context,
        )

        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["msg-1"]

    def test_missing_relationship_id_fails_record(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        good = {"tenant_id": _TENANT_ID, "relationship_id": "rel-1", "source_id": "e-src"}
        bad = {"tenant_id": _TENANT_ID, "source_id": "e-src"}  # no relationship_id
        mock_repository.get_relationship.return_value = _forward_row()
        mock_repository.get.return_value = _entity_item("e-src", "Jane")
        mock_repository.get_entity_type_by_slug.return_value = None

        result = handler(
            _make_sqs_event(
                [
                    _envelope("RelationshipCreated", good),
                    _envelope("RelationshipCreated", bad),
                ]
            ),
            lambda_context,
        )

        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["msg-1"]

    def test_unhandled_detail_type_is_ignored(self, mock_repository, mock_gateway, lambda_context):
        from workers.project_read_plane.handler import handler

        detail = {"tenant_id": _TENANT_ID, "entity_id": "e-1"}
        result = handler(_make_sqs_event([_envelope("EntityCreated", detail)]), lambda_context)

        assert result["batchItemFailures"] == []
        mock_gateway.index_relationship.assert_not_called()


class TestRebuild:
    """Direct-invoke {"rebuild": {"tenant_id"}} pages + re-projects."""

    def test_rebuild_pages_rel_rows_and_reprojects_both_kinds(
        self, mock_repository, mock_gateway, mock_assets, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        page_one = [_forward_row("rel-1", "e-a", "e-b")]
        page_two = [_forward_row("rel-2", "a-1", "e-b", source_type="asset")]
        mock_repository.scan_relationships.side_effect = [
            (page_one, "cursor-1"),
            (page_two, None),
        ]
        mock_repository.get.side_effect = lambda _t, eid, **_kw: _entity_item(eid, f"Name {eid}")
        mock_repository.get_entity_type_by_slug.return_value = _person_type_row()
        mock_assets.fetch_link_snapshot.return_value = _snapshot("a-1")
        mock_gateway.delete_stale_docs.return_value = 0

        result = handler({"rebuild": {"tenant_id": _TENANT_ID}}, lambda_context)

        assert result == {
            "tenant_id": _TENANT_ID,
            "relationships": 1,
            "asset_links": 1,
            "stale_docs_deleted": 0,
        }
        assert mock_repository.scan_relationships.call_count == 2  # paged to exhaustion
        # Second page requested with the returned cursor.
        assert mock_repository.scan_relationships.call_args_list[1].kwargs == {"cursor": "cursor-1"}
        # Both edges are relationship documents; one is asset-sourced.
        docs = [c.args[0] for c in mock_gateway.index_relationship.call_args_list]
        assert [d["source_type"] for d in docs] == ["person", "asset"]
        # One deletion-drift sweep with the seen-id diff and the pre-paging bound.
        sweep = mock_gateway.delete_stale_docs.call_args
        assert mock_gateway.delete_stale_docs.call_count == 1
        assert sweep.args == (_TENANT_ID,)
        assert sweep.kwargs["exclude_ids"] == {"rel-1", "rel-2"}
        assert sweep.kwargs["before"].endswith("Z")

    def test_rebuild_requires_tenant_id(self, mock_repository, mock_gateway, lambda_context):
        from workers.project_read_plane.handler import handler

        with pytest.raises(ValueError, match="tenant_id"):
            handler({"rebuild": {}}, lambda_context)

    def test_rebuild_heals_deletion_drift_and_spares_fresh_writes(
        self, mock_repository, lambda_context
    ):
        """Deletion-drift pin: a doc whose REL# row is gone is swept by the rebuild,
        whichever its source kind; a doc freshly indexed during the rebuild window
        (projected_at >= rebuild start) survives even though it is not in the seen set
        (real search_gateway against the in-memory double)."""
        from workers.project_read_plane.handler import handler

        fake_os = _FakeOpenSearch()
        stale = "2020-01-01T00:00:00.000000Z"
        # Orphans: projected long ago; their REL# rows no longer exist.
        fake_os.put(_edge_doc("rel-orphan", projected_at=stale))
        fake_os.put(_edge_doc("rel-link-orphan", projected_at=stale, source_type="asset"))
        # (Re)projected by a concurrent event DURING the rebuild window:
        # projected_at >= rebuild start → structurally excluded by the range
        # filter, even though its REL# row is not in the rebuild's seen set.
        fake_os.put(_edge_doc("rel-fresh", projected_at="9999-01-01T00:00:00.000000Z"))
        # Another tenant's orphan is never touched.
        fake_os.put(_edge_doc("rel-other", projected_at=stale, tenant_id=_OTHER_TENANT))

        mock_repository.scan_relationships.side_effect = [
            ([_forward_row("rel-live", "e-a", "e-b")], None)
        ]
        mock_repository.get.side_effect = lambda _t, eid: _entity_item(eid, f"Name {eid}")
        mock_repository.get_entity_type_by_slug.return_value = _person_type_row()

        with patch("workers.project_read_plane.search_gateway._get_client", return_value=fake_os):
            result = handler({"rebuild": {"tenant_id": _TENANT_ID}}, lambda_context)

        assert result["stale_docs_deleted"] == 2
        ids = fake_os.ids()
        # Orphans (REL# row gone) were deleted, entity- and asset-sourced alike...
        assert f"{_TENANT_ID}:rel-orphan" not in ids
        assert f"{_TENANT_ID}:rel-link-orphan" not in ids
        # ...the live row was re-projected with a fresh stamp...
        assert fake_os.get(f"{_TENANT_ID}:rel-live")["projected_at"] > stale
        # ...the fresh in-window write survives, and the other tenant is untouched.
        assert f"{_TENANT_ID}:rel-fresh" in ids
        assert f"{_OTHER_TENANT}:rel-other" in ids


_RELATIONSHIP_SCOPE = [
    {"term": {"tenant_id": _TENANT_ID}},
    {"term": {"document_kind": "relationship"}},
]


class TestSearchGatewayBodies:
    """Write and by-query bodies against a mocked OS client.

    Every call reaches the tenant's ``entities`` index through its write alias, scoped by
    ``content_indexes`` to the tenant and the ``relationship`` kind, so nothing here can
    touch an entity document sharing the index.
    """

    @pytest.fixture
    def os_client(self):
        client = MagicMock()
        client.update_by_query.return_value = {"version_conflicts": 0}
        with patch("workers.project_read_plane.search_gateway._get_client", return_value=client):
            yield client

    def test_index_writes_through_the_write_alias_under_the_edge_id(self, os_client):
        from workers.project_read_plane import search_gateway

        search_gateway.index_relationship(_edge_doc("rel-1", projected_at="2026-01-01T00:00:00Z"))

        call = os_client.index.call_args
        assert call.kwargs["index"] == f"entities_{_TENANT_ID}_write"
        assert call.kwargs["id"] == f"{_TENANT_ID}:rel-1"

    def test_index_refuses_a_document_of_another_kind(self, os_client):
        from workers.project_read_plane import search_gateway

        from shared_utilities.content_indexes import DocumentMismatchError

        doc = {**_edge_doc("rel-1", projected_at="x"), "document_kind": "entity"}
        with pytest.raises(DocumentMismatchError):
            search_gateway.index_relationship(doc)
        os_client.index.assert_not_called()

    def test_delete_is_by_relationship_id_404_safe(self, os_client):
        from workers.project_read_plane import search_gateway

        search_gateway.delete_relationship(_TENANT_ID, "rel-1")

        call = os_client.delete_by_query.call_args
        assert call.kwargs["index"] == f"entities_{_TENANT_ID}_write"
        assert call.kwargs["ignore"] == [404]
        body = call.kwargs["body"]
        assert body["query"]["bool"]["filter"] == _RELATIONSHIP_SCOPE
        assert body["query"]["bool"]["must"] == [
            {"bool": {"filter": [{"term": {"relationship_id": "rel-1"}}]}}
        ]

    def test_display_update_body_is_tenant_and_kind_scoped(self, os_client):
        from workers.project_read_plane import search_gateway

        display = {"title": "Jane", "tombstone": False}
        search_gateway.update_endpoint_display(_TENANT_ID, "e-1", "source", display)

        call = os_client.update_by_query.call_args
        assert call.kwargs["index"] == f"entities_{_TENANT_ID}_write"
        body = call.kwargs["body"]
        assert body["query"]["bool"]["filter"] == _RELATIONSHIP_SCOPE
        assert body["query"]["bool"]["must"] == [
            {"bool": {"filter": [{"term": {"source_id": "e-1"}}]}}
        ]
        assert body["script"]["source"] == "ctx._source.source_display = params.display"
        assert body["script"]["params"]["display"] == display

    def test_tombstone_body_retains_snapshot(self, os_client):
        """The tombstone script flips the flag ONLY — never replaces the display."""
        from workers.project_read_plane import search_gateway

        search_gateway.tombstone_endpoint(_TENANT_ID, "e-1", "target", status="gone")

        body = os_client.update_by_query.call_args.kwargs["body"]
        assert body["query"]["bool"]["must"] == [
            {"bool": {"filter": [{"term": {"target_id": "e-1"}}]}}
        ]
        assert "tombstone = true" in body["script"]["source"]
        # No replacement display: the only parameter is the endpoint status.
        assert body["script"]["params"] == {"status": "gone"}

    def test_asset_source_update_sets_display_predicates_and_search_text(self, os_client):
        from workers.project_read_plane import search_gateway

        search_gateway.update_asset_source(_TENANT_ID, "a-1", {"title": "T"}, {"type": "image"})

        body = os_client.update_by_query.call_args.kwargs["body"]
        assert body["query"]["bool"]["filter"] == _RELATIONSHIP_SCOPE
        assert body["query"]["bool"]["must"] == [
            {
                "bool": {
                    "filter": [
                        {"term": {"source_type": "asset"}},
                        {"term": {"source_id": "a-1"}},
                    ]
                }
            }
        ]
        assert body["script"]["params"] == {
            "display": {"title": "T"},
            "predicates": {"type": "image"},
            "text": "T image",
        }

    def test_an_invalid_tenant_is_refused_before_any_call(self, os_client):
        from workers.project_read_plane import search_gateway

        from shared_utilities.content_indexes import InvalidTenantError

        with pytest.raises(InvalidTenantError):
            search_gateway.update_endpoint_display("tenant-abc", "e-1", "source", {})
        os_client.update_by_query.assert_not_called()

    def test_distinct_ids_page_a_composite_aggregation(self, os_client):
        from workers.project_read_plane import search_gateway

        os_client.search.side_effect = [
            {
                "aggregations": {
                    "ids": {
                        "buckets": [{"key": {"value": "a-1"}}, {"key": {"value": "a-2"}}],
                        "after_key": {"value": "a-2"},
                    }
                }
            },
            {"aggregations": {"ids": {"buckets": []}}},
        ]

        ids = list(
            search_gateway.iter_distinct_ids(
                _TENANT_ID, "source_id", {"term": {"source_type": "asset"}}
            )
        )

        assert ids == ["a-1", "a-2"]
        first, second = (c.kwargs for c in os_client.search.call_args_list)
        assert first["index"] == f"entities_{_TENANT_ID}_read"
        assert first["body"]["query"]["bool"]["filter"] == _RELATIONSHIP_SCOPE
        assert first["body"]["aggs"]["ids"]["composite"]["sources"] == [
            {"value": {"terms": {"field": "source_id"}}}
        ]
        assert second["body"]["aggs"]["ids"]["composite"]["after"] == {"value": "a-2"}

    def test_update_by_query_version_conflicts_are_logged(self, os_client):
        """conflicts="proceed" skips are silent drops — surface them as warnings."""
        from workers.project_read_plane import search_gateway

        os_client.update_by_query.return_value = {"version_conflicts": 2, "updated": 5}
        with patch.object(search_gateway.logger, "warning") as warn:
            search_gateway.update_endpoint_display(_TENANT_ID, "e-1", "source", {"title": "T"})

        warn.assert_called_once()
        extra = warn.call_args.kwargs["extra"]
        assert extra == {"tenant_id": _TENANT_ID, "version_conflicts": 2}
        # conflicts="proceed" is kept — partial progress with skips surfaced.
        assert os_client.update_by_query.call_args.kwargs["conflicts"] == "proceed"

    def test_update_by_query_no_conflicts_stays_quiet(self, os_client):
        from workers.project_read_plane import search_gateway

        with patch.object(search_gateway.logger, "warning") as warn:
            search_gateway.tombstone_endpoint(_TENANT_ID, "a-1", "source", status="trashed")

        warn.assert_not_called()


class TestResolveBinding:
    """Binding resolution against the NAMESPACE-KEYED metadata mirror
    (``metadata[namespace] = {field: value}`` — the production-alias mirror
    shape pinned in test_metadata_enforcement.py)."""

    def test_top_level_attribute_wins(self):
        from domain.read_plane import resolve_binding

        item = {"name": "Jane", "metadata": {"person-core": {"name": "shadowed"}}}
        assert resolve_binding(item, "name") == "Jane"

    def test_flat_metadata_value_resolves(self):
        """Legacy/loose flat values still resolve before any namespace walk."""
        from domain.read_plane import resolve_binding

        item = {"metadata": {"role": "CEO", "person-core": {"role": "shadowed"}}}
        assert resolve_binding(item, "role") == "CEO"

    def test_dotted_pointer_reaches_namespace_field(self):
        from domain.read_plane import resolve_binding

        item = {"metadata": {"person-core": {"role": "CEO"}}}
        assert resolve_binding(item, "person-core.role") == "CEO"

    def test_namespace_scan_finds_nested_field(self):
        """A bare field binding reaches the namespace-keyed mirror."""
        from domain.read_plane import resolve_binding

        item = {"metadata": {"person-core": {"headshot": "https://img/e-1.jpg"}}}
        assert resolve_binding(item, "headshot") == "https://img/e-1.jpg"

    def test_namespace_scan_same_key_sorted_first_wins(self):
        """Two namespaces carrying the same key → sorted(namespace) order wins."""
        from domain.read_plane import resolve_binding

        item = {
            "metadata": {
                "z-extras": {"role": "from-z"},
                "a-core": {"role": "from-a"},
            }
        }
        assert resolve_binding(item, "role") == "from-a"

    def test_unresolvable_binding_is_none(self):
        from domain.read_plane import resolve_binding

        item = {"metadata": {"person-core": {"role": "CEO"}}}
        assert resolve_binding(item, "missing") is None
        assert resolve_binding(item, "person-core.missing") is None
        assert resolve_binding(item, None) is None
        assert resolve_binding({"metadata": "not-a-dict"}, "role") is None


def _edge_doc(
    relationship_id: str,
    *,
    projected_at: str,
    source_type: str = "person",
    tenant_id: str = _TENANT_ID,
) -> dict:
    """A stored relationship document, as the double holds it."""
    return {
        "tenant_id": tenant_id,
        "document_kind": "relationship",
        "relationship_id": relationship_id,
        "source_type": source_type,
        "projected_at": projected_at,
    }


class _FakeOpenSearch:
    """In-memory OpenSearch double over one physical index of relationship documents.

    Evaluates the query shapes ``content_indexes`` produces (nested ``bool`` with
    ``filter``/``must``/``must_not``/``should``, ``term``, ``range``, ``match_all``), so
    the tenant and kind scoping is exercised rather than assumed.
    """

    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.search_calls: list[tuple[str, dict]] = []

    def put(self, doc: dict) -> None:
        self.docs[f"{doc['tenant_id']}:{doc['relationship_id']}"] = doc

    def ids(self) -> set[str]:
        return set(self.docs)

    def get(self, doc_id: str) -> dict:
        return self.docs[doc_id]

    def index(self, index, id, body):  # noqa: A002 — mirrors the client signature
        self.docs[id] = body

    @classmethod
    def _matches(cls, doc, clause) -> bool:
        if "match_all" in clause:
            return True
        if "term" in clause:
            return all(doc.get(f) == v for f, v in clause["term"].items())
        if "range" in clause:
            for field, cond in clause["range"].items():
                lt = cond.get("lt")
                if lt is not None and not (doc.get(field) or "") < lt:
                    return False
            return True
        if "bool" in clause:
            b = clause["bool"]
            musts = list(b.get("filter", [])) + list(b.get("must", []))
            if not all(cls._matches(doc, c) for c in musts):
                return False
            if any(cls._matches(doc, c) for c in b.get("must_not", [])):
                return False
            should = b.get("should", [])
            return not should or any(cls._matches(doc, c) for c in should)
        raise AssertionError(f"unsupported clause {clause}")

    def _hits(self, body) -> list[dict]:
        query = body.get("query", {"match_all": {}})
        return [
            {"_source": doc, "_id": doc_id, "sort": [doc.get("relationship_id")]}
            for doc_id, doc in sorted(self.docs.items(), key=lambda kv: kv[1]["relationship_id"])
            if self._matches(doc, query)
        ]

    def search(self, index, body):
        self.search_calls.append((index, body))
        hits = self._hits(body)
        after = (body.get("search_after") or [None])[0]
        if after is not None:
            hits = [h for h in hits if h["sort"][0] > after]
        hits = hits[: body.get("size", 10)]
        return {"hits": {"hits": hits, "total": {"value": len(hits)}}}

    def delete_by_query(self, index, body, **_params):
        doomed = [h["_id"] for h in self._hits(body)]
        for doc_id in doomed:
            self.docs.pop(doc_id, None)
        return {"deleted": len(doomed)}


class TestNPlusOnePin:
    """N+1 pin: ONE search returns render-ready rows; zero entity reads after."""

    def test_one_query_returns_render_ready_rows(self, mock_repository, lambda_context):
        from workers.project_read_plane.handler import handler

        from shared_utilities import content_indexes
        from shared_utilities.content_indexes import DocumentKind, Family

        fake_os = _FakeOpenSearch()
        with patch("workers.project_read_plane.search_gateway._get_client", return_value=fake_os):
            # ── Projection phase: N=3 relationships arrive as events ─────
            rows = {
                "rel-1": _forward_row("rel-1", "e-page", "e-t1"),
                "rel-2": _forward_row("rel-2", "e-page", "e-t2"),
                "rel-3": _forward_row("rel-3", "e-page", "e-t3"),
            }
            mock_repository.get_relationship.side_effect = lambda _t, _s, rid: rows[rid]
            mock_repository.get.side_effect = lambda _t, eid: _entity_item(eid, f"Name-{eid}")
            mock_repository.get_entity_type_by_slug.return_value = _person_type_row()

            envelopes = [
                _envelope(
                    "RelationshipCreated",
                    {"tenant_id": _TENANT_ID, "relationship_id": rid, "source_id": "e-page"},
                )
                for rid in rows
            ]
            result = handler(_make_sqs_event(envelopes), lambda_context)
            assert result["batchItemFailures"] == []
            assert len(fake_os.docs) == 3

            # ── Read phase: the outgoing-section query, ONE search ───
            mock_repository.reset_mock()
            mock_repository.get.side_effect = None
            response = content_indexes.search(
                fake_os,
                Family.ENTITIES,
                DocumentKind.RELATIONSHIP,
                tenant=_TENANT_ID,
                body={"query": {"bool": {"filter": [{"term": {"source_id": "e-page"}}]}}},
                lifecycle=False,
            )

        hits = response["hits"]["hits"]
        assert len(hits) == 3
        # Render-ready: every row carries the counterpart's display fields —
        # no per-row hydration required.
        for hit in hits:
            target_display = hit["_source"]["target_display"]
            assert target_display["title"].startswith("Name-")
            assert target_display["subtitle"] is not None
            assert target_display["type"] == "person"
            assert target_display["tombstone"] is False
            assert hit["_source"]["relationship_type"] == "memberOf"
        # Exactly ONE search served the section...
        assert len(fake_os.search_calls) == 1
        # ...and the read phase issued ZERO entity reads (no hydration).
        assert mock_repository.get.call_count == 0
        assert mock_repository.get_relationship.call_count == 0
        assert mock_repository.get_entity_type_by_slug.call_count == 0
        assert mock_repository.method_calls == []


class TestBlockPresentationUpdated:
    """The diff gate: a presentation PATCH sweeps ONLY when a display role moved.

    The sweep is one read + one index write per entity of the type, so an
    icon/colour/plural/columns edit — which changes nothing a display sub-doc
    is built from — must not trigger it. The diff is EVENT-internal
    (`previous_presentation` rides the event) so it cannot race the catalog
    worker consuming the same event on another queue.
    """

    def _detail(self, previous: dict, current: dict) -> dict:
        return {
            "tenant_id": _TENANT_ID,
            "block_id": "blk-person",
            "namespace": "entity.person",
            "scope": "entity",
            "display_name": "Person",
            "status": "active",
            "presentation": current,
            "previous_presentation": previous,
            "updated_at": "2026-09-08T01:00:00+00:00",
        }

    def test_a_moved_title_field_sweeps_the_type(
        self, mock_repository, mock_gateway, lambda_context
    ):
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.side_effect = [iter(["e-1"]), iter([])]
        mock_repository.get.return_value = _entity_item("e-1", "Jane")

        detail = self._detail(
            previous={"icon": "user", "title_field": "name"},
            current={"icon": "user", "title_field": "fullName"},
        )
        result = handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", detail, "media-lake.schema")]),
            lambda_context,
        )
        assert result["batchItemFailures"] == []
        mock_gateway.update_endpoint_display.assert_called_once()

    def test_a_superseded_event_does_not_re_apply_its_old_bindings(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """Redelivery guard: the sweep binds from the EVENT, so a stale one must not run.

        `_refresh_type_display` deliberately binds from the event's own presentation, which
        is what keeps it clear of the cross-queue race with the catalog worker — and also
        what let a redelivered older event re-apply its old title/subtitle/thumbnail to
        every entity of the type, where it stayed until the next event.

        The watermark is this worker's OWN `display_swept_at`: reading the catalog
        consumer's stamp instead only rejects a stale event once THAT worker is ahead, and
        the two run on separate queues.
        """
        from workers.project_read_plane.handler import handler

        mock_repository.display_sweep_watermark.return_value = "2026-09-09T01:00:00.000000Z"
        detail = self._detail(
            previous={"icon": "user", "title_field": "name"},
            current={"icon": "user", "title_field": "fullName"},
        )
        result = handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", detail, "media-lake.schema")]),
            lambda_context,
        )
        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()
        mock_gateway.update_endpoint_display.assert_not_called()

    def test_an_event_newer_than_the_projection_still_sweeps(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """The guard must not swallow the ordinary case it sits in front of."""
        from workers.project_read_plane.handler import handler

        mock_repository.display_sweep_watermark.return_value = "2026-09-01T01:00:00.000000Z"
        mock_gateway.iter_distinct_ids.side_effect = [iter(["e-1"]), iter([])]
        mock_repository.get.return_value = _entity_item("e-1", "Jane")

        detail = self._detail(
            previous={"icon": "user", "title_field": "name"},
            current={"icon": "user", "title_field": "fullName"},
        )
        result = handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", detail, "media-lake.schema")]),
            lambda_context,
        )
        assert result["batchItemFailures"] == []
        mock_gateway.update_endpoint_display.assert_called_once()

    def test_an_icon_only_edit_sweeps_nothing(self, mock_repository, mock_gateway, lambda_context):
        from workers.project_read_plane.handler import handler

        detail = self._detail(
            previous={"icon": "user", "title_field": "name", "list_columns": ["name"]},
            current={"icon": "star", "title_field": "name", "list_columns": ["name", "role"]},
        )
        result = handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", detail, "media-lake.schema")]),
            lambda_context,
        )
        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()
        mock_gateway.update_endpoint_display.assert_not_called()

    def test_a_malformed_event_fails_open_and_sweeps(
        self, mock_repository, mock_gateway, lambda_context
    ):
        """No `previous_presentation` → sweep: a redundant sweep is recoverable,
        a silently stale display is not."""
        from workers.project_read_plane.handler import handler

        mock_gateway.iter_distinct_ids.side_effect = [iter([]), iter([])]
        detail = self._detail(previous={}, current={"title_field": "name"})
        del detail["previous_presentation"]
        result = handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", detail, "media-lake.schema")]),
            lambda_context,
        )
        assert result["batchItemFailures"] == []
        assert mock_gateway.iter_distinct_ids.called

    def test_a_non_active_block_does_not_sweep(self, mock_repository, mock_gateway, lambda_context):
        """A deprecating PATCH can carry presentation, and the sweep must not run.

        `status` and `presentation` are independent branches of one PATCH, so a single
        request can withdraw a block AND change its labels. The catalog consumer ignores
        that event so it cannot resurrect a deleted row; here the argument is cost —
        re-displaying every entity of a type being withdrawn is the expensive work the
        diff gate exists to avoid. Pinned so the two consumers cannot drift apart.
        """
        from workers.project_read_plane.handler import handler

        detail = self._detail(
            previous={"title_field": "name"},
            current={"title_field": "fullName"},
        )
        detail["status"] = "deprecated"
        result = handler(
            _make_sqs_event([_envelope("BlockPresentationUpdated", detail, "media-lake.schema")]),
            lambda_context,
        )
        assert result["batchItemFailures"] == []
        mock_gateway.iter_distinct_ids.assert_not_called()
        mock_gateway.update_endpoint_display.assert_not_called()

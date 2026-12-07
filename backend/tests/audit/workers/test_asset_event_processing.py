"""Validate the audit pipeline correctly processes all 14 asset event types.

Tests that _build_activity_document() correctly extracts actor, resource, and
action from each asset event type, using realistic payloads matching what
publish_event() produces (including envelope fields).

"""

import pytest

from audit.workers.index_audit_events.models import IntegrationAuditRecord
from audit.workers.index_audit_events.search_gateway import (
    _build_activity_document,
    _extract_action_type,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_asset_record(
    detail_type: str,
    *,
    asset_id: str = "a-test-asset-001",
    performed_by: str = "user-actor-42",
    extra_detail: dict | None = None,
) -> IntegrationAuditRecord:
    """Build an IntegrationAuditRecord simulating what publish_event() produces.

    publish_event() injects envelope fields (event_id, timestamp, correlation_id,
    performed_by, tenant_id) into the detail dict and strips source/detail_type
    from it. This helper replicates that shape.
    """
    detail = {
        # Envelope fields injected by publish_event — snake_case per
        #
        "event_id": "evt-uuid-1234",
        "timestamp": "2025-06-15T10:30:00Z",
        "correlation_id": "corr-abc-789",
        "performed_by": performed_by,
        "tenant_id": "tenant-t100",
        # Domain event fields (asset_id is the standard field)
        "asset_id": asset_id,
    }
    if extra_detail:
        detail.update(extra_detail)

    return IntegrationAuditRecord(
        event_id="evt-uuid-1234",
        tenant_id="tenant-t100",
        source="media-lake.assets",
        detail_type=detail_type,
        detail=detail,
        timestamp="2025-06-15T10:30:00Z",
        expires_at=1_900_000_000,
    )


# ===================================================================
# All 14 asset event types — actor, resource, action extraction
# ===================================================================


class TestAssetEventProcessing:
    """Validate _build_activity_document() for all 14 asset event types."""

    # ---------------------------------------------------------------
    # 1. AssetCreated
    # ---------------------------------------------------------------

    def test_asset_created_extracts_actor(self):
        """Actor from performed_by."""
        record = _make_asset_record(
            "AssetCreated",
            extra_detail={
                "created_by": "user-creator",
                "inventory_id": "inv-1",
                "asset_type": "image",
            },
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"

    def test_asset_created_extracts_resource(self):
        """Resource from asset_id."""
        record = _make_asset_record("AssetCreated", asset_id="a-new-asset")
        doc = _build_activity_document(record)
        assert doc["resource_id"] == "a-new-asset"

    def test_asset_created_action_type(self):
        """AssetCreated → created."""
        record = _make_asset_record("AssetCreated")
        doc = _build_activity_document(record)
        assert doc["action_type"] == "created"

    def test_asset_created_resource_type(self):
        """Source maps to 'asset'."""
        record = _make_asset_record("AssetCreated")
        doc = _build_activity_document(record)
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 2. AssetMetadataUpdated
    # ---------------------------------------------------------------

    def test_asset_metadata_updated(self):
        record = _make_asset_record(
            "AssetMetadataUpdated",
            extra_detail={"updated_fields": ["title", "tags"], "updated_by": "user-editor"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "updated"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 3. AssetVersionCreated
    # ---------------------------------------------------------------

    def test_asset_version_created(self):
        record = _make_asset_record(
            "AssetVersionCreated",
            extra_detail={"version_number": "2.0", "changelog": "Updated content"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "created"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 4. AssetFileReplaced
    # ---------------------------------------------------------------

    def test_asset_file_replaced(self):
        """AssetFileReplaced → replaced."""
        record = _make_asset_record(
            "AssetFileReplaced",
            extra_detail={
                "previous_version": 1,
                "new_version": 2,
                "content_hash": "sha256:abc",
                "replaced_by": "user-replacer",
            },
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "replaced"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 5. AssetMovedToTrash
    # ---------------------------------------------------------------

    def test_asset_moved_to_trash(self):
        """No direct suffix match, falls back."""
        record = _make_asset_record(
            "AssetMovedToTrash",
            extra_detail={"previous_status": "active", "deleted_by": "user-deleter"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        # "Trash" is not in _ACTION_SUFFIX_MAP, falls back to "updated"
        assert doc["action_type"] == "updated"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 6. AssetRestoredFromTrash
    # ---------------------------------------------------------------

    def test_asset_restored_from_trash(self):
        """No direct suffix match, falls back."""
        record = _make_asset_record(
            "AssetRestoredFromTrash",
            extra_detail={"restored_status": "active", "restored_by": "user-restorer"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        # "Trash" is not in _ACTION_SUFFIX_MAP, falls back to "updated"
        assert doc["action_type"] == "updated"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 7. AssetPermanentlyDeleted
    # ---------------------------------------------------------------

    def test_asset_permanently_deleted(self):
        """AssetPermanentlyDeleted → deleted."""
        record = _make_asset_record(
            "AssetPermanentlyDeleted",
            extra_detail={"purge_type": "automatic", "components_purged": 3},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "deleted"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 8. AssetStorageStatusChanged
    # ---------------------------------------------------------------

    def test_asset_storage_status_changed(self):
        """'Changed' maps to 'changed'."""
        record = _make_asset_record(
            "AssetStorageStatusChanged",
            extra_detail={"storage_status": "archived", "updated_by": "user-ops"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "changed"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 9. AssetStorageClassChanged
    # ---------------------------------------------------------------

    def test_asset_storage_class_changed(self):
        """'Changed' maps to 'changed'."""
        record = _make_asset_record(
            "AssetStorageClassChanged",
            extra_detail={"storage_class": "GLACIER", "transition_source": "lifecycle"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "changed"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 10. AssetComponentAdded
    # ---------------------------------------------------------------

    def test_asset_component_added(self):
        """AssetComponentAdded → added."""
        record = _make_asset_record(
            "AssetComponentAdded",
            extra_detail={"component_id": "comp-1", "component_type": "thumbnail"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "added"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 11. AssetComponentRemoved
    # ---------------------------------------------------------------

    def test_asset_component_removed(self):
        """AssetComponentRemoved → removed."""
        record = _make_asset_record(
            "AssetComponentRemoved",
            extra_detail={"component_id": "comp-1"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "removed"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 12. AssetReferenceAdded
    # ---------------------------------------------------------------

    def test_asset_reference_added(self):
        """AssetReferenceAdded → added."""
        record = _make_asset_record(
            "AssetReferenceAdded",
            extra_detail={"referenced_asset_id": "a-ref-99", "reference_type": "derived_from"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "added"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 13. AssetReferenceRemoved
    # ---------------------------------------------------------------

    def test_asset_reference_removed(self):
        """AssetReferenceRemoved → removed."""
        record = _make_asset_record(
            "AssetReferenceRemoved",
            extra_detail={"referenced_asset_id": "a-ref-99"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "user-actor-42"
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "removed"
        assert doc["resource_type"] == "asset"

    # ---------------------------------------------------------------
    # 14. AssetOrphaned
    # ---------------------------------------------------------------

    def test_asset_orphaned(self):
        """AssetOrphaned → orphaned."""
        record = _make_asset_record(
            "AssetOrphaned",
            extra_detail={"former_connector_id": "conn-old"},
        )
        doc = _build_activity_document(record)
        # AssetOrphaned may not have a performed_by — test system fallback
        assert doc["resource_id"] == "a-test-asset-001"
        assert doc["action_type"] == "orphaned"
        assert doc["resource_type"] == "asset"


# ===================================================================
# Actor extraction from performed_by envelope field
# ===================================================================


class TestActorExtraction:
    """Verify actor IDs are extracted from the performed_by envelope field."""

    def test_performed_by_takes_priority(self):
        """performed_by (injected by publish_event) wins over domain-level actor fields."""
        record = _make_asset_record(
            "AssetCreated",
            performed_by="envelope-user",
            extra_detail={"created_by": "domain-user"},
        )
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "envelope-user"

    def test_falls_back_to_domain_actor_when_no_performed_by(self):
        """When performed_by is absent, falls back to domain-level actor fields."""
        record = _make_asset_record("AssetCreated")
        # Remove performed_by from detail to simulate missing envelope field
        record.detail.pop("performed_by", None)
        record.detail["created_by"] = "fallback-creator"
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "fallback-creator"

    def test_system_default_when_no_actor_fields(self):
        """When no actor fields present, defaults to 'system'."""
        record = _make_asset_record("AssetOrphaned")
        record.detail.pop("performed_by", None)
        doc = _build_activity_document(record)
        assert doc["actor_id"] == "system"


# ===================================================================
# Resource ID extraction from asset_id field
# ===================================================================


class TestResourceIdExtraction:
    """Verify resource IDs are extracted from the asset_id field.

    After the snake_case refactor every EventBridge envelope emits snake_case keys only,
    so the camelCase ``assetId`` fallback has been removed.

    """

    def test_asset_id_snake_case(self):
        """asset_id (snake_case from dataclass) is extracted."""
        record = _make_asset_record("AssetCreated", asset_id="a-snake-case")
        doc = _build_activity_document(record)
        assert doc["resource_id"] == "a-snake-case"


# ===================================================================
# Action type semantic mapping
# ===================================================================


class TestActionTypeSemantics:
    """Verify action types are semantically meaningful for asset events."""

    @pytest.mark.parametrize(
        "detail_type,expected_action",
        [
            ("AssetCreated", "created"),
            ("AssetMetadataUpdated", "updated"),
            ("AssetVersionCreated", "created"),
            ("AssetFileReplaced", "replaced"),
            ("AssetPermanentlyDeleted", "deleted"),
            ("AssetComponentAdded", "added"),
            ("AssetComponentRemoved", "removed"),
            ("AssetReferenceAdded", "added"),
            ("AssetReferenceRemoved", "removed"),
            ("AssetOrphaned", "orphaned"),
            # These now map to "changed" because "Changed" is in _ACTION_SUFFIX_MAP
            ("AssetStorageStatusChanged", "changed"),
            ("AssetStorageClassChanged", "changed"),
            # These fall back to "updated" because "Trash" is not in _ACTION_SUFFIX_MAP
            ("AssetMovedToTrash", "updated"),
            ("AssetRestoredFromTrash", "updated"),
        ],
    )
    def test_action_type_mapping(self, detail_type: str, expected_action: str):
        """Each asset event type maps to a semantically meaningful action."""
        assert _extract_action_type(detail_type) == expected_action


# ===================================================================
# Activity document completeness
# ===================================================================


class TestActivityDocumentCompleteness:
    """Verify activity documents contain all required fields."""

    REQUIRED_FIELDS = {
        "event_id",
        "tenant_id",
        "actor_id",
        "actor_type",
        "action_type",
        "resource_id",
        "resource_type",
        "source",
        "detail_type",
        "outcome",
        "description",
        "metadata",
        "timestamp",
        "ingested_at",
    }

    @pytest.mark.parametrize(
        "detail_type",
        [
            "AssetCreated",
            "AssetMetadataUpdated",
            "AssetVersionCreated",
            "AssetFileReplaced",
            "AssetMovedToTrash",
            "AssetRestoredFromTrash",
            "AssetPermanentlyDeleted",
            "AssetStorageStatusChanged",
            "AssetStorageClassChanged",
            "AssetComponentAdded",
            "AssetComponentRemoved",
            "AssetReferenceAdded",
            "AssetReferenceRemoved",
            "AssetOrphaned",
        ],
    )
    def test_all_required_fields_present(self, detail_type: str):
        """Every asset event type produces a complete activity document."""
        record = _make_asset_record(detail_type)
        doc = _build_activity_document(record)
        assert self.REQUIRED_FIELDS.issubset(doc.keys()), (
            f"Missing fields for {detail_type}: {self.REQUIRED_FIELDS - doc.keys()}"
        )
        assert doc["source"] == "media-lake.assets"
        assert doc["detail_type"] == detail_type

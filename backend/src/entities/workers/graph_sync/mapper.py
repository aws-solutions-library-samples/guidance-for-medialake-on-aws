"""Event mapper for GraphSyncWorker.

Maps EventBridge detail-type strings to handler method names and provides
payload extraction and validation helpers for graph sync event processing.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

logger = Logger()

# ---------------------------------------------------------------------------
# Supported event types (14 total)
# ---------------------------------------------------------------------------

GRAPH_SYNC_EVENT_TYPES: list[str] = [
    "AssetCreated",
    "AssetUpdated",
    "AssetPermanentlyDeleted",
    "EntityCreated",
    "EntityUpdated",
    "EntityDeleted",
    "EntityMerged",
    "RelationshipCreated",
    "RelationshipUpdated",
    "RelationshipDeleted",
    "AssetRelationshipCreated",
    "AssetRelationshipDeleted",
    "AssetRelationshipAdded",
    "AssetRelationshipRemoved",
    "CollectionMemberAdded",
    "CollectionMemberRemoved",
    "ComponentCreated",
    "ComponentDeleted",
]

# ---------------------------------------------------------------------------
# Event type → handler method name mapping
# ---------------------------------------------------------------------------

EVENT_TYPE_TO_HANDLER: dict[str, str] = {
    "AssetCreated": "_handle_asset_created",
    "AssetUpdated": "_handle_asset_updated",
    "AssetPermanentlyDeleted": "_handle_asset_deleted",
    "EntityCreated": "_handle_entity_created",
    "EntityUpdated": "_handle_entity_updated",
    "EntityDeleted": "_handle_entity_deleted",
    "EntityMerged": "_handle_entity_merged",
    "RelationshipCreated": "_handle_relationship_created",
    "RelationshipUpdated": "_handle_relationship_updated",
    "RelationshipDeleted": "_handle_relationship_deleted",
    "AssetRelationshipCreated": "_handle_asset_relationship_created",
    "AssetRelationshipDeleted": "_handle_asset_relationship_deleted",
    # Asset -> ASSET, from the assets service. Distinct from the two above, which are
    # asset -> ENTITY from the entities service.
    "AssetRelationshipAdded": "_handle_asset_to_asset_relationship_added",
    "AssetRelationshipRemoved": "_handle_asset_to_asset_relationship_removed",
    "CollectionMemberAdded": "_handle_collection_member_added",
    "CollectionMemberRemoved": "_handle_collection_member_removed",
    "ComponentCreated": "_handle_component_created",
    "ComponentDeleted": "_handle_component_deleted",
}

# Valid event sources for graph sync events
VALID_EVENT_SOURCES: frozenset[str] = frozenset(
    {
        "media-lake.entities",
        "media-lake.assets",
        "media-lake.collections",
    }
)


# ---------------------------------------------------------------------------
# Payload extraction and validation helpers
# ---------------------------------------------------------------------------


class EventValidationError(Exception):
    """Raised when an event payload fails validation."""

    def __init__(self, message: str, *, event_id: str | None = None) -> None:
        self.event_id = event_id
        super().__init__(message)


def extract_event_envelope(record_body: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Extract detail-type, source, and detail from an EventBridge envelope.

    Args:
        record_body: Parsed JSON body from an SQS record containing an
            EventBridge event envelope.

    Returns:
        Tuple of (detail_type, source, detail).

    Raises:
        EventValidationError: If required fields are missing or invalid.
    """
    event_id = record_body.get("id", "unknown")

    detail_type = record_body.get("detail-type")
    if not detail_type:
        raise EventValidationError(
            "Missing 'detail-type' in event envelope",
            event_id=event_id,
        )

    source = record_body.get("source", "")
    detail = record_body.get("detail")

    if detail is None or not isinstance(detail, dict):
        raise EventValidationError(
            f"Missing or invalid 'detail' in event envelope for {detail_type}",
            event_id=event_id,
        )

    return detail_type, source, detail


def validate_event_payload(
    detail_type: str,
    detail: dict[str, Any],
    *,
    event_id: str | None = None,
) -> str:
    """Validate the event payload and extract tenant_id.

    Args:
        detail_type: The EventBridge detail-type string.
        detail: The event detail dict.
        event_id: Optional event ID for error context.

    Returns:
        The validated tenant_id string.

    Raises:
        EventValidationError: If tenant_id is missing or detail-type is unsupported.
    """
    tenant_id = detail.get("tenant_id")
    if not tenant_id:
        raise EventValidationError(
            f"Missing 'tenant_id' in event detail for {detail_type}",
            event_id=event_id,
        )

    if detail_type not in EVENT_TYPE_TO_HANDLER:
        raise EventValidationError(
            f"Unsupported event type: {detail_type}",
            event_id=event_id,
        )

    return tenant_id


def get_handler_name(detail_type: str) -> str | None:
    """Look up the handler method name for a given detail-type.

    Args:
        detail_type: The EventBridge detail-type string.

    Returns:
        The handler method name, or None if the event type is not supported.
    """
    return EVENT_TYPE_TO_HANDLER.get(detail_type)


def is_supported_event_type(detail_type: str) -> bool:
    """Check whether a detail-type is in the supported event types list."""
    return detail_type in EVENT_TYPE_TO_HANDLER

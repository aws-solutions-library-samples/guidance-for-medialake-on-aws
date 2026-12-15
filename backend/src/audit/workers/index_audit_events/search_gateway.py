"""OpenSearch adapter for audit events — dual-write to audit-logs and activity-logs."""

import os
from datetime import UTC, datetime
from typing import Any

from domain.exceptions import FgacDenialError, OpenSearchError

try:
    from .models import IntegrationAuditRecord
except ImportError:
    from models import IntegrationAuditRecord  # type: ignore[no-redef]

from opensearchpy.exceptions import AuthorizationException, OpenSearchException

AUDIT_LOGS_WRITE_ALIAS = os.environ.get("AUDIT_LOGS_WRITE_ALIAS", "audit-logs-write")
ACTIVITY_LOGS_WRITE_ALIAS = os.environ.get("ACTIVITY_LOGS_WRITE_ALIAS", "activity-logs-write")

# ---------------------------------------------------------------------------
# Action-type suffix mapping: detail_type trailing word → action string
# ---------------------------------------------------------------------------
_ACTION_SUFFIX_MAP: dict[str, str] = {
    "Created": "created",
    "Updated": "updated",
    "Changed": "changed",
    "Deleted": "deleted",
    "Added": "added",
    "Removed": "removed",
    "Restored": "restored",
    # Collections lifecycle (contracts/events/collection-*.schema.json)
    "Recovered": "recovered",
    "Purged": "purged",
    "Moved": "moved",
    "Granted": "granted",
    "Revoked": "revoked",
    "Replaced": "replaced",
    "Activated": "activated",
    "Deactivated": "deactivated",
    "Failed": "failed",
    "Started": "started",
    "Completed": "completed",
    "Cancelled": "cancelled",
    "Requested": "requested",
    "Enabled": "enabled",
    "Disabled": "disabled",
    "Orphaned": "orphaned",
    "Reset": "reset",
    "Detected": "detected",
}

# ---------------------------------------------------------------------------
# Source-to-resource-type mapping: EventBridge source → resource type
# ---------------------------------------------------------------------------
_COLLECTIONS_SOURCE = "media-lake.collections"

_SOURCE_RESOURCE_MAP: dict[str, str] = {
    "media-lake.assets": "asset",
    _COLLECTIONS_SOURCE: "collection",
    "media-lake.teams": "team",
    "media-lake.users": "user",
    "media-lake.connectors": "connector",
    "media-lake.indexes": "search-index",
    "media-lake.pipelines": "pipeline",
    "media-lake.schema": "schema",
    "media-lake.permissions": "permission",
    "media-lake.audit": "audit",
    "media-lake.integrations": "integration",
    "media-lake.models": "model",
    "media-lake.notifications": "notification",
    "media-lake.config": "config",
}

# ---------------------------------------------------------------------------
# Keys excluded from the metadata catch-all (already extracted as first-class fields)
# ---------------------------------------------------------------------------
# After the snake_case refactor all EventBridge envelopes emit snake_case keys
# only, so the set contains
# snake_case names only.
_EXCLUDED_METADATA_KEYS: set[str] = {
    # Envelope fields (snake_case from shared-utilities publish_event())
    "performed_by",
    "event_id",
    "tenant_id",
    "correlation_id",
    "timestamp",
    # Actor fields (snake_case from domain event dataclasses)
    "created_by",
    "updated_by",
    "deleted_by",
    "added_by",
    "removed_by",
    "restored_by",
    "granted_by",
    "revoked_by",
    "replaced_by",
    "enabled_by",
    "disabled_by",
    "initiated_by",
    "cancelled_by",
    "actor_id",
    "user_id",
    # Resource ID fields (snake_case from domain events)
    "resource_id",
    "asset_id",
    "collection_id",
    "team_id",
    "pipeline_id",
    "connector_id",
    "index_id",
    # Other first-class activity document fields
    "actor_type",
    "outcome",
    "description",
    "ip_address",
    "user_agent",
}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get_client():
    from opensearch_client import get_client

    return get_client()


def _extract_action_type(detail_type: str) -> str:
    """Derive action_type from the trailing word of detail_type.

    E.g. ``"AssetCreated"`` → ``"created"``, ``"PipelineExecutionFailed"`` → ``"failed"``.
    Falls back to ``"updated"`` for unrecognised suffixes.
    """
    for suffix, action in _ACTION_SUFFIX_MAP.items():
        if detail_type.endswith(suffix):
            return action
    return "updated"


def _extract_resource_type(source: str) -> str:
    """Map an EventBridge source to a resource type string.

    Falls back to ``"unknown"`` for unrecognised sources.
    """
    return _SOURCE_RESOURCE_MAP.get(source, "unknown")


def _build_activity_document(record: IntegrationAuditRecord) -> dict:
    """Extract structured activity-log fields from a raw audit record.

    Returns a dict containing all 14 required activity-logs template fields.

    After the snake_case refactor every EventBridge envelope emits snake_case keys only, so
    this function no longer needs camelCase fallbacks.
    """
    detail = record.detail
    now = datetime.now(UTC).isoformat()

    return {
        "event_id": record.event_id,
        "tenant_id": record.tenant_id,
        "actor_id": (
            detail.get("performed_by")
            or detail.get("actor_id")
            or detail.get("created_by")
            or detail.get("updated_by")
            or detail.get("deleted_by")
            or detail.get("added_by")
            or detail.get("removed_by")
            or detail.get("restored_by")
            or detail.get("granted_by")
            or detail.get("revoked_by")
            or detail.get("replaced_by")
            or detail.get("enabled_by")
            or detail.get("disabled_by")
            or detail.get("initiated_by")
            or detail.get("cancelled_by")
            or detail.get("user_id")
            or "system"
        ),
        "actor_type": detail.get("actor_type") or "user",
        "action_type": _extract_action_type(record.detail_type),
        "resource_id": (
            detail.get("resource_id")
            # A collection's item events carry the item's ``asset_id`` too; the resource
            # the event is about is the collection.
            or (detail.get("collection_id") if record.source == _COLLECTIONS_SOURCE else None)
            or detail.get("asset_id")
            or detail.get("collection_id")
            or detail.get("team_id")
            or detail.get("pipeline_id")
            or detail.get("connector_id")
            or detail.get("index_id")
            or detail.get("user_id")
            or detail.get("id")
            or ""
        ),
        "resource_type": _extract_resource_type(record.source),
        "source": record.source,
        "detail_type": record.detail_type,
        "outcome": detail.get("outcome", "success"),
        "description": detail.get(
            "description",
            f"{record.detail_type} by "
            f"{detail.get('performed_by') or detail.get('created_by') or 'system'}",
        ),
        "metadata": {k: v for k, v in detail.items() if k not in _EXCLUDED_METADATA_KEYS},
        "timestamp": record.timestamp,
        "ingested_at": now,
        "ip_address": detail.get("ip_address"),
        "user_agent": detail.get("user_agent"),
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def index_audit_event(record: IntegrationAuditRecord) -> None:
    """Index a raw audit event envelope into the audit-logs write alias.

    Uses ``record.event_id`` as the document ID (idempotent).
    """
    # Promote the two commonly-filtered attributes (actor + severity)
    # from the nested `detail` up to TOP-LEVEL document fields. The audit query
    # gateway filters on top-level `performed_by`/`severity` (+ `.keyword`); leaving
    # them only inside `detail` made those filters silently match nothing.
    detail = record.detail if isinstance(record.detail, dict) else {}
    performed_by = detail.get("performed_by")
    severity = detail.get("severity")
    try:
        body: dict[str, Any] = {
            "event_id": record.event_id,
            "tenant_id": record.tenant_id,
            "source": record.source,
            "detail_type": record.detail_type,
            "detail": record.detail,
            "timestamp": record.timestamp,
            "ingested_at": datetime.now(UTC).isoformat(),
            "source_region": record.source_region,
            "source_account_id": record.source_account_id,
        }
        if performed_by is not None:
            body["performed_by"] = performed_by
        if severity is not None:
            body["severity"] = severity
        _get_client().index(
            index=AUDIT_LOGS_WRITE_ALIAS,
            id=record.event_id,
            body=body,
        )
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e


def index_activity_event(record: IntegrationAuditRecord) -> None:
    """Index a structured activity document into the activity-logs write alias.

    Uses ``act-{record.event_id}`` as the document ID to prevent collision
    with audit-logs documents.
    """
    try:
        _get_client().index(
            index=ACTIVITY_LOGS_WRITE_ALIAS,
            id=f"act-{record.event_id}",
            body=_build_activity_document(record),
        )
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e

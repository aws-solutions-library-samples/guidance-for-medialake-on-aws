"""The connector lifecycle events: what each one says about the connector.

Every lifecycle event (``ConnectorCreated``, ``ConnectorUpdated``, ``ConnectorEnabled``,
``ConnectorDisabled``, ``ConnectorDeleted``) carries the connector's whole state after
the change, not a diff, so a consumer that builds a projection (the assets domain's
storage roots, uploads' intake targets) needs nothing but the events: it applies an
event only if its ``config_rev`` is newer than the one it holds.

Business fields are snake_case (cross-domain detail). ``connectorId`` and the camelCase
envelope (``eventId``, ``tenantId``, ``performedBy``, ``version: "2.0"``) are kept for
existing readers. Credentials are never included: ``iam_role_arn`` and the external id
stay in the connectors domain.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SOURCE = "media-lake.connectors"

CREATED = "ConnectorCreated"
UPDATED = "ConnectorUpdated"
ENABLED = "ConnectorEnabled"
DISABLED = "ConnectorDisabled"
DELETED = "ConnectorDeleted"
LIFECYCLE_EVENTS = frozenset({CREATED, UPDATED, ENABLED, DISABLED, DELETED})

#: Record ``status`` -> whether the connector accepts new objects.
_INGEST_STATE = {
    "active": "enabled",
    "syncing": "enabled",
    "error": "enabled",
    # Being built: no worker exists yet, so nothing may be taken in.
    "provisioning": "paused",
    "inactive": "paused",
    "deleted": "deleted",
}


def ingest_state_of(status: str | None) -> str:
    """``enabled``, ``paused`` or ``deleted``: the intake state a status means."""
    return _INGEST_STATE.get(str(status or ""), "paused")


def ingest_state_of_record(record: Mapping[str, Any]) -> str:
    """The intake state the record means.

    The same as :func:`ingest_state_of`, except that a connector in ``error`` that has no
    worker (its provisioning failed) accepts nothing: ``error`` stays ``enabled`` for a
    running connector whose health alarmed, because its worker still ingests.
    """
    status = record.get("status")
    if status == "error" and not record.get("lambda_function_name"):
        return "paused"
    return ingest_state_of(status)


def _setting(record: Mapping[str, Any], declared: str, legacy: str) -> Any:
    """A declared setting from ``config``, else the field a pre-settings record carries."""
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    value = config.get(declared)
    return value if value is not None else record.get(legacy)


def _storage(record: Mapping[str, Any]) -> dict[str, Any] | None:
    if record.get("connector_type", "s3") != "s3":
        return None
    # The S3 type's declared settings (``config``); the top-level fields of a record
    # written before settings were declared.
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    storage = {
        "provider": "s3",
        "bucket": config.get("bucketName") or record.get("bucket_name") or "",
        "region": config.get("bucketRegion") or record.get("bucket_region") or "",
        "prefix": config.get("prefix") or record.get("prefix") or "",
        "ownership": (
            record.get("ownership")
            if record.get("ownership") == "managed"
            else record.get("bucket_ownership") or "customer"
        ),
        # The account that owns the bucket when it is not this deployment's.
        "account_id": record.get("deployment_account_id") or None,
        "deployment_region": record.get("deployment_region") or None,
    }
    return {k: v for k, v in storage.items() if v is not None}


def connector_event_detail(
    detail_type: str,
    record: Mapping[str, Any],
    *,
    performed_by: str,
    correlation_id: str = "",
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The detail of a lifecycle event, from the connector record after the change."""
    if detail_type not in LIFECYCLE_EVENTS:
        raise ValueError(f"{detail_type} is not a connector lifecycle event")
    connector_id = str(record["connector_id"])
    tenant_id = str(record["tenant_id"])
    detail: dict[str, Any] = {
        "connector_id": connector_id,
        "tenant_id": tenant_id,
        # A record written before revisions existed has no config_rev; it is the
        # connector's first revision. Publishing 0 made the assets projection refuse it
        # ("config_rev >= 1 are required"), so such a connector never got a storage
        # root and every upload to it was deferred ROOT_NOT_ACCEPTING.
        "config_rev": int(record.get("config_rev") or 0) or 1,
        "connector_type": record.get("connector_type", "s3"),
        "name": record.get("name") or "",
        "status": record.get("status") or "",
        "ingest_state": ingest_state_of_record(record),
        "storage": _storage(record),
        "upload_permission": _setting(record, "uploadPermission", "upload_permission")
        or "read_only",
        "prefix_filter": dict(_setting(record, "prefixFilter", "prefix_filter") or {}),
        # Storage tiering settings; the assets domain's
        # storage-root projection reads the mapping and the opt-in from here.
        "tiering": dict(record.get("tiering") or {}),
        "performed_by": performed_by,
        # Existing camelCase readers (connector event triggers, the workflow canvas).
        "version": "2.0",
        "connectorId": connector_id,
        "tenantId": tenant_id,
        "performedBy": performed_by,
    }
    if correlation_id:
        detail["correlation_id"] = correlation_id
        detail["correlationId"] = correlation_id
    if detail_type == DELETED:
        mode = record.get("deletion_mode") or "keep_assets"
        # ``mode`` is what the assets domain's deletion worker reads.
        detail.update({"deletion_mode": mode, "mode": mode, "deleted_at": record.get("deleted_at")})
    if detail_type in (ENABLED, DISABLED):
        detail["enabled"] = detail_type == ENABLED
    detail.update(extra or {})
    return {k: v for k, v in detail.items() if v is not None}


def storage_root_snapshot(record: Mapping[str, Any]) -> dict[str, Any]:
    """``{"detailType", "detail"}``: the lifecycle event that describes the connector now.

    ``ConnectorDeleted`` for a deleted connector, otherwise ``ConnectorUpdated``, at the
    record's current ``config_rev``. Served by ``GET /connectors/storage-roots`` so the
    assets domain can repair its root projection exactly as the events would.
    """
    detail_type = DELETED if record.get("status") == "deleted" else UPDATED
    return {
        "detailType": detail_type,
        "detail": connector_event_detail(detail_type, record, performed_by="storage-root-snapshot"),
    }

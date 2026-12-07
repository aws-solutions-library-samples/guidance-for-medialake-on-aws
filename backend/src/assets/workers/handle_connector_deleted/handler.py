"""Connector Deletion Worker — handles ConnectorDeleted events via SQS.

The connector-delete ``mode`` chosen by the operator decides what happens to
the assets that were ingested through it:

* ``keep_assets`` — nothing to do here; assets keep their connector link.
* ``orphan_assets`` — unlink from the connector, keep the asset fully
  functional, preserve provenance (``connector_deleted_id`` / ``_at``).
* ``archive_assets`` — orphan AND run the lifecycle Archive command
  (:func:`domain.services.archive_asset`), so an active asset drops out of default
  search while remaining retrievable. Archive applies only to an active asset: a
  trashed or purging asset is left in its state, and an already archived one is a
  no-op.

Both mutating modes emit ``AssetOrphaned``; an archive also emits the
``AssetStatusChanged`` (with ``rev``) the index worker re-indexes on.

Whatever the mode, when the connector watched sources (``sources`` in the event's
``capabilities``), its assets are released first:

* every OPEN media timeline is completed at its head — nothing will observe those
  sources again, so they would otherwise read as live, then stalled, forever. Each
  completion emits ``AssetMediaTimelineChanged``;
* under ``keep_assets`` each asset records ``connector_deleted_id`` / ``_at`` while
  keeping its connector link, which is what lets another connector of the same store
  adopt the source later (``domain.source_location.source_registration``). The
  mutating modes record the same fields when they orphan.
"""

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import AssetMediaTimelineChanged, AssetOrphaned
from domain.lifecycle import LifecycleState, state_of
from domain.media_timeline import (
    MediaTimelineConflict,
    Observation,
    merge_media_timeline,
    stored_shape,
    timeline_state,
)
from domain.services import archive_asset
from infra.event_outbox import publish_committed
from infra.repositories import AssetRepository, MediaTimelineRaced

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: Actor recorded on the asset for connector-cleanup writes.
_ACTOR = "system:connector-cleanup"

#: Delete modes that mutate assets, and whether they also archive.
#: ``keep_assets`` is absent on purpose — it is a no-op for this worker.
_MUTATING_MODES = {
    "orphan_assets": False,
    "archive_assets": True,
}


#: Re-reads when an in-flight observation races the completion.
_TIMELINE_ATTEMPTS = 3


def _complete_timeline(tenant_id: str, asset_id: str, core: dict) -> str | None:
    """End ``core``'s open media timeline at its head.

    Answers the state it had announced before (``open`` or ``stalled``) when it was
    completed here, else ``None``.
    """
    for _ in range(_TIMELINE_ATTEMPTS):
        timeline = core.get("media_timeline")
        if timeline_state(timeline) != "open":
            return None
        previous = stored_shape(timeline)["announced_state"]
        observation = Observation(
            start=str(timeline["start"]), head=str(timeline["head"]), end=str(timeline["head"])
        )
        try:
            merged, changed = merge_media_timeline(timeline, observation, now_iso=utc_iso())
        except MediaTimelineConflict:
            return None
        if not changed:
            return None
        revision = core.get("media_timeline_rev")
        try:
            _repository.put_media_timeline(
                tenant_id,
                asset_id,
                merged,
                expected_revision=None if revision is None else int(revision),
            )
        except MediaTimelineRaced:
            core = _repository.find_meta_core(tenant_id, asset_id) or {}
            continue
        return previous
    logger.warning("Media timeline kept changing; left open", extra={"asset_id": asset_id})
    return None


@tracer.capture_method
def _release_sources(tenant_id: str, connector_id: str, *, record_deletion: bool) -> int:
    """Complete the open timelines of a deleted ``sources`` connector's assets.

    With ``record_deletion`` (``keep_assets``) also record the deletion on each asset so
    its source can be adopted. Answers how many timelines were completed.
    """
    completed = 0
    now = utc_iso()
    for core in _repository.find_cores_by_connector(tenant_id, connector_id):
        asset_id = core.get("asset_id", "")
        if not asset_id:
            continue
        if record_deletion:
            _repository.update_meta_core(
                tenant_id,
                asset_id,
                {
                    "connector_deleted_id": connector_id,
                    "connector_deleted_at": now,
                    "updated_by": _ACTOR,
                    "updated_at": now,
                },
            )
        previous = _complete_timeline(tenant_id, asset_id, core)
        if previous is None:
            continue
        timeline = core.get("media_timeline") or {}
        publish_event(
            AssetMediaTimelineChanged(
                asset_id=asset_id,
                tenant_id=tenant_id,
                connector_id=connector_id,
                state="complete",
                previous_state=previous,
                start=str(timeline.get("start") or ""),
                end=str(timeline.get("head") or ""),
                source_asset_id=str(core.get("source_asset_id") or ""),
                derived=bool(core.get("source_asset_id")),
            )
        )
        completed += 1
        logger.info(
            "Media timeline completed for a deleted connector",
            extra={"asset_id": asset_id, "connector_id": connector_id},
        )
    return completed


@tracer.capture_method
def _orphan_assets_for_connector(
    tenant_id: str,
    connector_id: str,
    *,
    archive: bool = False,
) -> int:
    """Orphan (and optionally archive) every asset ingested via a connector.

    Args:
        tenant_id: Owning tenant.
        connector_id: The connector being deleted.
        archive: When True, also archive each active asset so it is hidden
            from default search.

    Returns:
        The number of assets updated.
    """
    now = utc_iso()
    orphaned_count = 0

    cores = _repository.find_cores_by_connector(tenant_id, connector_id)

    for core in cores:
        asset_id = core.get("asset_id", "")
        if not asset_id:
            logger.warning("Skipping asset with missing ID", extra={"core": core})
            continue

        updates: dict[str, Any] = {
            "connector_id": None,
            "connector_deleted_id": connector_id,
            "connector_deleted_at": now,
            "updated_by": _ACTOR,
            "updated_at": now,
        }
        try:
            _repository.update_meta_core(tenant_id, asset_id, updates)

            publish_event(
                AssetOrphaned(
                    asset_id=asset_id,
                    tenant_id=tenant_id,
                    former_connector_id=connector_id,
                )
            )
            if archive and state_of(core) is LifecycleState.ACTIVE:
                # A system command: no caller rev, one retry on a concurrent change.
                # The emitted AssetStatusChanged drives the re-index that hides it.
                result = archive_asset(
                    _repository,
                    tenant_id,
                    asset_id,
                    _ACTOR,
                    reason=f"connector_deleted:{connector_id}",
                )
                publish_committed(result)

            orphaned_count += 1
            logger.info(
                "Asset archived" if archive else "Asset orphaned",
                extra={
                    "asset_id": asset_id,
                    "connector_id": connector_id,
                    "archived": archive,
                },
            )
        except Exception:
            logger.exception(
                "Failed to process asset for deleted connector",
                extra={
                    "asset_id": asset_id,
                    "connector_id": connector_id,
                    "archived": archive,
                },
            )
            raise

    return orphaned_count


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Process SQS records containing ConnectorDeleted EventBridge events."""
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    total_orphaned = 0

    for record in records:
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body", "{}"))

            # SQS message body contains the EventBridge event detail.
            # Snake_case only — all publishers emit ``connector_id`` /
            # ``tenant_id``.
            detail = body.get("detail", body)
            # Publishers SHOULD emit snake_case, but the connectors API publisher
            # historically emitted camelCase only — accept either rather than
            # silently skipping every record (the bug that made connector-delete
            # dispositions a no-op).
            connector_id = detail.get("connector_id") or detail.get("connectorId") or ""
            tenant_id = detail.get("tenant_id") or detail.get("tenantId") or ""

            if not connector_id or not tenant_id:
                logger.warning(
                    "Missing connector_id or tenant_id in record",
                    extra={"message_id": message_id, "body": body},
                )
                continue

            # Unknown/absent mode → keep_assets, matching the API default and
            # the disposition summary's safe fallback.
            mode = detail.get("mode") or detail.get("deletion_mode") or "keep_assets"

            logger.info(
                "Processing connector deletion",
                extra={
                    "connector_id": connector_id,
                    "tenant_id": tenant_id,
                    "mode": mode,
                },
            )

            # Before any orphaning: that unlinks the assets from the connector id this
            # sweep finds them by.
            capabilities = detail.get("capabilities") or []
            if isinstance(capabilities, list) and "sources" in capabilities:
                _release_sources(
                    tenant_id, connector_id, record_deletion=mode not in _MUTATING_MODES
                )

            if mode not in _MUTATING_MODES:
                logger.info(
                    "Delete mode leaves assets untouched — nothing to do",
                    extra={"connector_id": connector_id, "mode": mode},
                )
                continue

            orphaned = _orphan_assets_for_connector(
                tenant_id,
                connector_id,
                archive=_MUTATING_MODES[mode],
            )
            total_orphaned += orphaned

        except Exception:
            logger.exception(
                "Failed to process record",
                extra={"message_id": message_id},
            )
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="AssetsOrphaned", unit=MetricUnit.Count, value=total_orphaned)
    metrics.add_metric(
        name="BatchItemFailures", unit=MetricUnit.Count, value=len(batch_item_failures)
    )

    logger.info(
        "Connector deletion processing complete",
        extra={"total_orphaned": total_orphaned, "failures": len(batch_item_failures)},
    )

    return {"batchItemFailures": batch_item_failures}

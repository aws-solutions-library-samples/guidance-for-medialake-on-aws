"""Apply Technical Metadata Worker — handles SourceMediaInfoExtracted via SQS.

The ``source-media-info`` pipeline node extracts technical media info from an
asset's original/source file (using MediaInfo over ranged S3 reads) and
publishes a ``media-lake.nodes`` / ``SourceMediaInfoExtracted`` event. This
worker persists that info onto the asset under a metadata namespace (default
``technical``) and re-publishes ``AssetMetadataUpdated`` so the asset is
re-indexed by the search index worker.

The technical namespace is system-generated and is intentionally written through
``record_system_namespace_write`` (not ``apply_metadata_patch``) so it never
recomputes or clobbers the asset's schema ``compliance_status`` — while still
appending versioned ``MetaVersion`` records stamped with the producing run's
provenance (``execution_id`` → ``created_by_run_id``; a system-origin stamp
naming the probing node).
"""

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import AssetMetadataUpdated
from domain.metadata_service import MetadataTooLarge, record_system_namespace_write
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities import provenance as provenance_contract
from shared_utilities.events import publish_event
from shared_utilities.request_context import RequestContext, set_request_context
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# System principal recorded as ``updated_by`` and used for event provenance.
_SYSTEM_USER = "system:source-media-info"
_DEFAULT_NAMESPACE = "technical"

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@tracer.capture_method
def _apply_technical_metadata(detail: dict[str, Any]) -> bool:
    """Merge the extracted technical info into the asset's metadata namespace.

    Args:
        detail: The ``SourceMediaInfoExtracted`` event detail. Expected keys:
            ``tenant_id``, ``asset_id``, ``technical`` (object), optional
            ``namespace`` and ``correlation_id``.

    Returns:
        ``True`` if the asset was updated; ``False`` if the event was malformed
        or the asset was not found (both treated as non-retryable skips).
    """
    tenant_id = detail.get("tenant_id", "")
    asset_id = detail.get("asset_id", "")
    technical = detail.get("technical")
    namespace = detail.get("namespace") or _DEFAULT_NAMESPACE
    correlation_id = detail.get("correlation_id", "")

    if not tenant_id or not asset_id or not isinstance(technical, dict):
        logger.warning(
            "Skipping malformed SourceMediaInfoExtracted event",
            extra={
                "tenant_id": tenant_id,
                "asset_id": asset_id,
                "has_technical": isinstance(technical, dict),
            },
        )
        return False

    # Seed request context so publish_event stamps envelope fields
    # (correlation_id / performed_by) onto the AssetMetadataUpdated event.
    set_request_context(
        RequestContext(
            tenant_id=tenant_id,
            user_id=_SYSTEM_USER,
            correlation_id=correlation_id,
        )
    )

    # Versioned system write: REPLACE semantics, run provenance
    # stamped, gate-aware, and — the founding constraint — compliance_status /
    # validation_errors on META#CORE are never touched.
    try:
        outcome = record_system_namespace_write(
            _repository,
            tenant_id=tenant_id,
            asset_id=asset_id,
            namespace=namespace,
            value=technical,
            principal=_SYSTEM_USER,
            run_id=detail.get("execution_id") or None,
            # A probe, not a model: origin system, the probing node as actor.
            provenance=provenance_contract.stamp(
                origin=provenance_contract.ORIGIN_SYSTEM,
                actor=provenance_contract.ref(
                    "service", str(detail.get("node_id") or "technical-metadata")
                ),
                written_at=utc_iso(),
            ),
            confidence=detail.get("confidence"),
        )
    except MetadataTooLarge as exc:
        # Retrying can't make the probe smaller; record it and drop the write.
        logger.error(
            "Technical metadata exceeds the per-asset metadata budget; not stored",
            extra={"tenant_id": tenant_id, "asset_id": asset_id, "reason": str(exc)},
        )
        return False
    except ValueError:
        logger.warning(
            "Asset not found; skipping technical metadata write",
            extra={"tenant_id": tenant_id, "asset_id": asset_id},
        )
        return False

    # Emit only when production advanced (1.3 event hygiene: search projects
    # production, so a candidate-held system write must not trigger reindex).
    if outcome["state"] == "production":
        publish_event(
            AssetMetadataUpdated(
                asset_id=asset_id,
                tenant_id=tenant_id,
                updated_fields=[namespace],
                compliance_status=outcome["compliance_status"],
                updated_by=_SYSTEM_USER,
            )
        )

    logger.info(
        "Applied technical metadata",
        extra={
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "namespace": namespace,
            "version": outcome["version"],
            "state": outcome["state"],
        },
    )
    return True


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Process SQS records carrying SourceMediaInfoExtracted EventBridge events.

    Uses partial-batch responses: a record that raises is reported as a batch
    item failure so SQS redrives only that message; malformed events and
    missing assets are skipped (not retried).
    """
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    applied = 0

    for record in records:
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body", "{}"))
            # SQS body wraps the EventBridge envelope; detail holds the payload.
            detail = body.get("detail", body)
            if _apply_technical_metadata(detail):
                applied += 1
        except Exception:
            logger.exception("Failed to process record", extra={"message_id": message_id})
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="TechnicalMetadataApplied", unit=MetricUnit.Count, value=applied)
    metrics.add_metric(
        name="BatchItemFailures", unit=MetricUnit.Count, value=len(batch_item_failures)
    )

    logger.info(
        "Technical metadata processing complete",
        extra={"applied": applied, "failures": len(batch_item_failures)},
    )

    return {"batchItemFailures": batch_item_failures}

"""Apply Embedded Metadata Worker — handles EmbeddedMetadataExtracted via SQS (4.1).

Probe/extraction nodes publish a ``media-lake.nodes`` /
``EmbeddedMetadataExtracted`` event per representation version:
``{tenant_id, asset_id, representation_id, version_id, standards: {standard:
payload}, execution_id, node_id, correlation_id}``. Each standard persists as
an extraction-immutable block (flat searchable field index, chunked under the
DynamoDB item cap) keyed to ``(repId, versionId)`` — embedded metadata becomes
queryable without re-probing files.

Standards are delivered INLINE (EventBridge's 256KB detail cap bounds one
event; nodes split oversized extractions across events per standard — the
per-standard block model absorbs that naturally). ``payload_uri`` S3
indirection is DEFERRED: the pipeline data bucket denies access without the
``TenantId`` principal session tag, and this worker's role lacks that
plumbing — events carrying only ``payload_uri`` are skipped with a warning
until that lands.
"""

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.embedded_service import build_block_rows
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities.request_context import RequestContext, set_request_context

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_SYSTEM_USER = "system:embedded-metadata"

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@tracer.capture_method
def _apply_embedded(detail: dict[str, Any]) -> int:
    """Persist one event's standards blocks. Returns blocks committed.

    Malformed events, missing assets, and payload_uri-only deliveries are
    non-retryable skips (0 committed); idempotent re-deliveries skip per
    block. Genuine failures raise → SQS batch item failure.
    """
    tenant_id = detail.get("tenant_id", "")
    asset_id = detail.get("asset_id", "")
    rep_id = detail.get("representation_id", "")
    version_id = str(detail.get("version_id") or "").strip()
    standards = detail.get("standards")
    run_id = detail.get("execution_id") or None
    node_id = detail.get("node_id") or None
    correlation_id = detail.get("correlation_id", "")

    if not standards and detail.get("payload_uri"):
        logger.warning(
            "EmbeddedMetadataExtracted carried only payload_uri — S3 indirection "
            "is deferred (tenant-tag plumbing); skipping",
            extra={"tenant_id": tenant_id, "asset_id": asset_id, "rep_id": rep_id},
        )
        return 0

    if (
        not tenant_id
        or not asset_id
        or not rep_id
        or not version_id
        or not isinstance(standards, dict)
        or not standards
    ):
        logger.warning(
            "Skipping malformed EmbeddedMetadataExtracted event",
            extra={
                "tenant_id": tenant_id,
                "asset_id": asset_id,
                "rep_id": rep_id,
                "has_standards": isinstance(standards, dict),
            },
        )
        return 0

    set_request_context(
        RequestContext(
            tenant_id=tenant_id,
            user_id=_SYSTEM_USER,
            correlation_id=correlation_id,
        )
    )

    if _repository.find_meta_core(tenant_id, asset_id) is None:
        logger.warning(
            "Asset not found; skipping embedded metadata write",
            extra={"tenant_id": tenant_id, "asset_id": asset_id},
        )
        return 0

    committed = 0
    for standard, payload in standards.items():
        meta, parts = build_block_rows(
            str(standard),
            version_id,
            payload,
            run_id=run_id,
            node_id=node_id,
        )
        if _repository.put_embedded_block(tenant_id, asset_id, rep_id, version_id, meta, parts):
            committed += 1

    logger.info(
        "Applied embedded standards blocks",
        extra={
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "rep_id": rep_id,
            "version_id": version_id,
            "standards": sorted(standards),
            "committed": committed,
        },
    )
    return committed


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Process SQS records carrying EmbeddedMetadataExtracted EventBridge events."""
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    applied = 0

    for record in records:
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body", "{}"))
            detail = body.get("detail", body)
            applied += _apply_embedded(detail)
        except Exception:
            logger.exception("Failed to apply embedded metadata", extra={"message_id": message_id})
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="EmbeddedBlocksApplied", unit=MetricUnit.Count, value=applied)
    return {"batchItemFailures": batch_item_failures}

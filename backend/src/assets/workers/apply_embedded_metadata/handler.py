"""Apply Embedded Metadata Worker — handles EmbeddedMetadataExtracted via SQS (4.1).

Probe/extraction nodes publish a ``media-lake.nodes`` /
``EmbeddedMetadataExtracted`` event per representation version:
``{tenant_id, asset_id, representation_id, version_id, standards: {standard:
payload}, execution_id, node_id, correlation_id}``. Each standard persists as
an extraction-immutable block (flat searchable field index, chunked under the
DynamoDB item cap) keyed to ``(repId, versionId)`` — embedded metadata becomes
queryable without re-probing files.

The same event also fills the NAMED fields of every per-file block whose fields name a
``source_tag`` of the standard (``technical.video`` from ``mediainfo``, ``embedded.exif`` from
``exif``), on the same META row (``named`` and ``block_versions``). A re-run replaces the rows.
When the file is the asset's source file and a named namespace was written, one
``AssetMetadataUpdated`` per namespace announces it so the asset is reindexed. If the schema
service is down the event is retried (SQS batch failure) rather than skipped: the named
fields would be silently missing.

Standards are delivered INLINE (EventBridge's 256KB detail cap bounds one
event; nodes split oversized extractions across events per standard — the
per-standard block model absorbs that naturally). ``payload_uri`` S3
indirection is DEFERRED: the runtime-data bucket denies access without the
``TenantId`` principal session tag, and this worker's role lacks that
plumbing — events carrying only ``payload_uri`` are skipped with a warning
until that lands.
"""

import json
import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.embedded_named_fields import NamedBlock, block_from_artifact, named_for_standard
from domain.embedded_service import build_block_rows
from domain.events import make_metadata_event
from domain.schema_validator import CompiledArtifact
from infra.repositories import AssetRepository
from infra.schema_validator_adapter import SOURCE_SERVICE, CompiledSchemaValidator

from shared_utilities import background_middleware
from shared_utilities.events import publish_events
from shared_utilities.request_context import RequestContext, set_request_context
from shared_utilities.schema_client import CONFIG_TTL_SECONDS, SchemaClient
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_SYSTEM_USER = "system:embedded-metadata"

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_schema_client = SchemaClient.for_worker(source_service=SOURCE_SERVICE)
_validator = CompiledSchemaValidator(schema_client=_schema_client)


#: The per-file blocks of one tenant, held for the life of the warm worker and no longer than
#: ``CONFIG_TTL_SECONDS`` (the bound the schema client holds its other mutable reads for), so a
#: block published or archived is seen within a minute. A failed read is never held.
_blocks_cache: dict[str, tuple[float, list[NamedBlock]]] = {}
_clock = time.monotonic


def _per_file_blocks(tenant_id: str) -> list[NamedBlock]:
    """Every active per-file block that names at least one raw tag.

    Held per tenant for ``CONFIG_TTL_SECONDS``. Raises ``SchemaUnavailableError`` when the
    schema service cannot answer: the caller lets it propagate so the SQS message is retried.
    """
    now = _clock()
    cached = _blocks_cache.get(tenant_id)
    if cached is not None and cached[0] > now:
        return list(cached[1])
    blocks = _read_per_file_blocks(tenant_id)
    _blocks_cache[tenant_id] = (now + CONFIG_TTL_SECONDS, blocks)
    return list(blocks)


def _read_per_file_blocks(tenant_id: str) -> list[NamedBlock]:
    blocks: list[NamedBlock] = []
    for item in _schema_client.list_blocks(tenant_id, scope="representation", status="active"):
        major = item.get("resolvableMajor")
        block_id = item.get("blockId")
        namespace = item.get("namespace")
        if not (block_id and namespace and major):
            continue
        artifact = _schema_client.block_artifact(tenant_id, str(block_id), int(major))
        if artifact is None:
            continue
        block = block_from_artifact(
            str(namespace),
            CompiledArtifact(
                schema_id=artifact.block_id,
                major=artifact.major,
                resolved_version=artifact.resolved_version,
                content_hash=artifact.content_hash,
                compiled_schema=artifact.compiled_schema,
                schema_status=artifact.schema_status,
            ),
        )
        if block.tags:
            blocks.append(block)
    return blocks


def _announce(
    tenant_id: str, asset_id: str, namespaces: list[str], run_id: str | None, at: str
) -> None:
    """One ``AssetMetadataUpdated`` per namespace whose named values changed."""
    events = []
    for namespace in sorted(namespaces):
        detail = {
            "tenant_id": tenant_id,
            "scope": "asset",
            "grain": "whole",
            "resource_id": asset_id,
            "asset_id": asset_id,
            "namespace": namespace,
            "versioned": False,
            "compliance_status": "unknown",
            "at": at,
        }
        if run_id:
            detail["created_by_run_id"] = run_id
        else:
            detail["created_by"] = _SYSTEM_USER
            detail["created_by_type"] = "system"
        events.append(make_metadata_event("written", detail))
    if events:
        publish_events(events)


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

    core = _repository.find_meta_core(tenant_id, asset_id)
    if core is None:
        logger.warning(
            "Asset not found; skipping embedded metadata write",
            extra={"tenant_id": tenant_id, "asset_id": asset_id},
        )
        return 0

    blocks = _per_file_blocks(tenant_id)
    is_source_file = str(core.get("source_representation_id") or "") == rep_id

    committed = 0
    written: set[str] = set()
    for standard, payload in standards.items():
        meta, parts = build_block_rows(
            str(standard),
            version_id,
            payload,
            run_id=run_id,
            node_id=node_id,
        )
        named, block_versions = named_for_standard(
            str(standard), payload, blocks, _validator.validate_payload_against_artifact
        )
        _repository.replace_embedded_block(
            tenant_id,
            asset_id,
            rep_id,
            version_id,
            meta,
            parts,
            named=named,
            block_versions=block_versions,
        )
        committed += 1
        written.update(named)

    if is_source_file and written:
        _announce(tenant_id, asset_id, sorted(written), run_id, utc_iso())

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

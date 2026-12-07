"""Executions erasure consumer — erasure-readiness across tiers.

Consumes a governance erasure event (``AssetErased`` / data-subject request) and
locates the execution records that involved the erased asset (via the
``involved_assets`` index), then redacts only the embedded identifying fields in
their step-manifests. A pure dangling reference is harmless, so records are NOT
deleted — the asset essence is removed by the owning service; execution history
stores references, never content byte-copies.

Because ``involved_assets`` is eventually consistent (produced-assets settle
asynchronously), a reconciliation pass (or block-on-ref-settlement) is
required to guarantee in-flight / just-completed AND cold executions are reached;
cold erasure runs via the privileged async path. v1 delivers erasure-READINESS +
this consumer contract; full orchestration is governance-owned.

Tenant isolation: the erased asset's tenant scopes the search; a record
from another tenant is never touched (defence-in-depth check).
"""

from __future__ import annotations

from typing import Any, Protocol

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_ERASURE_DETAIL_TYPES = {"AssetErased", "DataSubjectErasureRequested"}


class ExecutionEraser(Protocol):
    """Port for locating + redacting execution records for an erased asset."""

    def find_executions_for_asset(self, tenant_id: str, asset_id: str) -> list[str]: ...

    def redact_execution(self, tenant_id: str, execution_id: str, asset_id: str) -> None: ...


def parse_erasure_event(detail: dict[str, Any]) -> dict[str, str] | None:
    """Extract (tenant_id, asset_id) from a governance erasure event.

    Returns None when required identity is missing (event is ignored).
    """
    tenant_id = detail.get("tenantId") or detail.get("tenant_id")
    asset_id = detail.get("assetId") or detail.get("asset_id")
    if not (tenant_id and asset_id):
        return None
    return {"tenant_id": tenant_id, "asset_id": asset_id}


def erase_asset_from_executions(
    tenant_id: str,
    asset_id: str,
    *,
    eraser: ExecutionEraser,
) -> int:
    """Redact an erased asset from every execution that involved it.

    Returns the number of execution records redacted. Idempotent: redacting an
    already-redacted record is a harmless no-op at the eraser level.
    """
    execution_ids = eraser.find_executions_for_asset(tenant_id, asset_id)
    redacted = 0
    for execution_id in execution_ids:
        eraser.redact_execution(tenant_id, execution_id, asset_id)
        redacted += 1
    if redacted:
        logger.info(
            "Redacted erased asset from executions",
            extra={"asset_id": asset_id, "redacted": redacted},
        )
    return redacted


def _process_record(record: dict[str, Any], eraser: ExecutionEraser) -> int:
    import json

    body = json.loads(record.get("body", "{}"))
    if body.get("detail-type", "") not in _ERASURE_DETAIL_TYPES:
        return 0
    parsed = parse_erasure_event(body.get("detail", {}))
    if parsed is None:
        return 0
    return erase_asset_from_executions(parsed["tenant_id"], parsed["asset_id"], eraser=eraser)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS entry point — process governance erasure events (privileged path)."""
    from infra.executions_eraser import DynamoOpenSearchEraser  # production wiring

    eraser = DynamoOpenSearchEraser()
    total = 0
    for record in event.get("Records", []):
        try:
            total += _process_record(record, eraser)
        except Exception:  # noqa: BLE001
            logger.exception("Erasure processing failed for one record")
    return {"redacted": total}

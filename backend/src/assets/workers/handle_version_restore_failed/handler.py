"""Connector failure reports via SQS: AssetVersionRestoreFailed and StorageTierRequestFailed.

The connector Worker copies an object version back for a restore and, when S3 refuses
(``NoSuchVersion`` after the version was removed, ``AccessDenied`` for a connector that
lost write access), publishes ``AssetVersionRestoreFailed``. Nothing consumed it, so a
restore answered 202 and then simply never happened, and the person who asked was
never told. This worker records the failure on the representation's restore request;
the version listing reports it and the UI shows it.

Only a request still ``requested`` for the same version, object version and connector
is marked: a late failure for an older copy never marks a newer request.

The same queue carries the Worker's storage-tiering reports:
``StorageTierRequestFailed`` marks the representation's placement or retrieval request
failed with the S3 error code (a download's retrieval, request id ``dl-{job}-{index}``, is
instead handed to the download worker as a ``retrieval_failed`` step, which fails that job) and re-publishes the failure on ``media-lake.assets`` for
the audit service, notifications and the async-job router; ``StorageTierRetrievalDowngraded``
records that S3 refused ``Expedited`` and the retrieval went on as ``Standard``.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain import placement_requests
from domain.download_jobs import parse_retrieval_request_id
from domain.events import StorageTierRequestFailed
from domain.restore_requests import mark_failed
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _field(detail: dict, snake: str, camel: str) -> str:
    return str(detail.get(snake) or detail.get(camel) or "")


def failure_of(detail: dict) -> dict | None:
    """The restore a failure event names, or ``None`` when it names no request."""
    location = detail.get("storage_location") or detail.get("storageLocation")
    locator = (location.get("locator") if isinstance(location, dict) else None) or {}
    failure = {
        "tenant_id": _field(detail, "tenant_id", "tenantId"),
        "asset_id": _field(detail, "asset_id", "assetId"),
        "rep_id": _field(detail, "representation_id", "representationId"),
        "version_id": _field(detail, "version_id", "versionId"),
        "connector_id": _field(detail, "connector_id", "connectorId"),
        "object_version_id": str(locator.get("version_id") or locator.get("versionId") or ""),
        "error": _field(detail, "error", "error") or "UNKNOWN",
    }
    required = ("tenant_id", "asset_id", "rep_id", "version_id")
    if not all(failure[k] for k in required):
        return None
    return failure


@tracer.capture_method
def record_failure(failure: dict) -> bool:
    marked = mark_failed(
        _repository,
        tenant_id=failure["tenant_id"],
        asset_id=failure["asset_id"],
        rep_id=failure["rep_id"],
        version_id=failure["version_id"],
        object_version_id=failure["object_version_id"] or None,
        connector_id=failure["connector_id"] or None,
        error=failure["error"],
        now_iso=utc_iso(),
    )
    logger.info(
        "restore failure recorded" if marked else "restore failure matched no live request",
        extra={k: v for k, v in failure.items() if k != "tenant_id"},
    )
    return marked


def tiering_report_of(detail: dict) -> dict | None:
    """The placement / retrieval request a tiering report names, or ``None``."""
    report = {
        "tenant_id": _field(detail, "tenant_id", "tenantId"),
        "asset_id": _field(detail, "asset_id", "assetId"),
        "rep_id": _field(detail, "representation_id", "representationId"),
        "request_id": _field(detail, "request_id", "requestId"),
        "kind": _field(detail, "kind", "kind"),
        "error": _field(detail, "error", "error") or "UNKNOWN",
        "detail": _field(detail, "message", "message"),
        "retrieval_tier": _field(detail, "retrieval_tier", "retrievalTier"),
    }
    if not all(report[k] for k in ("tenant_id", "asset_id", "rep_id", "request_id")):
        return None
    return report


def _send_download_step(message: dict) -> None:
    """Hand the report to the download worker, which owns the job (and its grants)."""
    from infra.download_wiring import SqsDownloadQueue  # noqa: PLC0415 — only for dl- reports

    SqsDownloadQueue(os.environ.get("DOWNLOADS_QUEUE_URL", "")).send_many([message])


@tracer.capture_method
def record_download_retrieval_failure(report: dict, job_id: str, index: int) -> bool:
    """A download's retrieval failed: queue ``retrieval_failed`` so the job fails now with
    S3's own error, not 15 minutes later with ``DOWNLOAD_RETRIEVAL_NOT_STARTED``."""
    _send_download_step(
        {
            "type": "retrieval_failed",
            "tenant_id": report["tenant_id"],
            "job_id": job_id,
            "index": index,
            "error": report["error"],
            "detail": report["detail"][:300],
        }
    )
    logger.info(
        "download retrieval failure routed to its job",
        extra={"job_id": job_id, "index": index, "error": report["error"]},
    )
    return True


@tracer.capture_method
def record_tiering_failure(report: dict) -> bool:
    download = parse_retrieval_request_id(report["request_id"])
    if download is not None:
        return record_download_retrieval_failure(report, *download)
    marked = placement_requests.mark_failed(
        _repository,
        tenant_id=report["tenant_id"],
        asset_id=report["asset_id"],
        rep_id=report["rep_id"],
        request_id=report["request_id"],
        error=report["error"],
        now_iso=utc_iso(),
    )
    if marked:
        row = (
            _repository.get_placement_request(
                report["tenant_id"], report["asset_id"], report["rep_id"]
            )
            or {}
        )
        _repository.close_placement_request(
            report["tenant_id"],
            report["asset_id"],
            report["rep_id"],
            request_id=report["request_id"],
        )
        publish_event(
            StorageTierRequestFailed(
                asset_id=report["asset_id"],
                tenant_id=report["tenant_id"],
                representation_id=report["rep_id"],
                request_id=report["request_id"],
                kind=report["kind"] or str(row.get("kind") or ""),
                error=report["error"],
                requested_by=str(row.get("requested_by") or ""),
                bulk_id=row.get("bulk_id"),
            )
        )
    logger.info(
        "tiering failure recorded" if marked else "tiering failure matched no live request",
        extra={k: v for k, v in report.items() if k != "tenant_id"},
    )
    return marked


@tracer.capture_method
def record_tiering_downgrade(report: dict) -> bool:
    if parse_retrieval_request_id(report["request_id"]) is not None:
        # A download carries no retrieval speed the user chose per file; nothing to record.
        return False
    marked = placement_requests.mark_downgraded(
        _repository,
        tenant_id=report["tenant_id"],
        asset_id=report["asset_id"],
        rep_id=report["rep_id"],
        request_id=report["request_id"],
    )
    logger.info(
        "retrieval downgraded to Standard" if marked else "downgrade matched no live request",
        extra={k: v for k, v in report.items() if k != "tenant_id"},
    )
    return marked


_TIERING_REPORTS = {
    "StorageTierRequestFailed": record_tiering_failure,
    "StorageTierRetrievalDowngraded": record_tiering_downgrade,
}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Process SQS records carrying the connector Worker's failure reports."""
    failures: list[dict[str, str]] = []
    recorded = 0
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body") or "{}")
            detail = body.get("detail", body)
            detail_type = str(body.get("detail-type") or body.get("detailType") or "")
            if detail_type in _TIERING_REPORTS:
                report = tiering_report_of(detail if isinstance(detail, dict) else {})
                if report is None:
                    logger.warning(
                        "tiering report names no request", extra={"message_id": message_id}
                    )
                    continue
                recorded += int(_TIERING_REPORTS[detail_type](report))
                continue
            failure = failure_of(detail if isinstance(detail, dict) else {})
            if failure is None:
                logger.warning("restore failure names no request", extra={"message_id": message_id})
                continue
            recorded += int(record_failure(failure))
        except Exception:
            logger.exception("Failed to process record", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    metrics.add_metric(name="RestoreFailuresRecorded", unit=MetricUnit.Count, value=recorded)
    return {"batchItemFailures": failures}

"""Audit deprovision + erasure-verification worker.

Subscribes to the tenant-deletion cascade bus and handles TWO detail-types:

1. ``TenantDeletionRequested`` — apply the compliance RETENTION policy to the
   deleted tenant's audit data (DynamoDB rows + the FGAC OpenSearch indices) and
   publish ``TenantDataErased(domain="audit", action=erased|retained)``.

   The policy is env-driven (``AUDIT_ERASURE_MODE`` = ``erase`` | ``retain``,
   default ``erase``): audit records are frequently subject to a *retention*
   obligation that can outweigh erasure, so compliance may require KEEPING them.
   Either way the worker acks so the deletion cascade and its verification can complete.

2. ``TenantDataErased`` — accumulate each domain's ack for the tenant, then run
   cross-domain verification (``verify_erasure``): when every domain in
   ``EXPECTED_ERASURE_DOMAINS`` has acked, publish
   ``TenantErasureVerified`` recording that no cross-domain remnants remain
   (AC #2). Accumulator state lives on the audit table
   (``PK=ERASURE#{tenant}``, ``SK=ACK#{domain}``).

EventBridge-only; retry + DLQ on the target (mirrors teams 6.1 / users 5.8). The
``default`` tenant is never erased.
"""

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.erasure_verification import verify_erasure
from domain.events import TenantDataErased, TenantErasureVerified

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

AUDIT_TABLE_NAME = os.environ.get("AUDIT_TABLE_NAME", "")
DEFAULT_TENANT_ID = "default"

_dynamodb = boto3.resource("dynamodb")


def _table():
    return _dynamodb.Table(AUDIT_TABLE_NAME)


def _cold_store():
    """The audit Iceberg table in S3 Tables, or None where there is no cold tier.

    Decided 2026-11-07 (D): the cold copy follows the same erasure policy as
    DynamoDB. ``COLD_WORKGROUP`` is unset only where the stack has no cold tier.
    """
    if not os.environ.get("COLD_WORKGROUP"):
        return None
    from infra.cold_mappings import EVENTS_COLUMN_TYPES, EVENTS_KEY_COLUMNS, EVENTS_TABLE

    from shared_utilities.cold_store import AthenaIcebergColdStore

    return AthenaIcebergColdStore(
        database=os.environ["COLD_NAMESPACE"],
        table=os.environ.get("COLD_TABLE", EVENTS_TABLE),
        workgroup=os.environ["COLD_WORKGROUP"],
        column_types=EVENTS_COLUMN_TYPES,
        key_columns=EVENTS_KEY_COLUMNS,
        catalog=os.environ["COLD_CATALOG"],
    )


def _erasure_mode() -> str:
    """Compliance policy: ``erase`` (default) or ``retain`` the tenant's audit data."""
    mode = os.environ.get("AUDIT_ERASURE_MODE", "erase").strip().lower()
    return mode if mode in ("erase", "retain") else "erase"


def _erase_tenant_audit_records(tenant_id: str) -> int:
    """Delete all audit DynamoDB rows for a tenant (PK = ``TENANT#{tenant}``).

    ``PK``/``SK`` uppercase, matching the table's key schema. Lowercase — as this was —
    is not a query that matches nothing; it is a ``ValidationException``, so an erasure
    request raised instead of erasing. Either way the tenant's audit rows survived a
    deletion that reported success, which is the failure mode that matters most in this
    function: this is the code path that discharges a data-deletion obligation.
    """
    deleted = 0
    pk = f"TENANT#{tenant_id}"
    query_kwargs: dict[str, Any] = {
        "KeyConditionExpression": "PK = :pk",
        "ExpressionAttributeValues": {":pk": pk},
        "ProjectionExpression": "PK, SK",
    }
    while True:
        resp = _table().query(**query_kwargs)
        for item in resp.get("Items", []):
            _table().delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            deleted += 1
        if "LastEvaluatedKey" not in resp:
            break
        query_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return deleted


def _record_ack(tenant_id: str, domain: str) -> set[str]:
    """Persist a domain's erasure ack and return all acked domains for the tenant."""
    _table().put_item(Item={"PK": f"ERASURE#{tenant_id}", "SK": f"ACK#{domain}", "domain": domain})
    resp = _table().query(
        KeyConditionExpression="PK = :pk AND begins_with(SK, :prefix)",
        ExpressionAttributeValues={":pk": f"ERASURE#{tenant_id}", ":prefix": "ACK#"},
        ProjectionExpression="#d",
        ExpressionAttributeNames={"#d": "domain"},
    )
    return {item["domain"] for item in resp.get("Items", []) if item.get("domain")}


def _handle_deletion_requested(tenant_id: str, contract_version: str) -> None:
    """Apply the retention policy to the tenant's audit data + ack."""
    mode = _erasure_mode()
    records_deleted = 0
    if mode == "erase":
        records_deleted = _erase_tenant_audit_records(tenant_id)
        # The S3 Tables copy, before the ack: a failure raises, EventBridge
        # retries, and the tenant is not reported erased while rows remain.
        cold = _cold_store()
        if cold is not None:
            cold.delete_where(column="tenant_id", value=tenant_id)
        # OpenSearch FGAC indices: ISM/tenant-index lifecycle handles doc removal;
        # a delete_by_query hook is added here when the audit-per-tenant index
        # policy requires eager deletion. The ack records the applied mode.
        logger.info(
            "Erased audit-domain data for deleted tenant",
            extra={"tenant_id": tenant_id, "records_deleted": records_deleted},
        )
        metrics.add_metric(
            name="TenantAuditRecordsErased", unit=MetricUnit.Count, value=records_deleted
        )
    else:
        logger.info(
            "Retaining audit records for deleted tenant per compliance policy",
            extra={"tenant_id": tenant_id},
        )
        metrics.add_metric(name="TenantAuditRecordsRetained", unit=MetricUnit.Count, value=1)

    publish_event(
        TenantDataErased(
            tenant_id=tenant_id,
            action=mode + "d" if mode == "erase" else "retained",
            records_deleted=records_deleted,
            erasure_contract_version=contract_version,
        )
    )


def _handle_data_erased(tenant_id: str, domain: str, contract_version: str) -> None:
    """Accumulate a domain ack and verify the cross-domain cascade (AC #2)."""
    if not domain:
        logger.warning(
            "TenantDataErased missing domain — cannot verify", extra={"tenant_id": tenant_id}
        )
        return
    acked = _record_ack(tenant_id, domain)
    outcome = verify_erasure(tenant_id, acked)
    logger.info(
        "Recorded erasure ack",
        extra={
            "tenant_id": tenant_id,
            "domain": domain,
            "acked": sorted(acked),
            "verified": outcome.verified,
            "missing": list(outcome.missing_domains),
        },
    )
    if outcome.verified:
        metrics.add_metric(name="TenantErasureVerified", unit=MetricUnit.Count, value=1)
        publish_event(
            TenantErasureVerified(
                tenant_id=tenant_id,
                verified=True,
                acked_domains=outcome.acked_domains,
                missing_domains=outcome.missing_domains,
                erasure_contract_version=contract_version,
            )
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """Route cascade events: erase the audit domain, and verify the whole cascade."""
    detail_type = event.get("detail-type") or event.get("detailType") or ""
    detail = event.get("detail", {})
    tenant_id = detail.get("tenant_id", "")
    contract_version = str(detail.get("erasure_contract_version", "1"))

    if not tenant_id:
        logger.warning(
            "Missing tenant_id in cascade event — skipping", extra={"detail_type": detail_type}
        )
        return

    if tenant_id == DEFAULT_TENANT_ID:
        logger.error("Refusing to erase/verify the default tenant", extra={"tenant_id": tenant_id})
        return

    if not AUDIT_TABLE_NAME:
        # Fail loud so EventBridge retry + DLQ engage.
        raise RuntimeError("AUDIT_TABLE_NAME not configured — cannot handle tenant erasure")

    if detail_type == "TenantDeletionRequested":
        _handle_deletion_requested(tenant_id, contract_version)
    elif detail_type == "TenantDataErased":
        _handle_data_erased(tenant_id, detail.get("domain", ""), contract_version)
    else:
        logger.debug("Ignoring unrelated cascade event", extra={"detail_type": detail_type})

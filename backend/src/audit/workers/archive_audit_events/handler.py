"""Audit archiver: every platform event, into the audit Iceberg table.

Decided 2026-11-07 (3 and D): audit records go to DynamoDB and OpenSearch through
the audit service's standard path, and then to S3 Tables for the long term. The
cold table's access is IAM and Lake Formation rules only (no Object Lock).

A second EventBridge rule on the same ``media-lake.*`` pattern feeds this
worker's queue, so the cold copy is written continuously, long before the hot
row's retention ends. Each SQS batch is ONE idempotent MERGE on
``(tenant_id, event_id)``: a redelivery updates the same row, and one commit per
batch is what an Iceberg table wants (the function runs single-flight).

A message that is not an EventBridge envelope, names no tenant, or carries a value
the MERGE cannot render (a control character) is reported alone and goes to the
DLQ; the rest of the batch is written. A backslash is data, not a reason to refuse:
the detail is JSON text, which has one for every quote, newline or non-ASCII
character. A failed MERGE reports the whole batch, so SQS redelivers it.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.erasure_records import admit_after_erasure, erasure_marker_key
from infra.cold_mappings import EVENTS_COLUMN_TYPES, EVENTS_KEY_COLUMNS, EVENTS_TABLE

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: The published schema; never redeclared here.
COLUMN_TYPES = EVENTS_COLUMN_TYPES

_cold_store: Any = None


def cold_store() -> Any:
    """The cached Athena MERGE adapter for the audit table."""
    global _cold_store
    if _cold_store is None:
        from shared_utilities.cold_store import AthenaIcebergColdStore

        _cold_store = AthenaIcebergColdStore(
            database=os.environ["COLD_NAMESPACE"],
            table=os.environ.get("COLD_TABLE", EVENTS_TABLE),
            workgroup=os.environ["COLD_WORKGROUP"],
            column_types=EVENTS_COLUMN_TYPES,
            key_columns=EVENTS_KEY_COLUMNS,
            catalog=os.environ["COLD_CATALOG"],
        )
    return _cold_store


_table: Any = None


def _erasing(tenant_id: str, cache: dict[str, bool]) -> bool:
    """True when the tenant's erasure marker is in the audit table (read once per batch).

    The cold MERGE cannot be conditional on another store, so this is a check, not a
    guarantee: an event that passed the check just before the marker was written
    is removed by the erasure's own cold delete, and the erasure runs that delete
    again when it verifies the whole cascade.
    """
    global _table
    if tenant_id not in cache:
        if _table is None:
            import boto3

            _table = boto3.resource("dynamodb").Table(os.environ["AUDIT_TABLE_NAME"])
        cache[tenant_id] = bool(
            _table.get_item(Key=erasure_marker_key(tenant_id), ConsistentRead=True).get("Item")
        )
    return cache[tenant_id]


def _admit(row: dict[str, str], cache: dict[str, bool]) -> dict[str, str] | None:
    """The row to write, scrubbed when it is an erasure event of an erasing tenant; or None."""
    if not _erasing(row["tenant_id"], cache):
        return row
    detail = admit_after_erasure(row["detail_type"], json.loads(row["detail"]))
    if detail is None:
        return None
    return {**row, "detail": json.dumps(detail, sort_keys=True, separators=(",", ":"), default=str)}


def row_of(body: str) -> dict[str, str]:
    """One cold row from an EventBridge envelope; ValueError when it is not one."""
    envelope = json.loads(body)
    if not isinstance(envelope, dict):
        raise ValueError("not an EventBridge envelope")
    detail = envelope.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "") if isinstance(detail, dict) else ""
    event_id = str(envelope.get("id") or "")
    if not tenant_id or not event_id:
        raise ValueError("an audit event needs its id and a tenant")
    occurred_at = str(envelope.get("time") or "")
    row = {
        "tenant_id": tenant_id,
        "event_id": event_id,
        "source": str(envelope.get("source") or ""),
        "detail_type": str(envelope.get("detail-type") or ""),
        "occurred_at": occurred_at,
        "event_date": occurred_at[:10],
        "source_region": str(envelope.get("region") or ""),
        "source_account_id": str(envelope.get("account") or ""),
        "detail": json.dumps(detail, sort_keys=True, separators=(",", ":"), default=str),
    }
    row = {k: v for k, v in row.items() if k in COLUMN_TYPES}
    _check_renderable(row)
    return row


#: Room the MERGE's own text needs around one row's values (the target, the column
#: list twice, the CASTs and the UPDATE/INSERT clauses), well over what it uses.
_STATEMENT_OVERHEAD_BYTES = 8_192


def _check_renderable(row: dict[str, str]) -> None:
    """ValueError now, for this message alone, if the MERGE could not render a value.

    The MERGE renders the whole batch as one statement, so a value it refuses
    (a control character in a source or detail type) would otherwise fail every
    message in the batch and send good events to the DLQ with the bad one. The
    same holds for a row too large to fit Athena's statement limit even alone:
    the store splits a batch down to single rows, and that row would fail the rest.
    """
    from shared_utilities.cold_store import MAX_STATEMENT_BYTES, sql_string_literal

    rendered = 0
    for column, value in row.items():
        rendered += len(sql_string_literal(value, column, allow_backslash=True).encode("utf-8"))
    if rendered > MAX_STATEMENT_BYTES - _STATEMENT_OVERHEAD_BYTES:
        raise ValueError("audit event too large for one cold-tier MERGE")


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Drain one SQS batch into one Iceberg commit."""
    failures: list[dict[str, str]] = []
    rows: dict[tuple[str, str], dict[str, str]] = {}
    message_ids: list[str] = []
    erasing: dict[str, bool] = {}
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            row = row_of(record.get("body", ""))
        except (ValueError, TypeError) as exc:
            logger.warning(
                "Unarchivable audit message; isolating it to the DLQ",
                extra={"message_id": message_id, "error": type(exc).__name__},
            )
            failures.append({"itemIdentifier": message_id})
            continue
        try:
            admitted = _admit(row, erasing)
        except Exception:
            logger.exception("Erasure check failed; the batch will be redelivered")
            return {
                "batchItemFailures": [{"itemIdentifier": r["messageId"]} for r in event["Records"]]
            }
        if admitted is None:
            continue  # the tenant's erasure has started: only erasure events are kept
        rows[(row["tenant_id"], row["event_id"])] = admitted
        message_ids.append(message_id)
    if rows:
        try:
            cold_store().merge_batch(list(rows.values()))
        except Exception:
            logger.exception("Audit cold-tier batch write failed; the batch will be redelivered")
            failures.extend({"itemIdentifier": m} for m in message_ids)
        else:
            logger.info("Archived audit events", extra={"rows": len(rows)})
    return {"batchItemFailures": failures}

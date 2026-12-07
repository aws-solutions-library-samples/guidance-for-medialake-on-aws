"""Agents cost-fact archiver — hot to cold, owned by this domain.

WHY THIS LAMBDA EXISTS PER DOMAIN
---------------------------------
The ORDERING of a tier transition is generic and lives in
``shared_utilities.archival``, tested once. The things it operates on are not:
the natural key, the cold namespace, and what "the warm copy" means are all
domain knowledge. So each domain owns a thin archiver like this one, supplying
those four pieces, and no Lambda is ever shared across domains.

WHAT IT DOES
------------
A cost fact expires from the hot tier on its TTL. DynamoDB Streams delivers the
``REMOVE`` carrying ``OLD_IMAGE`` — the last moment the row exists — and this
worker MERGEs it into the agents Iceberg namespace before anything else drops it.
That is why TTL expiry is a tiering trigger and not a delete: the cold tier is
the durable record, and the hot window is only what the live UI reads.

Only ``CostFact`` removals are handled. Every other expiring item type in the
agents table is somebody else's concern, and silently archiving them would put
rows into a cost namespace that no cost query can interpret.

FAILURE HANDLING
----------------
Failures return as ``batchItemFailures`` so the stream redelivers and a
persistently failing record lands in the DLQ. Nothing is swallowed: a cost fact
that fails to archive is money that would otherwise exist nowhere once the hot
row is gone.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from infra.cold_mappings import (
    COST_FACTS_COLUMN_TYPES,
    COST_FACTS_KEY_COLUMNS,
    COST_FACTS_TABLE,
)

from shared_utilities import background_middleware
from shared_utilities.archival import process_expiry_batch
from shared_utilities.cold_store import AthenaIcebergColdStore

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()

#: A REMOVE caused by TTL expiry carries this service principal; a user
#: DeleteItem carries a different one, and is not a tiering trigger.
_TTL_PRINCIPAL = "dynamodb.amazonaws.com"

#: Iceberg target. Owned by the agents domain — the conformed cross-domain views
#: READ this namespace, they never write it, and no other domain writes it either.
#:
#: The catalog is passed explicitly because S3 Tables is addressed as
#: ``s3tablescatalog/{table_bucket}``, not as the bare catalog name; the bare form
#: resolves to no bucket and every query fails with a misleading "database not
#: found".
COLD_CATALOG = os.environ.get("COST_COLD_CATALOG", "s3tablescatalog")
COLD_DATABASE = os.environ.get("COST_COLD_DATABASE", "agents_cost")
COLD_TABLE = os.environ.get("COST_COLD_TABLE", COST_FACTS_TABLE)
COLD_WORKGROUP = os.environ.get("COST_COLD_WORKGROUP", "")

#: The published cold schema, from the one module that declares it. NOT redeclared
#: here: the CDK construct that creates the Iceberg table reads the same module,
#: and a drift between the two surfaces as an Athena "column not found" at
#: TTL-expiry time, on the only remaining copy of a cost record.
COLD_COLUMN_TYPES: dict[str, str] = COST_FACTS_COLUMN_TYPES
COLD_KEY_COLUMNS = COST_FACTS_KEY_COLUMNS

_cold_store: AthenaIcebergColdStore | None = None


def natural_key(record: dict[str, Any]) -> dict[str, str]:
    """MERGE predicate for one cost fact."""
    return {
        "tenant_id": str(record.get("tenant_id", "")),
        "fact_id": str(record.get("fact_id", "")),
    }


def flatten_fact(record: dict[str, Any]) -> dict[str, Any]:
    """Flatten a nested cost fact into the columnar cold shape.

    Nested maps are flattened rather than stored as structs so the conformed
    Athena views can project a column per concept without every consumer knowing
    the nesting — and so a dimension that does not carry a given quantity simply
    leaves that column null instead of forcing a union type.
    """
    cost = record.get("cost") or {}
    quantity = record.get("quantity") or {}
    caller = record.get("caller_context") or {}
    rate_ref = record.get("rate_ref") or {}

    flat: dict[str, Any] = {
        "tenant_id": record.get("tenant_id", ""),
        "fact_id": record.get("fact_id", ""),
        "occurred_at": record.get("occurred_at", ""),
        "schema_version": record.get("schema_version", ""),
        "dimension": record.get("dimension", ""),
        "source_service": record.get("source_service", ""),
        "provider": record.get("provider", ""),
        "resource_id": record.get("resource_id", ""),
        "region": record.get("region", ""),
        "agent_id": caller.get("agent_id", ""),
        "session_id": caller.get("session_id", ""),
        "turn_id": caller.get("turn_id", ""),
        "invocation_id": caller.get("invocation_id", ""),
        "amount": cost.get("amount"),
        "currency": cost.get("currency", "USD"),
        # Carried into cold so a downstream sum can still tell "unknown" from
        # "zero" — the distinction the hot tier is careful to preserve.
        "cost_status": cost.get("status", ""),
        "rate_version": rate_ref.get("rate_version", ""),
        "rate_effective_from": rate_ref.get("effective_from", ""),
    }
    if "input_tokens" in quantity:
        flat["input_tokens"] = quantity.get("input_tokens")
        flat["output_tokens"] = quantity.get("output_tokens")
    if "vcpu_seconds" in quantity:
        flat["vcpu_seconds"] = quantity.get("vcpu_seconds")
        flat["gb_seconds"] = quantity.get("gb_seconds")
    if "count" in quantity:
        flat["unit_count"] = quantity.get("count")
    return flat


def cold_store() -> AthenaIcebergColdStore:
    """Cached adapter — reused across warm invocations."""
    global _cold_store
    if _cold_store is None:
        _cold_store = AthenaIcebergColdStore(
            database=COLD_DATABASE,
            table=COLD_TABLE,
            workgroup=COLD_WORKGROUP,
            column_types=COLD_COLUMN_TYPES,
            key_columns=COLD_KEY_COLUMNS,
            catalog=COLD_CATALOG,
        )
    return _cold_store


def _deserialize(image: dict[str, Any]) -> dict[str, Any]:
    return {key: _deserializer.deserialize(value) for key, value in image.items()}


def expired_cost_facts(event: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Extract TTL-expired cost facts as ``(sequence_number, flattened_record)``.

    Filters to ``REMOVE`` on ``entityType == "CostFact"``, and to a TTL
    expiry only: a REMOVE caused by a user ``DeleteItem`` carries a non-service
    ``userIdentity.principalId`` and is NOT archived (deleting a cost fact by hand
    should not resurrect it in the cold tier). A service-expiry REMOVE carries
    ``userIdentity.principalId == "dynamodb.amazonaws.com"``; a REMOVE with no
    ``userIdentity`` at all is accepted, because the SQS/stream event-source
    filter has already scoped the batch to TTL expiries and the handler only
    re-checks. Other expiring item types in this table are not cost, and
    archiving them into a cost namespace would put rows there that no cost query
    can interpret.
    """
    out: list[tuple[str, dict[str, Any]]] = []
    for message in event.get("Records", []):
        record, identifier = _unwrap(message)
        if record.get("eventName") != "REMOVE":
            continue
        # A REMOVE whose principal is present and is NOT the TTL service is a
        # user delete, not an expiry — skip it.
        principal = (record.get("userIdentity") or {}).get("principalId")
        if principal is not None and principal != _TTL_PRINCIPAL:
            continue
        dynamodb = record.get("dynamodb") or {}
        old_image = dynamodb.get("OldImage")
        if not old_image:
            # Without OLD_IMAGE there is nothing left to archive; the row is gone.
            # Loud, because it means the stream view type is misconfigured.
            logger.error(
                "REMOVE carried no OldImage; cost fact cannot be archived",
                extra={"sequence_number": dynamodb.get("SequenceNumber")},
            )
            continue
        item = _deserialize(old_image)
        if item.get("entityType") != "CostFact":
            continue
        out.append((identifier or str(dynamodb.get("SequenceNumber", "")), flatten_fact(item)))
    return out


def _unwrap(message: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The stream record and the id a failure is reported by.

    Behind the dispatcher each SQS message's body is the stream record,
    unchanged, and a failure is reported by ``messageId``. A raw stream record
    (no ``body``) is reported by its sequence number.
    """
    if "body" in message:
        try:
            return json.loads(message.get("body") or "{}"), str(message.get("messageId", ""))
        except (TypeError, ValueError):
            logger.error(
                "Queue message body is not JSON", extra={"message_id": message.get("messageId")}
            )
            return {}, str(message.get("messageId", ""))
    return message, ""


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Archive expired cost facts, returning partial-batch failures."""
    records = expired_cost_facts(event)
    if not records:
        return {"batchItemFailures": []}

    def _on_error(item_identifier: str, exc: Exception) -> None:
        # A cost fact that fails to archive is money that will exist nowhere once
        # the hot row is gone, so this is an error with a metric, not a warning.
        logger.exception(
            "Cost fact archival failed; stream will redeliver",
            extra={"sequence_number": item_identifier, "error": str(exc)},
        )
        metrics.add_metric(name="CostFactArchiveFailed", unit=MetricUnit.Count, value=1)

    failures = process_expiry_batch(
        records,
        natural_key_fn=natural_key,
        cold_store=cold_store(),
        on_error=_on_error,
    )

    metrics.add_metric(
        name="CostFactArchived",
        unit=MetricUnit.Count,
        value=len(records) - len(failures),
    )
    return {"batchItemFailures": failures}

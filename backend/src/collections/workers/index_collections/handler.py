"""Collection index worker — DynamoDB Streams → OpenSearch.

The API writes DynamoDB only; this worker projects the core row into the
``collections-*`` index asynchronously. That keeps write latency off the search
path and makes search availability independent of the write path.

Only **core rows** (``SK=META#CORE``) are projected. Sharing does not need a
separate stream filter because it lives *on* the core row as the
``shared_with_users`` / ``shared_with_teams`` maps — a share change is a MODIFY
of the same item, which is exactly the drift the old ``SHARE#``-record design
had to special-case.

``sharedWith`` is flattened into a nested array so "shared with me" can be
queried without reading every collection.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

logger = Logger()
tracer = Tracer()
metrics = Metrics()

OPENSEARCH_ENDPOINT = os.environ.get("OPENSEARCH_ENDPOINT", "")
INDEX_NAME = os.environ.get("OPENSEARCH_COLLECTION_INDEX", "collections-0001")

#: Only the collection core row is projected.
_CORE_SK = "META#CORE"


def _number(raw: Any) -> int | float:
    """DynamoDB numbers arrive as strings; keep ints int."""
    number = Decimal(raw)
    return int(number) if number % 1 == 0 else float(number)


def _plain(value: Any) -> Any:
    """Convert a DynamoDB-typed value into a plain Python value.

    Input is a raw Streams image, so every value is a single-key attribute-value
    envelope. All ten DynamoDB types are handled: omitting one meant the envelope
    fell through to the generic-mapping branch and was indexed as a nested object
    like ``{"NS": ["1"]}`` instead of its value — a silently wrong document rather
    than a visible failure.
    """
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        # Single-key DynamoDB attribute-value envelopes.
        if len(value) == 1:
            ((kind, inner),) = value.items()
            if kind == "S":
                return inner
            if kind == "N":
                return _number(inner)
            if kind == "B":
                return inner
            if kind == "BOOL":
                return bool(inner)
            if kind == "NULL":
                return None
            if kind == "L":
                return [_plain(v) for v in inner]
            if kind == "M":
                return {k: _plain(v) for k, v in inner.items()}
            if kind == "SS":
                return list(inner)
            if kind == "NS":
                return [_number(v) for v in inner]
            if kind == "BS":
                return list(inner)
            # Not a type code we know. Fall through to the generic mapping below
            # so the record still indexes, but say so — silently shipping a
            # mis-shaped document is what this branch exists to surface. Not
            # raised: that would DLQ the record, and this path cannot be
            # exercised against a real stream during local review.
            logger.warning(
                "Unrecognized DynamoDB attribute envelope in collection image",
                extra={"attribute_kind": kind},
            )
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _document(item: dict[str, Any]) -> dict[str, Any]:
    """Build the OpenSearch document for a collection core row."""
    data = {k: _plain(v) for k, v in item.items() if k not in {"PK", "SK", "GSI4PK", "GSI4SK"}}

    shared_with: list[dict[str, Any]] = []
    for attribute, principal_type in (
        ("shared_with_users", "user"),
        ("shared_with_teams", "team"),
    ):
        grants = data.pop(attribute, None) or {}
        if isinstance(grants, dict):
            for principal_id, grant in grants.items():
                grant_data = grant if isinstance(grant, dict) else {}
                shared_with.append(
                    {
                        "principalId": principal_id,
                        "principalType": principal_type,
                        "permission": grant_data.get("permission", "viewer"),
                        "expiresAt": grant_data.get("expires_at"),
                    }
                )
    data["sharedWith"] = shared_with

    # Denormalised read authorization. Carrying auth as DATA is what lets the read query
    # be one `terms` filter instead of a nested query per share kind, and it keeps the
    # decision on the same document as the pagination — so a page is never shortened by
    # filtering applied after the search.
    #
    # Only grants that CANNOT expire go in. A time-bounded grant cannot be denormalised
    # without re-indexing at the instant it lapses, and a stale entry here would be a
    # leak; those stay in `sharedWith` and are matched with an expiry range.
    #
    # Prefixed so a team id can never be matched by an equal user id.
    readable_by: list[str] = []
    owner_id = _plain(data.get("owner_id"))
    if owner_id:
        readable_by.append(f"user:{owner_id}")
    owner_team_id = _plain(data.get("owner_team_id"))
    if owner_team_id:
        readable_by.append(f"team:{owner_team_id}")

    has_expiring = False
    for grant in shared_with:
        if grant.get("expiresAt"):
            has_expiring = True
            continue
        readable_by.append(f"{grant['principalType']}:{grant['principalId']}")

    # Deduplicated and ordered so the document is stable: an unstable field would make
    # every re-index look like a change to anything diffing documents.
    data["readable_by"] = sorted(set(readable_by))
    data["has_expiring_shares"] = has_expiring
    return data


def _document_id(item: dict[str, Any]) -> str:
    """Idempotent OpenSearch ``_id`` so retries overwrite rather than duplicate."""
    tenant_id = _plain(item.get("tenant_id")) or ""
    collection_id = _plain(item.get("collection_id")) or ""
    return f"{tenant_id}#{collection_id}"


def _is_core_row(keys: dict[str, Any]) -> bool:
    """Whether this stream record is a collection core row."""
    return _plain(keys.get("SK")) == _CORE_SK


@tracer.capture_method
def _index(client: Any, document_id: str, document: dict[str, Any]) -> None:
    client.index(index=INDEX_NAME, id=document_id, body=document, refresh=False)


@tracer.capture_method
def _delete(client: Any, document_id: str) -> None:
    try:
        client.delete(index=INDEX_NAME, id=document_id, refresh=False)
    except Exception as exc:  # noqa: BLE001
        # A delete for a document that was never indexed is not an error.
        if "not_found" in str(exc).lower() or "404" in str(exc):
            logger.info("Delete skipped — document absent", extra={"id": document_id})
            return
        raise


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Project collection core-row changes into OpenSearch.

    Returns ``batchItemFailures`` so a partial batch failure only retries the
    records that actually failed.
    """
    from opensearch_client import get_client

    # get_client() reads OPENSEARCH_ENDPOINT from the environment and takes no
    # arguments. The old conditional passed it positionally whenever the variable
    # WAS set -- i.e. always, in a real deployment -- so this crashed every run.
    client = get_client()

    indexed = 0
    deleted = 0
    failures: list[dict[str, str]] = []

    for record in event.get("Records", []):
        sequence_number = (record.get("dynamodb") or {}).get("SequenceNumber", "")
        try:
            dynamodb = record.get("dynamodb") or {}
            keys = dynamodb.get("Keys") or {}
            if not _is_core_row(keys):
                continue

            event_name = record.get("eventName")
            if event_name == "REMOVE":
                old_image = dynamodb.get("OldImage") or {}
                _delete(client, _document_id(old_image))
                deleted += 1
            else:
                new_image = dynamodb.get("NewImage") or {}
                if not new_image:
                    continue
                _index(client, _document_id(new_image), _document(new_image))
                indexed += 1
        except Exception:  # noqa: BLE001 - per-record isolation
            logger.exception("Failed to project record", extra={"sequence_number": sequence_number})
            metrics.add_metric(name="IndexDocumentFailed", unit=MetricUnit.Count, value=1)
            if not sequence_number:
                # Without a sequence number the record cannot be reported as a
                # partial failure, so swallowing it would silently drop the
                # change from the projection. Fail the batch instead.
                raise
            failures.append({"itemIdentifier": sequence_number})

    metrics.add_metric(name="CollectionsIndexed", unit=MetricUnit.Count, value=indexed)
    metrics.add_metric(name="CollectionsDeindexed", unit=MetricUnit.Count, value=deleted)
    logger.info(
        "Index batch complete",
        extra={"indexed": indexed, "deleted": deleted, "failed": len(failures)},
    )
    return {"batchItemFailures": failures}

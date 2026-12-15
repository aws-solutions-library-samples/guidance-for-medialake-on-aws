"""Self-contained terminal-failure → Human Review writer for the Worker.

The Worker is a standalone versioned artifact and cannot import the connectors domain
layer, so this mirrors ``connectors/domain/error_taxonomy`` + ``connectors/domain/human_review``
(the deterministic natural key + taxonomy) closely enough for the Worker's terminal-failure
path. The redrive worker uses the canonical domain modules for the
retryable-exhausted path; both converge on the SAME ``{PK, SK}`` so there is no duplicate.

On a terminal Asset Service rejection the Worker writes DIRECTLY to the shared Human Review
DynamoDB table and acks the message (no retry consumed). If the write cannot be performed
(no table configured, missing permission, cross-account), ``write_terminal_failure`` raises
so the caller fails the SQS batch item — the message then redrives to the Tier-1 DLQ and the
redrive worker writes Human Review from the primary account. No object is ever dropped.
"""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from typing import Any

import boto3

TAXONOMY_VERSION = 1
HUMAN_REVIEW_TTL_DAYS = 90

# Terminal error codes (permanent — do not retry). Everything else is retryable.
_TERMINAL: dict[str, tuple[str, str]] = {
    # code -> (failure_class, severity)
    "ACCESS_DENIED": ("delivery", "CRITICAL"),
    "BUCKET_ACCESS_DENIED": ("delivery", "CRITICAL"),
    "INVALID_CONFIGURATION": ("processing", "HIGH"),
    "CONFIGURATION_ERROR": ("processing", "HIGH"),
    "VALIDATION_ERROR": ("processing", "MEDIUM"),
    "PREFIX_FILTER_REJECTED": ("processing", "LOW"),
    # The asset service refused an object outside the connector's bucket and prefix
    # (3.6.0). Retrying cannot fix it: the connector's storage is fixed at creation.
    "LOCATION_OUTSIDE_ROOT": ("processing", "HIGH"),
    "UNRESOLVABLE_CLASSIFICATION": ("classification", "MEDIUM"),
    "CLASSIFICATION_FAILED": ("classification", "MEDIUM"),
}


def _normalize(code: str | None) -> str:
    return (code or "").strip().upper()


def is_terminal(error_code: str | None) -> bool:
    """True if the error is permanent (write directly to Human Review, no retry)."""
    return _normalize(error_code) in _TERMINAL


def _failure_class_and_severity(error_code: str) -> tuple[str, str]:
    return _TERMINAL.get(_normalize(error_code), ("processing", "MEDIUM"))


def _uri_hash(storage_uri: str) -> str:
    return hashlib.sha256(storage_uri.encode("utf-8")).hexdigest()


def review_key(
    tenant_id: str, connector_id: str, storage_uri: str, failure_class: str
) -> dict:
    """Deterministic natural key — matches connectors.domain.human_review.review_key."""
    return {
        "PK": f"TENANT#{tenant_id}#CONNECTOR#{connector_id}",
        "SK": f"HUMAN_REVIEW#{failure_class}#{_uri_hash(storage_uri)}",
    }


def _table_name() -> str:
    return os.environ.get("HUMAN_REVIEW_TABLE", "")


def write_terminal_failure(
    *,
    tenant_id: str,
    connector_id: str,
    storage_uri: str,
    error_code: str,
    original_event: str | None = None,
    origin: str = "realtime",
    dynamodb_resource: Any = None,
) -> bool:
    """Write a terminal failure directly to the Human Review store (put_item converges).

    Raises on any inability to write so the caller fails the SQS batch item (→ Tier-1 DLQ
    → redrive-worker Human Review), guaranteeing the object is never dropped.
    """
    table_name = _table_name()
    if not table_name:
        raise RuntimeError(
            "HUMAN_REVIEW_TABLE not configured — cannot write terminal failure"
        )

    failure_class, severity = _failure_class_and_severity(error_code)
    now = datetime.now(UTC)
    iso = now.isoformat()
    ttl = int(now.timestamp()) + HUMAN_REVIEW_TTL_DAYS * 86400

    item = {
        **review_key(tenant_id, connector_id, storage_uri, failure_class),
        "GSI1PK": f"TENANT#{tenant_id}",
        "GSI1SK": f"HUMAN_REVIEW#{iso}",
        "tenant_id": tenant_id,
        "connector_id": connector_id,
        "storage_uri": storage_uri,
        "failure_class": failure_class,
        "failure_type": failure_class,
        "error_code": _normalize(error_code),
        "retryability": "terminal",
        "severity": severity,
        "origin": origin,
        "taxonomy_version": TAXONOMY_VERSION,
        "status": "pending",
        "attempt_count": 1,
        "source_dlq": "WORKER_DIRECT",
        "original_event": original_event,
        "first_seen_at": iso,
        "last_seen_at": iso,
        "ttl": ttl,
    }
    ddb = dynamodb_resource or boto3.resource("dynamodb")
    ddb.Table(table_name).put_item(Item=item)
    return True

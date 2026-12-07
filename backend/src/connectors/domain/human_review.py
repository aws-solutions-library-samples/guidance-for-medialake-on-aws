"""Human Review store semantics.

The Human Review store is a shared, tenant-partitioned DynamoDB table where failed
ingestion objects land so no object is ever silently dropped. Two writers converge on it:
the **Worker** (terminal failures, written directly) and the **redrive worker** (retryable
failures whose Tier-1 DLQ retries are exhausted). They must converge **idempotently**, so
every item has a **deterministic natural key** derived from
``tenant + connector + storage_uri + failure-class`` — the same failed object always maps to
the same item (upsert, never a duplicate, never a double-counted backlog).

Each item carries an ``origin`` (``realtime`` | ``sync``) and moves through an
optimistic-concurrency state machine (``pending → replaying → resolved | discarded``) so
modify-and-replay and discard are final and cannot race a redrive.

Pure — no I/O. Persistence lives in the infra/repository layer.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

DEFAULT_TTL_DAYS = 90


def event_id_from_sk(sk: str) -> str:
    """URL-safe, reversible event id for a Human Review item's sort key.

    The item's identity is its ``SK`` (``HUMAN_REVIEW#{failure_class}#{uri_hash}``), which
    contains ``#`` and is not path-safe. Base64url (padding stripped) gives a stable,
    unique, path-safe id the API/UI can carry and resolve back to the exact item — replacing
    the previously-empty ``message_id`` that made every DLQ item unidentifiable.
    """
    return base64.urlsafe_b64encode(sk.encode("utf-8")).decode("ascii").rstrip("=")


def sk_from_event_id(event_id: str) -> str:
    """Inverse of ``event_id_from_sk``. Raises ValueError on a malformed id."""
    padding = "=" * (-len(event_id) % 4)
    try:
        return base64.urlsafe_b64decode(event_id + padding).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"invalid event id: {event_id}") from exc


class ReviewState(StrEnum):
    """Human Review item lifecycle states."""

    PENDING = "pending"
    REPLAYING = "replaying"
    RESOLVED = "resolved"
    DISCARDED = "discarded"


class Origin(StrEnum):
    """Which ingestion path produced the failure (realtime health excludes sync)."""

    REALTIME = "realtime"
    SYNC = "sync"


# Optimistic-concurrency state machine: current → allowed next states.
_TRANSITIONS: dict[ReviewState, frozenset[ReviewState]] = {
    ReviewState.PENDING: frozenset(
        {ReviewState.REPLAYING, ReviewState.RESOLVED, ReviewState.DISCARDED}
    ),
    # A replay can complete (resolved), be discarded, or fall back to pending if it re-fails.
    ReviewState.REPLAYING: frozenset(
        {ReviewState.RESOLVED, ReviewState.DISCARDED, ReviewState.PENDING}
    ),
    ReviewState.RESOLVED: frozenset(),  # terminal
    ReviewState.DISCARDED: frozenset(),  # terminal
}


def can_transition(current: str, target: str) -> bool:
    """True if ``current → target`` is a legal state-machine transition."""
    try:
        cur = ReviewState(current)
        tgt = ReviewState(target)
    except ValueError:
        return False
    return tgt in _TRANSITIONS[cur]


def allowed_transitions(current: str) -> set[str]:
    """The set of legal next states from ``current`` (empty for terminal states)."""
    try:
        cur = ReviewState(current)
    except ValueError:
        return set()
    return {s.value for s in _TRANSITIONS[cur]}


def _uri_hash(storage_uri: str) -> str:
    """Stable, bounded hash of the canonical storage URI (SK-safe, no special chars)."""
    return hashlib.sha256(storage_uri.encode("utf-8")).hexdigest()


def review_pk(tenant_id: str, connector_id: str) -> str:
    """Partition key — tenant-partitioned and connector-scoped (matches the connectors table)."""
    return f"TENANT#{tenant_id}#CONNECTOR#{connector_id}"


def review_sk(storage_uri: str, failure_class: str) -> str:
    """Deterministic sort key from ``failure_class`` + ``storage_uri`` (idempotent convergence)."""
    return f"HUMAN_REVIEW#{failure_class}#{_uri_hash(storage_uri)}"


def review_key(
    tenant_id: str, connector_id: str, storage_uri: str, failure_class: str
) -> dict[str, str]:
    """The deterministic natural key ``{PK, SK}`` for a failed object."""
    return {
        "PK": review_pk(tenant_id, connector_id),
        "SK": review_sk(storage_uri, failure_class),
    }


def build_review_item(
    *,
    tenant_id: str,
    connector_id: str,
    storage_uri: str,
    failure_class: str,
    failure_type: str,
    error_code: str,
    retryability: str,
    severity: str,
    origin: str = Origin.REALTIME.value,
    original_event: str | None = None,
    taxonomy_version: int = 1,
    now: datetime | None = None,
    ttl_days: int = DEFAULT_TTL_DAYS,
) -> dict[str, Any]:
    """Build the full Human Review item for a first write.

    On convergence (the same key seen again) the repository merges: ``first_seen_at``,
    ``PK``/``SK``, and ``status`` are preserved (via ``if_not_exists``) while ``last_seen_at``,
    ``attempt_count``, and ``retry_history`` accumulate — so the direct-write and
    redrive-exhausted writers never create a duplicate.
    """
    ts = (now or datetime.now(UTC)).astimezone(UTC)
    iso = ts.isoformat()
    ttl = int(ts.timestamp()) + ttl_days * 86400
    return {
        **review_key(tenant_id, connector_id, storage_uri, failure_class),
        "GSI1PK": f"TENANT#{tenant_id}",
        "GSI1SK": f"HUMAN_REVIEW#{iso}",
        "tenant_id": tenant_id,
        "connector_id": connector_id,
        "storage_uri": storage_uri,
        "failure_class": failure_class,
        "failure_type": failure_type,
        "error_code": error_code,
        "retryability": retryability,
        "severity": severity,
        "origin": origin,
        "taxonomy_version": taxonomy_version,
        "status": ReviewState.PENDING.value,
        "attempt_count": 1,
        "retry_history": [{"at": iso, "error_code": error_code, "retryability": retryability}],
        "original_event": original_event,
        "first_seen_at": iso,
        "last_seen_at": iso,
        "ttl": ttl,
    }

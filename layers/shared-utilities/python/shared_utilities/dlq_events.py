"""Failed-message (DLQ event) store semantics — pure, no I/O.

The platform failed-message store is a tenant-partitioned DynamoDB table where
every message that reaches a dead-letter queue lands, so no unit of work is ever
silently lost. Persistence lives in the repository layer; this module owns only
the key scheme and the state machine.

Three properties carry the design, all ported from the connector-local
``human_review.py`` that proved them in production:

**Deterministic natural keys.** The sort key is derived from
``domain + failure_class + dedupe_key`` rather than a message id, so the *same*
failed thing always maps to the *same* item. Two writers converging on it — the
escalator seeing a redelivery, or a worker writing a terminal failure directly —
upsert rather than duplicate. Without this, a flood of identical failures inflates
the backlog count and the operator sees 400 rows for one problem.

**Optimistic-concurrency state machine.** ``pending → replaying →
resolved | discarded`` with terminal states final, so a replay cannot race a
discard and a message cannot be replayed twice concurrently. These are the two
failure modes that make a replay tool dangerous rather than useful.

**Reversible, path-safe, self-contained event ids.** An item's identity is its
full key — the tenant partition AND the sort key — which contains ``#`` and is not
URL-safe. :func:`event_id` encodes both as one base64url id the API and UI can carry,
and :func:`event_key_from_id` resolves it back to the exact item. Encoding only the
sort key (the earlier shape) made every item unreachable without a separate
``tenantId`` that the inbox UI never had, because the inbox lists across tenants.

New here, versus the connector original: a ``GROUP#`` key so the inbox can collapse
identical failure signatures into one row with a count, and a ``domain`` dimension
so one table serves every service instead of one table per service.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

__all__ = [
    "DEFAULT_TTL_DAYS",
    "PLATFORM_SCOPE",
    "DlqEventState",
    "allowed_transitions",
    "build_dlq_event_item",
    "can_transition",
    "dedupe_hash",
    "dlq_event_key",
    "dlq_event_pk",
    "dlq_event_sk",
    "event_id",
    "event_key_from_id",
    "group_id",
    "group_key",
    "parse_group_id",
    "status_index_pk",
]

DEFAULT_TTL_DAYS = 90

#: Partition used when a message carries no resolvable tenant. Visible only to
#: platform administrators. Every service is expected to stamp ``tenant_id`` into
#: its message attributes precisely so this partition stays close to empty; the
#: escalator emits a metric when it has to fall back here, so the residual gap is
#: measurable rather than invisible.
PLATFORM_SCOPE = "PLATFORM"


class DlqEventState(StrEnum):
    """Failed-message lifecycle states."""

    PENDING = "pending"
    REPLAYING = "replaying"
    RESOLVED = "resolved"
    DISCARDED = "discarded"


# Current → allowed next states.
_TRANSITIONS: dict[DlqEventState, frozenset[DlqEventState]] = {
    DlqEventState.PENDING: frozenset(
        {DlqEventState.REPLAYING, DlqEventState.RESOLVED, DlqEventState.DISCARDED}
    ),
    # A replay can complete, be discarded, or fall back to pending if it re-fails —
    # the fallback is what stops a failed replay stranding an item in a state no
    # operator action can leave.
    DlqEventState.REPLAYING: frozenset(
        {DlqEventState.RESOLVED, DlqEventState.DISCARDED, DlqEventState.PENDING}
    ),
    DlqEventState.RESOLVED: frozenset(),  # terminal
    DlqEventState.DISCARDED: frozenset(),  # terminal
}


def can_transition(current: str, target: str) -> bool:
    """True if ``current → target`` is a legal transition.

    Returns ``False`` for unrecognised states rather than raising: a stored value
    from a future schema must not be transitionable by an older reader.
    """
    try:
        cur = DlqEventState(current)
        tgt = DlqEventState(target)
    except ValueError:
        return False
    return tgt in _TRANSITIONS[cur]


def allowed_transitions(current: str) -> set[str]:
    """The legal next states from ``current`` (empty for terminal or unknown states)."""
    try:
        cur = DlqEventState(current)
    except ValueError:
        return set()
    return {state.value for state in _TRANSITIONS[cur]}


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def dedupe_hash(dedupe_key: str) -> str:
    """Stable, bounded, key-safe hash of whatever identifies the failed thing.

    Callers pass the most specific stable identifier they have — an S3 URI, an
    asset id, an entity id. Hashing keeps the sort key bounded and free of the
    ``#`` and whitespace that raw URIs contain.
    """
    return hashlib.sha256(dedupe_key.encode("utf-8")).hexdigest()


def dlq_event_pk(tenant_id: str | None) -> str:
    """Partition key — tenant-partitioned, falling back to the platform scope."""
    tenant = (tenant_id or "").strip()
    return f"TENANT#{tenant}" if tenant else PLATFORM_SCOPE


def dlq_event_sk(domain: str, failure_class: str, dedupe_key: str) -> str:
    """Deterministic sort key: ``DLQEVENT#{domain}#{failure_class}#{hash}``."""
    return f"DLQEVENT#{domain}#{failure_class}#{dedupe_hash(dedupe_key)}"


def dlq_event_key(
    tenant_id: str | None, domain: str, failure_class: str, dedupe_key: str
) -> dict[str, str]:
    """The deterministic natural key ``{PK, SK}`` for a failed message."""
    return {
        "PK": dlq_event_pk(tenant_id),
        "SK": dlq_event_sk(domain, failure_class, dedupe_key),
    }


def group_key(domain: str, error_code: str) -> str:
    """GSI3 partition collapsing identical failure signatures into one inbox row.

    Grouping on ``(domain, error_code)`` rather than including the failure class
    is deliberate: an operator triaging "44 of ASSET_NOT_FOUND in entities" wants
    one row and one bulk action, and the error code is the axis they reason about.
    """
    return f"GROUP#{domain}#{error_code}"


def group_id(domain: str, error_code: str) -> str:
    """URL-safe id for a failure group, resolvable back via :func:`parse_group_id`."""
    return _b64url(group_key(domain, error_code))


def status_index_pk(status: str) -> str:
    """GSI1 partition: every item in one lifecycle state, across all tenants.

    Platform-wide on purpose. The inbox is the platform plane's view — the operator
    triaging failures has to see every tenant's, and the earlier
    ``TENANT#{t}#STATUS#{s}`` partition made the default view show only the
    unattributed ``PLATFORM`` scope. A tenant narrows the result as a filter.
    """
    return f"STATUS#{status}"


# ---------------------------------------------------------------------------
# Reversible ids
# ---------------------------------------------------------------------------


def _b64url(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


#: Separates the partition and sort key inside an event id. Neither half can
#: contain it: tenant ids and the ``DLQEVENT#…`` sort key are ``#``-joined tokens.
_KEY_SEPARATOR = "|"


def _b64url_decode(value: str, what: str) -> str:
    """Strict inverse of :func:`_b64url`.

    Strict (``validate=True``) because the permissive default silently discards
    characters outside the base64 alphabet, so ``"!!!!"`` would decode to an empty
    string and then look up a nonexistent key — surfacing a corrupt id as a 404
    "not found" instead of a 400 "bad id". An empty decode is rejected likewise.
    """
    if not value:
        raise ValueError(f"invalid {what}: empty")
    # ``urlsafe_b64decode`` has no ``validate`` option, so translate the URL-safe
    # alphabet to the standard one and validate there instead.
    normalized = value.replace("-", "+").replace("_", "/")
    padding = "=" * (-len(normalized) % 4)
    try:
        decoded = base64.b64decode(normalized + padding, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"invalid {what}: {value}") from exc
    if not decoded:
        raise ValueError(f"invalid {what}: {value}")
    return decoded


def event_id(pk: str, sk: str) -> str:
    """URL-safe, reversible id for a stored item: its partition AND sort key."""
    return _b64url(f"{pk}{_KEY_SEPARATOR}{sk}")


def event_key_from_id(value: str) -> tuple[str, str]:
    """Inverse of :func:`event_id`: ``(PK, SK)``.

    The id is caller input, so the decoded key must have exactly the shapes this
    module mints — a ``TENANT#{id}`` or ``PLATFORM`` partition and a ``DLQEVENT#``
    sort key — or it is rejected rather than used to address some other row.

    Raises:
        ValueError: If the id is malformed. Callers should surface this as a 400,
            never as a 404 — a corrupt id and a missing item are different bugs.
    """
    decoded = _b64url_decode(value, "event id")
    pk, separator, sk = decoded.partition(_KEY_SEPARATOR)
    tenant = pk.removeprefix("TENANT#")
    valid_pk = pk == PLATFORM_SCOPE or (pk.startswith("TENANT#") and tenant and "#" not in tenant)
    if not separator or not valid_pk or not sk.startswith("DLQEVENT#"):
        raise ValueError(f"invalid event id: {value}")
    return pk, sk


def parse_group_id(value: str) -> tuple[str, str]:
    """Inverse of :func:`group_id`: ``(domain, error_code)``.

    Raises:
        ValueError: If the id is malformed or not a ``GROUP#{domain}#{code}`` key.
    """
    parts = _b64url_decode(value, "group id").split("#")
    if len(parts) != 3 or parts[0] != "GROUP" or not parts[1] or not parts[2]:
        raise ValueError(f"invalid group id: {value}")
    return parts[1], parts[2]


# ---------------------------------------------------------------------------
# Item construction
# ---------------------------------------------------------------------------


def build_dlq_event_item(
    *,
    tenant_id: str | None,
    domain: str,
    dedupe_key: str,
    failure_class: str,
    error_code: str,
    retryability: str,
    severity: str,
    queue_name: str = "",
    source_dlq_arn: str = "",
    replay_target_url: str = "",
    original_message: str | None = None,
    message_attributes: dict[str, Any] | None = None,
    taxonomy_version: int = 1,
    now: datetime | None = None,
    ttl_days: int = DEFAULT_TTL_DAYS,
) -> dict[str, Any]:
    """Build the full item for a first write.

    On convergence — the same deterministic key seen again — the repository merges
    rather than overwrites: ``first_seen_at``, ``PK``/``SK`` and ``status`` are
    preserved via ``if_not_exists`` while ``last_seen_at``, ``attempt_count`` and
    ``retry_history`` accumulate. That is what makes the direct-write and
    escalator paths converge on one item with an honest attempt count.

    ``replay_target_url`` is captured at escalation time from the dead-letter
    queue's tag, which is why replay needs no per-domain code: the item already
    knows where it came from and therefore where it goes back to.
    """
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    iso = stamp.isoformat()
    ttl = int(stamp.timestamp()) + ttl_days * 86400
    return {
        **dlq_event_key(tenant_id, domain, failure_class, dedupe_key),
        # Inbox query: pending items across every tenant, oldest first.
        "GSI1PK": status_index_pk(DlqEventState.PENDING.value),
        "GSI1SK": iso,
        # Platform-wide per-domain triage.
        "GSI2PK": f"DOMAIN#{domain}",
        "GSI2SK": iso,
        # Collapsed failure groups.
        "GSI3PK": group_key(domain, error_code),
        "GSI3SK": iso,
        "tenant_id": (tenant_id or "").strip(),
        "domain": domain,
        "dedupe_key": dedupe_key,
        "failure_class": failure_class,
        "error_code": error_code,
        "retryability": retryability,
        "severity": severity,
        "queue_name": queue_name,
        "source_dlq_arn": source_dlq_arn,
        "replay_target_url": replay_target_url,
        "taxonomy_version": taxonomy_version,
        "status": DlqEventState.PENDING.value,
        "attempt_count": 1,
        "retry_history": [{"at": iso, "error_code": error_code, "retryability": retryability}],
        "original_message": original_message,
        "message_attributes": message_attributes or {},
        "first_seen_at": iso,
        "last_seen_at": iso,
        "ttl": ttl,
    }


def canonical_dedupe_key(payload: Any) -> str:
    """Derive a stable dedupe key from an arbitrary payload as a last resort.

    Preferred order is always a real identifier the caller knows (a storage URI,
    an asset id). When none exists, a canonical JSON encoding of the payload at
    least makes byte-identical redeliveries converge instead of creating an item
    per delivery. Key ordering is forced so dict iteration order cannot change the
    hash between runtimes.
    """
    try:
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return str(payload)

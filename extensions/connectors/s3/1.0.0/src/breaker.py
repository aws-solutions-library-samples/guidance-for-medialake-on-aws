"""Self-contained Asset Service circuit breaker for the Worker.

The Worker cannot import the connectors domain layer, so this mirrors
``connectors/domain/breaker_state`` closely enough for the Worker's ingest path. Each Worker
instance keeps an in-memory breaker (fast — no per-call read) and snapshots its state to the
shared Human Review table (``SK=BREAKER#ASSET_SERVICE``) **only on band transitions**, so the
API can render the fleet-visible breaker state and gate replay/bulk actions.

Behaviour: after ``FAILURE_THRESHOLD`` consecutive Asset-Service *availability* failures
(connection/timeout/5xx) the breaker OPENs and ``guard()`` fails fast (the SQS message
redrives instead of hammering a struggling Asset Service). After ``RECOVERY_TIMEOUT`` it
half-opens to probe; ``HALF_OPEN_SUCCESSES`` successes close it. A 4xx is a *live* Asset
Service, so it counts as a success for the breaker.
"""

from __future__ import annotations

import logging
import os
import time
from decimal import Decimal
from typing import Any

import boto3

logger = logging.getLogger(__name__)

FAILURE_THRESHOLD = 5
RECOVERY_TIMEOUT_SECONDS = 30
HALF_OPEN_SUCCESSES = 3

CLOSED = "closed"
HALF_OPEN = "half_open"
OPEN = "open"

_SK = "BREAKER#ASSET_SERVICE"

# In-memory snapshot for this Lambda instance; lazily hydrated from the shared store once.
_snap: dict[str, Any] = {
    "state": CLOSED,
    "failure_count": 0,
    "half_open_successes": 0,
    "opened_at": 0.0,
    "waiting": 0,
}
_hydrated = False
_ddb_resource = None


class BreakerOpenError(Exception):
    """Raised by ``guard()`` when the breaker is OPEN — the caller must fail fast."""


def _table():
    global _ddb_resource  # noqa: PLW0603
    name = os.environ.get("HUMAN_REVIEW_TABLE", "")
    if not name:
        return None
    if _ddb_resource is None:
        _ddb_resource = boto3.resource("dynamodb")
    return _ddb_resource.Table(name)


def _key() -> dict[str, str]:
    tenant = os.environ.get("TENANT_ID", "")
    connector = os.environ.get("CONNECTOR_ID", "")
    return {"PK": f"TENANT#{tenant}#CONNECTOR#{connector}", "SK": _SK}


def _hydrate() -> None:
    global _snap, _hydrated  # noqa: PLW0603
    if _hydrated:
        return
    _hydrated = True
    table = _table()
    if table is None:
        return
    try:
        item = table.get_item(Key=_key()).get("Item")
        if item:
            _snap = {
                "state": str(item.get("state", CLOSED)),
                "failure_count": int(item.get("failure_count", 0) or 0),
                "half_open_successes": int(item.get("half_open_successes", 0) or 0),
                "opened_at": float(item.get("opened_at", 0.0) or 0.0),
                "waiting": int(item.get("waiting", 0) or 0),
            }
    except Exception:  # a hydrate failure must never break ingestion
        pass


def _epoch_decimal(value: float) -> Decimal:
    """Epoch seconds as a DynamoDB-writable number.

    boto3 rejects Python floats outright (``TypeError: Float types are not supported``),
    so every timestamp in the snapshot has to go over the wire as a Decimal. ``str()``
    first — ``Decimal(float)`` would carry the binary-float artefacts into the item.
    """
    return Decimal(str(round(float(value), 3)))


def _persist() -> None:
    table = _table()
    if table is None:
        return
    item: dict[str, Any] = {
        **_key(),
        **_snap,
        "opened_at": _epoch_decimal(_snap.get("opened_at", 0.0)),
        "entity_type": "breaker",
        "updated_at": _epoch_decimal(time.time()),
    }
    try:
        table.put_item(Item=item)
    except Exception:
        # Persistence is best-effort — the local in-memory breaker still protects the
        # call path — but it must not fail *silently*: a permanently unwritable store
        # means the API renders stale fleet state and replay gating goes blind.
        logger.exception("Failed to persist breaker state", extra={"breaker_state": _snap["state"]})


def _effective_state(now: float) -> str:
    if _snap["state"] == OPEN and (now - _snap["opened_at"]) >= RECOVERY_TIMEOUT_SECONDS:
        return HALF_OPEN
    return _snap["state"]


def guard() -> None:
    """Raise BreakerOpenError if the breaker is OPEN (so the caller redrives instead of calling)."""
    _hydrate()
    now = time.time()
    if _effective_state(now) == OPEN:
        _snap["waiting"] = _snap.get("waiting", 0) + 1
        raise BreakerOpenError("Asset Service circuit breaker is OPEN")


def on_success() -> None:
    """Record a live Asset Service response (2xx/4xx). Closes a half-open breaker on recovery."""
    _hydrate()
    now = time.time()
    effective = _effective_state(now)
    prev = _snap["state"]
    if effective == HALF_OPEN:
        successes = _snap["half_open_successes"] + 1
        if successes >= HALF_OPEN_SUCCESSES:
            _reset()
        else:
            _snap.update(state=HALF_OPEN, half_open_successes=successes)
        if _snap["state"] != prev:
            _persist()
        return
    if prev != CLOSED or _snap["failure_count"] != 0:
        _reset()
        if prev != CLOSED:
            _persist()


def on_failure() -> None:
    """Record an Asset Service availability failure (connection/timeout/5xx). May trip OPEN."""
    _hydrate()
    now = time.time()
    effective = _effective_state(now)
    prev = _snap["state"]
    if effective in (HALF_OPEN, OPEN):
        # A probe failed, or already open → (re)open.
        _snap.update(
            state=OPEN,
            failure_count=_snap["failure_count"] + 1,
            opened_at=now,
            half_open_successes=0,
        )
        if prev != OPEN:
            _persist()
        return
    failures = _snap["failure_count"] + 1
    if failures >= FAILURE_THRESHOLD:
        _snap.update(state=OPEN, failure_count=failures, opened_at=now, half_open_successes=0)
        _persist()
    else:
        _snap.update(state=CLOSED, failure_count=failures)


def _reset() -> None:
    _snap.update(state=CLOSED, failure_count=0, half_open_successes=0, opened_at=0.0, waiting=0)

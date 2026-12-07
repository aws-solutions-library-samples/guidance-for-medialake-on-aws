"""Parking an indexer write that reached a missing content index.

``action.auto_create_index`` refuses a write to a missing family index rather than creating
a dynamic one, so a tenant whose index is still provisioning answers ``index_not_found``.
The write is parked and retried for up to 24 hours, dropped if the tenant is tombstoned,
and dead-lettered when the window runs out.

**Why parking rather than retrying in place.** The write fails because the tenant's index
does not exist yet, which reconcile fixes in seconds to minutes — longer if the capacity
guard refused it and an operator has to add capacity. Retrying on the indexer's own
queue would either burn its visibility-timeout budget and dead-letter inside a few
minutes, or hold the indexer's concurrency for a provisioning window it cannot shorten. A
separate parked queue lets the write wait without blocking live traffic, and gives the
wait its own age alarm, so "writes are piling up for a tenant whose index never came up"
is one alarm rather than an inference from a DLQ.

**Why the tombstone is checked on the way out as well as on the way in.** A tenant can be
erased while its writes sit parked. Re-parking them forever would keep an erased tenant's
data in a queue for a day; dead-lettering them would put it in a DLQ for longer and ask an
operator to look at it. They are dropped.

This module holds the decision and the envelope. The queue send is the caller's, because
only the owner knows its parked queue. The decision itself is
``tenant_index.park_outcome``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit

from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import ParkOutcome, park_outcome
from shared_utilities.time_utils import to_iso

__all__ = [
    "PARKED_DROPPED_METRIC",
    "PARKED_KEY",
    "PARKED_WRITES_METRIC",
    "ParkedEnvelope",
    "handle_failure",
    "parked_body",
    "queue_url",
    "unwrap",
]

logger = Logger(child=True)


def _count(metrics: Any, name: str) -> None:
    if metrics is not None:
        metrics.add_metric(name=name, unit=MetricUnit.Count, value=1)


#: The key a parked envelope wraps the original message body under. A wrapper rather than
#: extra keys on the body: the body is another domain's event envelope, and adding fields
#: to it would reach the indexer's own parsing as if the publisher had sent them.
PARKED_KEY = "_parked"

#: Counted when a write is parked.
PARKED_WRITES_METRIC = "IndexWriteParked"

#: Counted when a parked write is dropped because its tenant is tombstoned.
PARKED_DROPPED_METRIC = "IndexWriteDroppedErasedTenant"


class ParkedEnvelope:
    """The parking metadata that travels with a parked message.

    Attributes:
        tenant: The tenant whose index was missing.
        family: The family the write targeted.
        first_parked_at: When this message was FIRST parked, carried forward across every
            re-park. Without it each re-park would restart the 24-hour window and a write
            for an index that never comes up would be retried for ever.
        attempts: How many times it has been parked.
        reason: The error text, for the operator reading the queue.
    """

    __slots__ = ("attempts", "family", "first_parked_at", "reason", "tenant")

    def __init__(
        self,
        tenant: str,
        family: str,
        first_parked_at: str,
        attempts: int = 1,
        reason: str = "",
    ) -> None:
        self.tenant = tenant
        self.family = family
        self.first_parked_at = first_parked_at
        self.attempts = attempts
        self.reason = reason

    def detail(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant,
            "family": self.family,
            "firstParkedAt": self.first_parked_at,
            "attempts": self.attempts,
            "reason": self.reason,
        }


def unwrap(raw: Mapping[str, Any]) -> tuple[dict[str, Any], ParkedEnvelope | None]:
    """Split a message into the original body and its parking metadata, if any.

    An indexer calls this on every message it reads, so one code path serves its live
    queue and its parked queue.
    """
    parked = raw.get(PARKED_KEY)
    if not isinstance(parked, Mapping):
        return dict(raw), None
    body = parked.get("body")
    return (
        dict(body) if isinstance(body, Mapping) else {},
        ParkedEnvelope(
            tenant=str(parked.get("tenant_id") or ""),
            family=str(parked.get("family") or ""),
            first_parked_at=str(parked.get("firstParkedAt") or ""),
            attempts=int(parked.get("attempts") or 1),
            reason=str(parked.get("reason") or ""),
        ),
    )


def parked_body(
    body: Mapping[str, Any],
    *,
    tenant: str,
    family: Family | str,
    error: BaseException,
    previous: ParkedEnvelope | None = None,
    now: datetime | None = None,
) -> str:
    """The JSON body to send to the parked queue, keeping the original first-parked time."""
    stamp = to_iso(now or datetime.now(UTC))
    envelope = ParkedEnvelope(
        tenant=tenant,
        family=Family(family).value,
        first_parked_at=(previous.first_parked_at if previous else stamp) or stamp,
        attempts=(previous.attempts + 1) if previous else 1,
        reason=f"{type(error).__name__}: {error}"[:512],
    )
    return json.dumps({PARKED_KEY: {**envelope.detail(), "body": dict(body)}})


def handle_failure(
    error: BaseException,
    body: Mapping[str, Any],
    *,
    tenant: str,
    family: Family | str,
    row: Any,
    send: Any,
    previous: ParkedEnvelope | None = None,
    metrics: Any = None,
    now: datetime | None = None,
) -> ParkOutcome:
    """Park, drop, dead-letter or re-raise one failed indexer write.

    Args:
        error: What the write raised.
        body: The message body to park, without any parking wrapper.
        tenant: The tenant the write was for.
        family: The family the write targeted.
        row: The tenant's ``CONTENTINDEX`` row, or ``None``.
        send: ``send(json_body)`` onto the owner's parked queue.
        previous: This message's existing parking metadata, when it is already parked.
        metrics: Powertools ``Metrics``, if the caller counts.
        now: Injectable clock.

    Returns:
        What was done. ``PARK`` and ``DROP`` mean the caller is finished with the message;
        the other two re-raise, so the caller never has to decide.

    Raises:
        BaseException: ``error`` itself, when it is not a missing index (``RAISE``) or the
            parking window has run out (``DEAD_LETTER``). Re-raising the original keeps the
            indexer's DLQ message readable: a wrapper would hide the cause one level down.
    """
    clock = (lambda: now) if now is not None else (lambda: datetime.now(UTC))
    outcome = park_outcome(
        error,
        row=row,
        first_parked_at=(previous.first_parked_at if previous else None) or None,
        now=clock,
    )
    if outcome is ParkOutcome.DROP:
        _count(metrics, PARKED_DROPPED_METRIC)
        logger.info(
            "Dropped a write for an erased tenant",
            extra={"tenant_id": tenant, "family": Family(family).value},
        )
        return outcome
    if outcome is ParkOutcome.PARK:
        send(
            parked_body(body, tenant=tenant, family=family, error=error, previous=previous, now=now)
        )
        _count(metrics, PARKED_WRITES_METRIC)
        logger.warning(
            "Parked a write whose index is missing",
            extra={
                "tenant_id": tenant,
                "family": Family(family).value,
                "attempts": (previous.attempts + 1) if previous else 1,
                "error": str(error),
            },
        )
        return outcome
    raise error


def queue_url(env: str) -> str:
    """The parked queue's URL, or a loud failure.

    A missing URL must not degrade into "raise the original error": that would send every
    write for a provisioning tenant to the indexer's DLQ within minutes of a deploy that
    forgot one environment variable, which is the opposite of parking.
    """
    url = os.environ.get(env, "")
    if not url:
        raise RuntimeError(f"{env} is not configured; a write cannot be parked")
    return url

"""Cross-container storage for composed observability payloads.

**The problem this exists to solve.** The composer already had a 30-second in-process
cache, and it was almost never hitting. Measured on the deployed stack, a single page
load issued five requests and *every one of them was a cold start* — five separate
Lambda containers, five empty in-process caches, five full compositions of the same
window. A per-container cache cannot dedupe concurrent requests, and with no
provisioned concurrency there is no warm container to land on. So the cache that was
supposed to collapse a page load into one composition was collapsing nothing.

This store moves the cache somewhere every container can see it.

**Why not a scheduled precompute.** That was the first design, and the cost arithmetic
killed it — which is exactly what the cost notes in
:mod:`services.health_service` predicted. One full composition requests on the order of
1,400 CloudWatch metrics (125 ``SEARCH`` expressions fanning out across the account's
Lambdas, plus three per queue). At $0.01 per 1,000 metrics, a 60-second schedule is
roughly $600/month and a 5-minute schedule is roughly $120/month, whether or not
anybody has the page open. A read-through cache costs in proportion to actual use and
is *cheaper* than the status quo, because concurrent readers now share one composition
instead of each buying their own.

**Storage shape.** One item per (kind, window), holding the rendered payload rather
than the intermediate ``ComposedHealth``. Rendered, because that is what the route
returns and what a reader needs — round-tripping the dataclass graph would add a
serialization format to maintain for no benefit, and the payloads are already pure
JSON by construction.

- ``PK`` = ``SNAPSHOT``
- ``SK`` = ``{kind}#{window}`` — e.g. ``TIMELINE#24h``
- ``payload`` — gzipped, base64-encoded JSON (see :func:`_encode`)
- ``computed_at`` — epoch seconds, float; the reader's staleness clock
- ``lease_until`` — epoch seconds; present only while a writer holds the refresh lease
- ``ttl`` — DynamoDB TTL, so an abandoned window reaps itself

The payload is compressed because it is genuinely large: the 24-hour timeline response
measured 55 KB of JSON, and a 30-day window is larger. DynamoDB's item ceiling is
400 KB, so storing it raw would work today and fail later on a wider deployment —
compression buys roughly an order of magnitude of headroom for a few milliseconds of
CPU.

**Why the lease lives on the same item.** ``UpdateItem`` creates an item that does not
exist, so one conditional update both claims the lease and works on a cold key. A
separate lease item would need its own create-or-claim dance and could drift out of
sync with the payload it guards.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = [
    "HealthSnapshot",
    "HealthSnapshotRepository",
    "SNAPSHOT_PARTITION",
    "SnapshotState",
]

#: Single partition. Every item in this table belongs to one deployment already — the
#: table name carries ``{prefix}-{env}-`` — so partitioning by anything finer would
#: split a handful of items across keys for no read-pattern benefit. The item count is
#: bounded by (kinds x windows), which is under twenty.
SNAPSHOT_PARTITION = "SNAPSHOT"

#: How long a stored payload is served without revalidating. Matches the composer's
#: in-process TTL so the two layers agree on what "fresh" means.
FRESH_SECONDS = 30

#: How long a stale payload may still be served while a refresh runs behind it.
#:
#: This is the stale-while-revalidate window, and it is the whole latency win: a reader
#: that finds a stale snapshot returns it in one ``GetItem`` — tens of milliseconds
#: instead of a multi-second composition — and the refresh happens on the request that
#: won the lease. Ten minutes is generous on purpose. Every payload carries
#: ``observedAt``, which the UI already renders, so staleness is visible rather than
#: implied; and a ten-minute-old band chart is still a vastly better answer than a
#: blank panel behind a spinner.
MAX_STALE_SECONDS = 600

#: How long a refresh lease is held before another writer may steal it.
#:
#: Longer than the API Lambda's 35-second timeout, so a container that dies mid-refresh
#: cannot leave a lease that outlives the work it was protecting *and* cannot have the
#: lease stolen while it is still legitimately composing.
LEASE_SECONDS = 45

#: How long an untouched snapshot survives. An hour, so a window nobody visits stops
#: costing storage, and a deployment that changes shape does not keep answering from a
#: snapshot describing the old one.
RETENTION_SECONDS = 3600


def _encode(payload: dict[str, Any]) -> str:
    """JSON -> gzip -> base64, for a payload measured at tens of kilobytes."""
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.b64encode(gzip.compress(raw, compresslevel=6)).decode()


def _decode(stored: str) -> dict[str, Any]:
    """The inverse of :func:`_encode`."""
    return json.loads(gzip.decompress(base64.b64decode(stored)))


@dataclass(frozen=True, slots=True)
class HealthSnapshot:
    """A stored payload and how old it is.

    Attributes:
        payload: The rendered response body.
        age_seconds: Seconds since it was composed.
        fresh: Whether it is inside :data:`FRESH_SECONDS`.
        servable: Whether it may be returned at all, fresh or stale.
    """

    payload: dict[str, Any]
    age_seconds: float

    @property
    def fresh(self) -> bool:
        return self.age_seconds <= FRESH_SECONDS

    @property
    def servable(self) -> bool:
        return self.age_seconds <= MAX_STALE_SECONDS


@dataclass(frozen=True, slots=True)
class SnapshotState:
    """One key's stored payload *and* whether a writer currently holds its lease.

    Both come from a single ``GetItem``, which is the point: a reader with no snapshot
    needs to know the difference between "somebody is composing this right now, so
    waiting will pay off" and "nobody is, so waiting is dead time". Two separate reads
    could disagree between them.

    Attributes:
        snapshot: The stored payload, or ``None`` when there is none.
        lease_held: Whether an unexpired refresh lease exists.
    """

    snapshot: HealthSnapshot | None
    lease_held: bool


class HealthSnapshotRepository:
    """DynamoDB access for composed payloads. No caching policy lives here.

    The policy — when to serve stale, who recomputes — is
    :class:`services.snapshot_cache.SnapshotCache`'s job. This class only reads, writes
    and leases, so it can be tested against a fake table without reasoning about time.

    Every method degrades rather than raises. A snapshot store that is unavailable must
    cost the page its speed, never its content: the caller falls back to composing
    live, which is exactly what it did before this existed.
    """

    def __init__(self, table_name: str | None = None, *, table: Any = None) -> None:
        self._table_name = table_name or os.environ.get("HEALTH_SNAPSHOT_TABLE", "")
        self._injected_table = table
        # Per-thread resources, matching ``DlqEventsRepository``: boto3 resource objects
        # are not documented thread-safe to construct, and this repository is reached
        # from the composer's worker lanes as well as the request thread.
        self._local = threading.local()

    @property
    def enabled(self) -> bool:
        """Whether a store is configured at all.

        Absent configuration is a supported state, not an error: the feature degrades
        to per-container caching, which is what shipped before.
        """
        return bool(self._injected_table is not None or self._table_name)

    @property
    def _table(self) -> Any:
        if self._injected_table is not None:
            return self._injected_table
        table = getattr(self._local, "table", None)
        if table is None:
            import boto3

            table = boto3.session.Session().resource("dynamodb").Table(self._table_name)
            self._local.table = table
        return table

    @staticmethod
    def _sort_key(kind: str, window: str) -> str:
        return f"{kind}#{window}"

    # -- reads ------------------------------------------------------------

    def get(self, kind: str, window: str) -> HealthSnapshot | None:
        """The stored payload for one key, or ``None`` if absent or unreadable."""
        return self.read(kind, window).snapshot

    def read(self, kind: str, window: str) -> SnapshotState:
        """The stored payload and the lease flag, from one ``GetItem``."""
        if not self.enabled:
            return SnapshotState(snapshot=None, lease_held=False)
        try:
            response = self._table.get_item(
                Key={"PK": SNAPSHOT_PARTITION, "SK": self._sort_key(kind, window)},
                # Eventually-consistent on purpose. A strongly-consistent read costs
                # double for a value whose whole point is that it is allowed to be up
                # to thirty seconds old.
                ConsistentRead=False,
            )
        except Exception as exc:  # noqa: BLE001 - degrade to a live compose
            logger.warning("Health snapshot read failed", extra={"kind": kind, "error": str(exc)})
            return SnapshotState(snapshot=None, lease_held=False)

        item = response.get("Item") or {}
        lease_held = float(item.get("lease_until", 0)) > time.time()

        if "payload" not in item:
            return SnapshotState(snapshot=None, lease_held=lease_held)
        try:
            payload = _decode(item["payload"])
        except Exception as exc:  # noqa: BLE001 - a corrupt entry must not be fatal
            logger.warning(
                "Health snapshot could not be decoded", extra={"kind": kind, "error": str(exc)}
            )
            return SnapshotState(snapshot=None, lease_held=lease_held)

        computed_at = float(item.get("computed_at", 0))
        return SnapshotState(
            snapshot=HealthSnapshot(
                payload=payload, age_seconds=max(0.0, time.time() - computed_at)
            ),
            lease_held=lease_held,
        )

    # -- writes -----------------------------------------------------------

    def acquire_lease(self, kind: str, window: str) -> bool:
        """Claim the right to recompute this key. ``True`` if this caller won it.

        The conditional update is what makes the refresh single-flight: several
        containers reading the same stale key will all try, one will succeed, and the
        rest serve the stale payload instead of duplicating a ~1,400-metric CloudWatch
        read. An expired lease is stealable, so a writer that died cannot wedge the key.
        """
        if not self.enabled:
            return False
        now = time.time()
        try:
            self._table.update_item(
                Key={"PK": SNAPSHOT_PARTITION, "SK": self._sort_key(kind, window)},
                UpdateExpression="SET lease_until = :deadline, #ttl = :ttl",
                ConditionExpression="attribute_not_exists(lease_until) OR lease_until < :now",
                ExpressionAttributeNames={"#ttl": "ttl"},
                ExpressionAttributeValues={
                    ":deadline": int(now + LEASE_SECONDS),
                    ":now": int(now),
                    ":ttl": int(now + RETENTION_SECONDS),
                },
            )
            return True
        except Exception as exc:  # noqa: BLE001 - includes the expected condition failure
            # Not logged at warning: losing the race is the normal, designed outcome
            # for every caller but one, and logging it would make a healthy page look
            # noisy.
            logger.debug(
                "Health snapshot lease not acquired", extra={"kind": kind, "reason": str(exc)}
            )
            return False

    def put(self, kind: str, window: str, payload: dict[str, Any]) -> None:
        """Store a freshly composed payload and release the lease."""
        if not self.enabled:
            return
        now = time.time()
        try:
            self._table.update_item(
                Key={"PK": SNAPSHOT_PARTITION, "SK": self._sort_key(kind, window)},
                UpdateExpression=(
                    "SET payload = :payload, computed_at = :now, #ttl = :ttl REMOVE lease_until"
                ),
                ExpressionAttributeNames={"#ttl": "ttl"},
                ExpressionAttributeValues={
                    ":payload": _encode(payload),
                    ":now": int(now),
                    ":ttl": int(now + RETENTION_SECONDS),
                },
            )
        except Exception as exc:  # noqa: BLE001 - the payload is already computed
            # The caller has a correct answer in hand and is about to return it; failing
            # to cache it costs the *next* reader speed, and nothing else.
            logger.warning("Health snapshot write failed", extra={"kind": kind, "error": str(exc)})

    def release_lease(self, kind: str, window: str) -> None:
        """Drop the lease without storing anything, after a failed recompute.

        Without this, a composition that raised would hold its lease for the full
        :data:`LEASE_SECONDS` and every reader behind it would serve stale data for
        45 seconds rather than retrying promptly.
        """
        if not self.enabled:
            return
        try:
            self._table.update_item(
                Key={"PK": SNAPSHOT_PARTITION, "SK": self._sort_key(kind, window)},
                UpdateExpression="REMOVE lease_until",
            )
        except Exception as exc:  # noqa: BLE001 - the lease expires on its own anyway
            logger.debug("Health snapshot lease release failed", extra={"error": str(exc)})

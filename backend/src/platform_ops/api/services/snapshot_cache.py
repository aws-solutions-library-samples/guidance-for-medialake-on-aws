"""Read-through, stale-while-revalidate policy over the health snapshot store.

Separated from :mod:`infra.health_snapshot_repository` so the decisions — when a stored
answer is good enough, who pays to refresh it, what happens when nobody has one yet —
are testable without DynamoDB, and so the repository stays a dumb accessor.

The policy, in the order it applies:

1. **Fresh snapshot** -> return it. One ``GetItem``, tens of milliseconds, no AWS
   fan-out at all. This is the case that makes a refresh press and a second panel free.
2. **Stale snapshot, refresh lease won** -> recompute, store, return the new payload.
   One request per key per staleness window pays the composition.
3. **Stale snapshot, lease lost** -> return the stale payload immediately. Somebody else
   is already refreshing; waiting for them would buy freshness the reader did not ask
   for at a cost they very much did not ask for.
4. **No snapshot, lease won** -> compose, store, return.
5. **No snapshot, lease lost** -> wait briefly for the winner's write, then fall back to
   composing anyway. This is the cold-start case, and the bounded wait is what stops
   the three heavyweight endpoints on one page load from each buying an identical
   ~1,400-metric CloudWatch read.

Every failure path degrades to composing live, which is precisely the behaviour that
shipped before this module existed. The store makes the page faster; it is never
allowed to make it wrong or unavailable.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger
from infra.health_snapshot_repository import HealthSnapshotRepository

logger = Logger(child=True)

__all__ = [
    "SNAPSHOT_KIND_HEALTH",
    "SNAPSHOT_KIND_ALARM_MARKERS",
    "SNAPSHOT_KIND_DEPLOY_MARKERS",
    "SNAPSHOT_KIND_MARKERS",
    "SNAPSHOT_KIND_TIMELINE",
    "SnapshotCache",
]

#: Snapshot kinds. One per rendered payload rather than one per composition, because the
#: payload is what is stored — see the repository's module docstring.
SNAPSHOT_KIND_TIMELINE = "TIMELINE"
SNAPSHOT_KIND_HEALTH = "HEALTH"
SNAPSHOT_KIND_MARKERS = "MARKERS"
SNAPSHOT_KIND_ALARM_MARKERS = "MARKERS_ALARM"
SNAPSHOT_KIND_DEPLOY_MARKERS = "MARKERS_DEPLOY"

#: Ceiling on how long a reader with *no* snapshot waits for another container's
#: in-flight composition before composing it itself.
#:
#: Sized above a composition, not below it, and the first attempt at four seconds was
#: measurably wrong. A full composition takes ~5s, so a four-second budget produced the
#: worst of both worlds: the waiter timed out just before the winner landed, then
#: composed anyway — 4s of dead time *plus* the 5s it was trying to avoid. Measured on
#: the deployed stack, that pushed a cold ``/health`` to 8.3s when composing immediately
#: would have taken ~5s, i.e. the wait made it slower than doing no waiting at all.
#:
#: Waiting is only safe at this length because it ends early: the loop below stops the
#: moment the lease is gone, which is the writer either publishing (the reader takes its
#: result) or failing (the reader composes without burning the rest of the budget). So
#: the budget bounds the pathological case rather than describing the normal one.
COLD_WAIT_SECONDS = 12.0

#: Gap between polls during that wait. Short enough to hand back control promptly when
#: the winner lands, long enough that the polling itself is not a meaningful read cost.
COLD_POLL_INTERVAL_SECONDS = 0.25


class SnapshotCache:
    """Serves rendered observability payloads through the cross-container store.

    Args:
        repository: Injectable snapshot store. When it is absent or unconfigured, every
            call composes live and this class is a transparent pass-through.
    """

    def __init__(self, repository: HealthSnapshotRepository | None = None) -> None:
        self._repository = repository

    @property
    def enabled(self) -> bool:
        return self._repository is not None and self._repository.enabled

    def get_or_compute(
        self,
        kind: str,
        window: str,
        compute: Callable[[], dict[str, Any]],
        *,
        fresh_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Return a payload for ``(kind, window)``, composing only when necessary.

        Args:
            kind: One of the ``SNAPSHOT_KIND_*`` values.
            window: The window label the payload covers.
            compute: Builds the payload live. Called at most once.
            fresh_seconds: Overrides how long a stored payload is served without
                revalidating, for payloads that change more slowly than health.

        Returns:
            The payload, from the store when it is good enough and from ``compute``
            otherwise.
        """
        if not self.enabled:
            return compute()

        repository = self._repository
        assert repository is not None  # narrowed by self.enabled

        snapshot = repository.get(kind, window)

        fresh = snapshot is not None and (
            snapshot.fresh if fresh_seconds is None else snapshot.age_seconds <= fresh_seconds
        )
        if snapshot is not None and fresh:
            return snapshot.payload

        won_lease = repository.acquire_lease(kind, window)

        if snapshot is not None and snapshot.servable and not won_lease:
            # Somebody else is refreshing. Hand back what we have rather than queueing
            # behind their composition.
            return snapshot.payload

        if snapshot is None and not won_lease:
            waited = self._await_another_writer(kind, window)
            if waited is not None:
                return waited

        try:
            payload = compute()
        except Exception:
            # Release rather than sit on the lease for its full duration: readers behind
            # this one should get to retry promptly instead of being told "stale" for
            # 45 seconds because of one failure.
            if won_lease:
                repository.release_lease(kind, window)
            raise

        if won_lease:
            repository.put(kind, window, payload)
        return payload

    def _await_another_writer(self, kind: str, window: str) -> dict[str, Any] | None:
        """Wait for the snapshot another container is composing right now.

        Returns its payload if it lands, or ``None`` so the caller composes it itself.
        Only reached on a genuinely cold key — the first page load after a deployment or
        an idle period — where three heavyweight endpoints ask for the same window at
        once and only one of them should pay for it.

        Ends on whichever comes first:

        * the snapshot appears — take it, having paid no CloudWatch cost at all;
        * the lease disappears without a snapshot — the writer failed, so stop waiting
          immediately and compose rather than sitting out the remaining budget;
        * :data:`COLD_WAIT_SECONDS` elapses — a writer that neither published nor
          released, e.g. a container killed mid-compose.

        The lease check is what makes a budget longer than a composition safe. Without
        it the choice was between a budget too short to be useful and one that turned a
        failed writer into a long stall.
        """
        repository = self._repository
        assert repository is not None

        deadline = time.monotonic() + COLD_WAIT_SECONDS
        while time.monotonic() < deadline:
            time.sleep(COLD_POLL_INTERVAL_SECONDS)
            state = repository.read(kind, window)
            if state.snapshot is not None and state.snapshot.servable:
                return state.snapshot.payload
            if not state.lease_held:
                logger.debug(
                    "Lease holder finished without publishing; composing locally",
                    extra={"kind": kind, "window": window},
                )
                return None

        logger.warning(
            "Timed out waiting for another container's composition; composing locally",
            extra={"kind": kind, "window": window},
        )
        return None

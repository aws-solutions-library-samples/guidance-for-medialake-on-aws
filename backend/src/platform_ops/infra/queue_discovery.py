"""Find every managed queue in the account by tag.

The observability read path needs the full queue inventory: which queues exist,
which domain owns each, and which dead-letter queue pairs with which main queue.

**Why tags and not a registry.** A registry — an SSM parameter, a DynamoDB
table, a list in ``constants.py`` — is a second source of truth that has to be
updated by whoever adds a queue, and a queue missing from it is invisible to
exactly the tooling meant to catch problems. The tag is applied by the
``ManagedQueue`` construct that creates the queue, so a queue cannot exist without
being discoverable: there is no ordering in which the tag is forgotten but the
queue is created. One ``GetResources`` call returns the whole account, and a queue
deployed tomorrow appears with no change here.

The trade is a coarser filter — this returns queues from the account, so a shared
account running two deployments sees both. Callers filter by the
``{prefix}-{env}-`` name prefix for that reason.

Cached for five minutes rather than the 30 seconds the metric cache uses. The
inventory changes only on deploy, while depths change continuously, so pinning
them to the same TTL would mean re-listing the account on every refresh press for
data that is near-static.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, ClassVar

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = [
    "DISCOVERY_CACHE_TTL_SECONDS",
    "TAG_DLQ_KIND",
    "TAG_DOMAIN",
    "TAG_MANAGED",
    "TAG_REPLAY_TARGET",
    "TAG_ROLE",
    "TAG_ROLE_DLQ",
    "TAG_ROLE_MAIN",
    "UNKNOWN_DOMAIN",
    "ManagedQueue",
    "QueueInventory",
    "QueueDiscovery",
]

TAG_MANAGED = "medialake:managed-queue"
TAG_ROLE = "medialake:queue-role"
TAG_ROLE_MAIN = "main"
TAG_ROLE_DLQ = "dlq"
TAG_DOMAIN = "medialake:domain"
TAG_REPLAY_TARGET = "medialake:replay-target"
TAG_DLQ_KIND = "medialake:dlq-kind"

UNKNOWN_DOMAIN = "unknown"

#: The inventory only changes on deploy, so a longer TTL than the metric cache.
DISCOVERY_CACHE_TTL_SECONDS = 300


@dataclass(frozen=True, slots=True)
class ManagedQueue:
    """One discovered queue.

    Attributes:
        name: Queue name, from the last ARN segment.
        arn: Full queue ARN.
        domain: Owning domain, or :data:`UNKNOWN_DOMAIN`.
        role: ``main`` or ``dlq``.
        dlq_kind: ``redrive`` or ``lambda-failure``; empty for a main queue.
        replay_target: On a dead-letter queue, the name of the queue a replayed
            message returns to. Empty for a main queue or a Lambda failure
            destination, which has no partner.
    """

    name: str
    arn: str
    domain: str
    role: str
    dlq_kind: str = ""
    replay_target: str = ""

    @property
    def is_dlq(self) -> bool:
        return self.role == TAG_ROLE_DLQ

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "arn": self.arn,
            "domain": self.domain,
            "role": self.role,
            "dlqKind": self.dlq_kind,
            "replayTarget": self.replay_target,
        }


@dataclass(frozen=True, slots=True)
class QueueInventory:
    """Every managed queue, pre-split by role and indexed by domain.

    The splits are computed once here rather than by each caller: the health
    composer needs per-domain main queues and dead-letter queues separately, the
    queue table needs the flat list, and re-deriving the grouping at three call
    sites is how two of them end up disagreeing about what counts as a DLQ.
    """

    queues: tuple[ManagedQueue, ...] = ()

    @property
    def main_queues(self) -> tuple[ManagedQueue, ...]:
        return tuple(queue for queue in self.queues if not queue.is_dlq)

    @property
    def dead_letter_queues(self) -> tuple[ManagedQueue, ...]:
        return tuple(queue for queue in self.queues if queue.is_dlq)

    @property
    def domains(self) -> tuple[str, ...]:
        """Distinct owning domains, sorted for a stable row order in the timeline."""
        return tuple(sorted({queue.domain for queue in self.queues}))

    def for_domain(self, domain: str) -> tuple[ManagedQueue, ...]:
        return tuple(queue for queue in self.queues if queue.domain == domain)


class QueueDiscovery:
    """Tag-based managed-queue discovery with a bounded cache.

    Args:
        tagging_client: Injectable ``resourcegroupstaggingapi`` client for tests.
        region: Overrides the client region.
    """

    #: Class-level so the cache survives warm invocations of the same container,
    #: which is what collapses several panels on one page render into one call.
    _cache: ClassVar[dict[tuple, tuple[float, QueueInventory]]] = {}

    def __init__(self, tagging_client: Any = None, region: str | None = None) -> None:
        self._region = region
        self._client = tagging_client

    @property
    def tagging(self) -> Any:
        """Lazily constructed client, so importing this module costs nothing."""
        if self._client is None:
            self._client = boto3.client("resourcegroupstaggingapi", region_name=self._region)
        return self._client

    @classmethod
    def clear_cache(cls) -> None:
        """Drop cached inventories (test hook / manual invalidation)."""
        cls._cache.clear()

    def inventory(self, *, name_prefix: str = "") -> QueueInventory:
        """Every managed queue, optionally restricted to a name prefix.

        ``name_prefix`` is how a deployment ignores queues belonging to another
        deployment in the same account. Filtering happens after the API call
        because ``GetResources`` filters by tag, not by name.

        Never raises: a tagging-API failure yields an empty inventory so the page
        renders "unknown" for queue-derived signals rather than returning a 500.
        Losing queue depth should not take down the view that also shows Lambda
        errors.
        """
        cache_key = (self._region or "", name_prefix)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        try:
            discovered = self._fetch()
        except Exception as exc:  # noqa: BLE001 - degrade, never fail the read path
            logger.warning(
                "Managed-queue discovery failed; queue signals will read as unknown",
                extra={"error": str(exc)},
            )
            return QueueInventory()

        if name_prefix:
            discovered = [queue for queue in discovered if queue.name.startswith(name_prefix)]

        inventory = QueueInventory(queues=tuple(sorted(discovered, key=lambda q: q.name)))
        self._cache_put(cache_key, inventory)
        return inventory

    # -- internals --------------------------------------------------------

    def _cache_get(self, key: tuple) -> QueueInventory | None:
        entry = type(self)._cache.get(key)
        if entry is None:
            return None
        cached_at, value = entry
        if (time.monotonic() - cached_at) > DISCOVERY_CACHE_TTL_SECONDS:
            type(self)._cache.pop(key, None)
            return None
        return value

    def _cache_put(self, key: tuple, value: QueueInventory) -> None:
        type(self)._cache[key] = (time.monotonic(), value)

    def _fetch(self) -> list[ManagedQueue]:
        """Page through ``GetResources`` filtered to tagged SQS queues."""
        queues: list[ManagedQueue] = []
        pagination_token = ""

        while True:
            response = self.tagging.get_resources(
                # Filtering on key presence with no Values matches any value, which
                # is what "is this queue managed at all" means.
                TagFilters=[{"Key": TAG_MANAGED}],
                ResourceTypeFilters=["sqs"],
                PaginationToken=pagination_token,
            )
            for mapping in response.get("ResourceTagMappingList", []):
                parsed = _parse(mapping)
                if parsed is not None:
                    queues.append(parsed)

            pagination_token = response.get("PaginationToken") or ""
            if not pagination_token:
                break

        return queues


def _parse(mapping: dict[str, Any]) -> ManagedQueue | None:
    """Turn one ``ResourceTagMappingList`` entry into a :class:`ManagedQueue`.

    An untagged role defaults to ``main``. That is the safer default of the two: a
    main queue misread as a dead-letter queue would be offered as a replay source
    and could re-inject live traffic, whereas a dead-letter queue misread as main
    only under-reports.
    """
    arn = mapping.get("ResourceARN") or ""
    if not arn:
        return None

    tags = {tag.get("Key"): tag.get("Value", "") for tag in mapping.get("Tags", [])}
    role = (tags.get(TAG_ROLE) or "").strip() or TAG_ROLE_MAIN

    return ManagedQueue(
        name=arn.rsplit(":", 1)[-1],
        arn=arn,
        domain=(tags.get(TAG_DOMAIN) or "").strip() or UNKNOWN_DOMAIN,
        role=role,
        dlq_kind=(tags.get(TAG_DLQ_KIND) or "").strip(),
        replay_target=(tags.get(TAG_REPLAY_TARGET) or "").strip(),
    )

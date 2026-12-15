"""A watch on collections that grow past a size nobody planned for.

No cap is set on the items in a collection (decided: none), so the only protection is
being told. After items are added, :meth:`LargeCollectionWatch.observe` reads the
collection's item count (an index aggregate) at most once per collection per
:data:`RECHECK_SECONDS` and, when it is above :data:`THRESHOLD`, records the metric
:data:`LARGE_COLLECTION_METRIC` and logs a warning. An alarm on that metric (see the
Collections stack) notifies the platform topic.

Best effort by design: a count that cannot be read, or a metric that cannot be written, never
fails the write that triggered the check.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: Items above which a collection is reported.
THRESHOLD = 100_000
#: A collection is counted at most this often (per process).
RECHECK_SECONDS = 600.0
#: Metric recorded when a collection is over the threshold (``infra`` alarms on it).
LARGE_COLLECTION_METRIC = "CollectionItemsOverThreshold"

_MAX_REMEMBERED = 4096


class ItemCounter(Protocol):
    def item_count(self, tenant_id: str, collection_id: str) -> int:
        """Items in the collection that are not excluded."""
        ...


class LargeCollectionWatch:
    def __init__(
        self,
        counter: ItemCounter,
        record: Callable[[str], None],
        *,
        threshold: int = THRESHOLD,
        recheck_seconds: float = RECHECK_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._counter = counter
        self._record = record
        self._threshold = threshold
        self._recheck = recheck_seconds
        self._clock = clock
        self._checked: dict[tuple[str, str], float] = {}

    def observe(self, tenant_id: str, collection_id: str) -> None:
        """Report the collection when it is over the threshold. Never raises."""
        now = self._clock()
        key = (tenant_id, collection_id)
        last = self._checked.get(key)
        if last is not None and now - last < self._recheck:
            return
        if len(self._checked) >= _MAX_REMEMBERED:
            self._checked.clear()
        self._checked[key] = now
        try:
            count = self._counter.item_count(tenant_id, collection_id)
            if count > self._threshold:
                self._record(LARGE_COLLECTION_METRIC)
                logger.warning(
                    "Collection is over the item threshold",
                    extra={
                        "tenant_id": tenant_id,
                        "collection_id": collection_id,
                        "item_count": count,
                        "threshold": self._threshold,
                    },
                )
        except Exception:  # noqa: BLE001 - a watch never fails the write
            logger.warning("Could not check the collection's size", exc_info=True)

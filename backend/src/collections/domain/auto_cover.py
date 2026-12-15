"""The automatic cover — pure Python, no AWS imports.

``auto_cover`` on the core row holds the ref keys of the first :data:`HEAD` present items by
order key. The items service calls :meth:`AutoCoverRefresher.refresh` after a write; the
refresher recomputes only when the write can touch the first four positions (an add or move behind
the fourth never writes), and writes only when the result differs from the stored one.

The items index lags the table by about a second, so the head read from it is merged with what
the write itself did: a removed ref is dropped and a written ref is placed by its order key.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from domain.ports import AutoCoverSource, AutoCoverStore

logger = logging.getLogger(__name__)

HEAD = 4


def merge_head(
    indexed: Sequence[tuple[str, str]],
    upserted: Sequence[tuple[str, str]],
    removed: Sequence[str],
) -> list[tuple[str, str]]:
    """The first :data:`HEAD` ``(order_key, ref_key)`` after applying a write to the indexed head."""
    touched = {ref for _, ref in upserted} | set(removed)
    kept = [pair for pair in indexed if pair[1] not in touched]
    placed = {ref: key for key, ref in upserted if ref not in set(removed)}
    merged = [*kept, *((key, ref) for ref, key in placed.items())]
    return sorted(merged)[:HEAD]


def touches_head(
    indexed: Sequence[tuple[str, str]],
    upserted: Sequence[tuple[str, str]],
    removed: Sequence[str],
) -> bool:
    """Whether a write can change the first four. ``indexed`` is the head as read (up to four)."""
    if not upserted and not removed:
        return False
    if removed:
        # The index may already reflect the removal, so the head read cannot show where the
        # item stood. Recompute; an unchanged result is not written.
        return True
    if len(indexed) < HEAD:
        return True  # fewer than four items: every position is in the head
    in_head = {ref for _, ref in indexed}
    last = indexed[HEAD - 1]
    return any(ref in in_head or (key, ref) <= last for key, ref in upserted)


class AutoCoverRecomputer:
    """Recomputes ``auto_cover`` from the items index and the write that just happened."""

    def __init__(self, source: AutoCoverSource, store: AutoCoverStore) -> None:
        self._source = source
        self._store = store

    def refresh(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        upserted: Sequence[tuple[str, str]] = (),
        removed: Sequence[str] = (),
    ) -> None:
        """Best effort: a failure is logged and the next write to the head tries again."""
        if not upserted and not removed:
            return
        try:
            # One extra row so a removal inside the head can be filled from behind it.
            indexed = self._source.head(tenant_id, collection_id, HEAD + 1)
            if not touches_head(indexed[:HEAD], upserted, removed):
                return
            refs = [ref for _, ref in merge_head(indexed, upserted, removed)]
            if self._store.get_auto_cover(collection_id) != refs:
                self._store.set_auto_cover(collection_id, refs)
        except Exception:  # noqa: BLE001 - a cover must never fail the item write
            logger.exception(
                "Automatic cover refresh failed", extra={"collection_id": collection_id}
            )


class SearcherHead:
    """Reads the head from the items index (``ItemSearcher.page``, present items by order key)."""

    def __init__(self, searcher: Any) -> None:
        self._searcher = searcher

    def head(self, tenant_id: str, collection_id: str, limit: int) -> list[tuple[str, str]]:
        page = self._searcher.page(
            tenant_id, collection_id, excluded=False, limit=limit, search_after=None
        )
        return [
            (str(doc["orderKey"]), str(doc["refKey"]))
            for doc in page.documents
            if doc.get("orderKey") and doc.get("refKey")
        ]

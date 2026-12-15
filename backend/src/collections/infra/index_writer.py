"""OpenSearch writes of the Collections indexer and reindex tool.

One bulk request carries every operation of a batch. The response is read per item, so a
failure names the operation that failed and the caller can report only that record:

* an index write refused with 409 lost to a newer external version: the stale write did
  its job and is a success;
* a delete answered 404 (never indexed) or 409 (a newer version exists) is a success;
* any other status, or a bulk request that raises, is a failure.

Every write carries ``routing = tenantId``, and every query is bounded by ``tenantId``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from domain.index_documents import Operation, collection_doc_id

logger = Logger(child=True)

_STALE = 409
_NOT_FOUND = 404

#: Painless: set the collection's new path on an item document.
_PATH_SCRIPT = "ctx._source.path = params.path"


@dataclass
class BulkResult:
    """Outcome of a bulk: which operations (by position) failed, and the tallies."""

    failed: set[int]
    indexed: int = 0
    deindexed: int = 0
    stale: int = 0
    #: Positions whose index write lost to a newer version.
    stale_positions: frozenset[int] = frozenset()


class IndexWriter:
    """Bulk and fan-out writes against the two Collections indexes."""

    def __init__(self, client: Any, collections_index: str, items_index: str) -> None:
        self._client = client
        self._indexes = {"collections": collections_index, "items": items_index}

    @property
    def collections_index(self) -> str:
        return self._indexes["collections"]

    def bulk(self, operations: Sequence[Operation]) -> BulkResult:
        """Write ``operations`` in order. Never raises on a per-item failure."""
        if not operations:
            return BulkResult(set())
        body: list[dict[str, Any]] = []
        for op in operations:
            meta = {
                "_index": self._indexes[op.index_kind],
                "_id": op.doc_id,
                "routing": op.routing,
                "version": op.version,
                "version_type": "external",
            }
            if op.is_delete:
                body.append({"delete": meta})
            else:
                body.append({"index": meta})
                body.append(op.body or {})
        try:
            response = self._client.bulk(body=body, refresh=False)
        except Exception:  # noqa: BLE001 - the request failed as a whole: every op retries
            logger.exception("Bulk request failed", extra={"operations": len(operations)})
            return BulkResult(set(range(len(operations))))

        items = response.get("items") or []
        if len(items) != len(operations):
            logger.error(
                "Bulk response does not match the request",
                extra={"sent": len(operations), "received": len(items)},
            )
            return BulkResult(set(range(len(operations))))

        result = BulkResult(set())
        stale: set[int] = set()
        for position, (op, item) in enumerate(zip(operations, items, strict=True)):
            ((_, outcome),) = item.items()
            status = int(outcome.get("status", 500))
            if status < 300:
                if op.is_delete:
                    result.deindexed += 1
                else:
                    result.indexed += 1
            elif status == _STALE:
                result.stale += 1
                if not op.is_delete:
                    stale.add(position)
            elif status == _NOT_FOUND and op.is_delete:
                continue
            else:
                result.failed.add(position)
                logger.warning(
                    "Bulk item failed",
                    extra={"doc_id": op.doc_id, "status": status, "error": outcome.get("error")},
                )
        result.stale_positions = frozenset(stale)
        return result

    def collection_path(self, tenant_id: str, collection_id: str) -> list[str] | None:
        """The path on a collection's indexed document, or ``None`` when it is absent."""
        try:
            response = self._client.get(
                index=self._indexes["collections"],
                id=collection_doc_id(tenant_id, collection_id),
                routing=tenant_id,
                _source_includes=["path", "tenantId"],
            )
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "status_code", None) == _NOT_FOUND:
                return None
            raise
        source = response.get("_source") or {}
        if source.get("tenantId") != tenant_id:
            return None
        return list(source.get("path") or [])

    def rewrite_item_paths(self, tenant_id: str, collection_id: str, path: list[str]) -> bool:
        """Set ``path`` on every item document of one collection.

        Bounded by tenant and collection id, routed to the tenant's shard. Version
        conflicts proceed: a concurrently written item took the collection's current
        path from the collection document. Returns ``False`` when any document failed.
        """
        response = self._client.update_by_query(
            index=self._indexes["items"],
            routing=tenant_id,
            body={
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"tenantId": tenant_id}},
                            {"term": {"collectionId": collection_id}},
                        ]
                    }
                },
                "script": {"lang": "painless", "source": _PATH_SCRIPT, "params": {"path": path}},
            },
            conflicts="proceed",
            # No `slices`: routing already pins one shard, and `slices="auto"` needs
            # indices:admin/shards/search_shards, which the writer role does not hold.
            refresh=False,
            wait_for_completion=True,
        )
        failures = response.get("failures") or []
        if failures or response.get("timed_out"):
            logger.warning(
                "Item path rewrite incomplete",
                extra={"collection_id": collection_id, "failures": len(failures)},
            )
            return False
        return True

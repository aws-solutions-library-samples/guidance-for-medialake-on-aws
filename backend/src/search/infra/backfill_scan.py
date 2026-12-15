"""The backfill's read of the tenant's content index.

A saved match's compiled rule runs as an ordinary query against the read alias of its target
kind (assets or entities), through ``shared_utilities.content_indexes`` so the tenant and
document-kind clauses and the lifecycle exclusions are applied as for every other read.

**Pagination.** Pages are read with ``search_after`` on ``doc_id`` alone. ``doc_id`` is the
document's own id and unique in an index (``asset_id`` is not: an asset and its segments share
it), so the sort is total and the cursor is one string, which is what the job row stores.
Pages read under a point-in-time view, so documents written while the job runs do not shift
the pages; the view is kept alive only for a few minutes per page. A resumed job tries the view
in its row and, when OpenSearch no longer holds it (expired, or a node restarted), opens a new
one and continues after the same ``doc_id``. That is safe because the cursor is a value of the
sort field and not a position. A document written during the job is covered by the match worker
(``DocumentIndexed``), not by this scan.

The view is closed when the scan finishes. A view left behind by a killed worker expires on its
own.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.saved_match_backfill import BackfillPage
from infra.content_kinds import document_id_of, kind_of

from shared_utilities import content_indexes

logger = Logger(child=True)

#: How long a view stays open between two pages. Pages are read in a tight loop, but a resumed
#: job may wait a queue round trip, so this is generous without holding segments for long.
PIT_KEEP_ALIVE = "5m"

_SOURCE_FIELDS = ["doc_id", "doc_seq"]


def _client() -> Any:
    from opensearch_client import get_client

    return get_client()


def _is_missing_context(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    return status == 404 or "search_context_missing" in text or "no search context" in text


class OpenSearchContentScan:
    """:class:`domain.saved_match_backfill.ContentScan` over OpenSearch."""

    def __init__(self, client: Any | None = None) -> None:
        self._explicit = client

    @property
    def _os(self) -> Any:
        return self._explicit if self._explicit is not None else _client()

    def _open(self, family, kind, tenant_id: str) -> str:
        response = content_indexes.open_pit(
            self._os, family, kind, tenant=tenant_id, keep_alive=PIT_KEEP_ALIVE
        )
        return str(response["pit_id"])

    def page(
        self,
        tenant_id: str,
        target: str,
        query: dict[str, Any],
        *,
        after: str | None,
        pit_id: str | None,
        size: int,
    ) -> BackfillPage:
        family, kind = kind_of(target)
        body: dict[str, Any] = {
            "query": query,
            "size": size,
            "sort": [{"doc_id": "asc"}],
            "_source": _SOURCE_FIELDS,
            "track_total_hits": False,
        }
        if after is not None:
            body["search_after"] = [after]
        if pit_id is None:
            pit_id = self._open(family, kind, tenant_id)
        try:
            response = content_indexes.search_with_pit(
                self._os,
                family,
                kind,
                tenant=tenant_id,
                pit_id=pit_id,
                keep_alive=PIT_KEEP_ALIVE,
                body=body,
                lifecycle=True,
            )
        except Exception as exc:
            if not _is_missing_context(exc):
                raise
            logger.info("Backfill view expired; opening a new one", extra={"tenant_id": tenant_id})
            pit_id = self._open(family, kind, tenant_id)
            response = content_indexes.search_with_pit(
                self._os,
                family,
                kind,
                tenant=tenant_id,
                pit_id=pit_id,
                keep_alive=PIT_KEEP_ALIVE,
                body=body,
                lifecycle=True,
            )
        hits = (response.get("hits") or {}).get("hits") or []
        documents: list[tuple[str, int]] = []
        last_doc_id: str | None = None
        for hit in hits:
            source = hit.get("_source") or {}
            last_doc_id = str(source.get("doc_id") or hit.get("_id"))
            # The cursor is the index ``doc_id`` (``{tenant}:{id}``); the hit names the asset
            # or entity by its own id, as the match worker's ``DocumentIndexed`` hits do.
            documents.append(
                (document_id_of(tenant_id, last_doc_id), int(source.get("doc_seq") or 0))
            )
        return BackfillPage(
            documents=documents,
            after=last_doc_id if last_doc_id is not None else after,
            # The response names the view to use next; it can differ from the one sent.
            pit_id=str(response.get("pit_id") or pit_id),
            last=len(hits) < size,
        )

    def close(self, pit_id: str | None) -> None:
        if not pit_id:
            return
        try:
            self._os.delete_pit(body={"pit_id": [pit_id]})
        except Exception:
            # The view expires by itself; closing is a courtesy, never a reason to fail a job.
            logger.warning("Could not close the backfill view", exc_info=True)

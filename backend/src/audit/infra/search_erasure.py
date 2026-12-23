"""Erase a tenant's documents from the OpenSearch activity-events index.

Audit writes ``activity-events-*`` (``activity-audit`` FGAC role, which
holds the ``write`` action group and so ``indices:data/write/delete/byquery``). A document
there carries the event's names, emails and user ids — including the emit-time
actor/resource labels — so a tenant wipe removes it:

* every document of the tenant except the three erasure events goes, through a bounded
  ``_delete_by_query`` on the ``tenant_id`` term;
* a kept erasure event is rewritten with its personal fields scrubbed, because the event
  that requested the wipe was indexed before the wipe started and may name the requester.

Any failure raises, so the worker does not ack a wipe that left documents behind.

shortcut: an index the lifecycle policy moved to read-only refuses deletes. The wipe then
fails (loudly, to the DLQ) instead of reporting success; upgrade by lifting the write
block through the platform role when a tenant must be erased from aged indexes.
"""

from __future__ import annotations

import logging
import random
import time
from typing import Any

from domain.erasure_records import KEPT_DETAIL_TYPES, scrub_detail
from domain.exceptions import FgacDenialError, OpenSearchError
from opensearchpy.exceptions import AuthorizationException, OpenSearchException

logger = logging.getLogger(__name__)

#: Every generation of the stream (the write alias only points at the newest).
#: The legacy pre-rebuild families stay listed: on a deployment upgraded in
#: place their indexes still hold tenant PII until their lifecycle deletes
#: them, and a wildcard that matches no index is a no-op (allow_no_indices).
INDEX_PATTERNS: tuple[str, ...] = ("activity-events-*", "audit-logs-*", "activity-logs-*")
#: Documents one ``_delete_by_query`` call may remove.
BATCH_DOCS = 5000
#: Calls per index pattern; 100,000 documents of one tenant. Over this the wipe fails and retries.
MAX_PASSES = 20
#: Seconds one request may take.
REQUEST_TIMEOUT = 120
#: Leftover-count tries and the pause between them (55 s in all). New documents become
#: searchable at the next index refresh, which these indexes run every 30 s; the role may not
#: request one, so each non-zero count is followed by a delete round after the pause.
COUNT_TRIES = 12  # 55 s of waits outlasts the audit indexes' 30 s refresh; the worker has 5 min
COUNT_PAUSE = 5.0
#: Documents one scroll batch of ``_delete_by_query`` reads. Each running request holds one
#: scroll context per shard it covers, and the node refuses past 500 of them (HTTP 429), so
#: erasures running side by side must not each hold a reader for long. A smaller batch than
#: the default 1000 shortens each context's life.
SCROLL_SIZE = 500
#: How long a batch's scroll context may idle before the node frees it. A request that dies
#: leaves its contexts until this passes, so a short value gives 429 pressure back sooner.
SCROLL_KEEPALIVE = "1m"
#: Tries per ``_delete_by_query`` call when the node answers 429, and the backoff between
#: them: ``min(CAP, BASE * 2**n)`` seconds, with full jitter so erasures started together
#: do not retry together. About two minutes in all, inside the worker's 5 minutes.
RETRY_429_TRIES = 6
RETRY_429_BASE = 2.0
RETRY_429_CAP = 30.0
#: Erasure events a tenant has (a handful per domain).
_KEPT_LIMIT = 1000

_KEPT_TYPES = {"terms": {"detail_type": list(KEPT_DETAIL_TYPES)}}


def _tenant_query(tenant_id: str, *, kept: bool) -> dict[str, Any]:
    """The tenant's documents: the kept erasure events, or everything else."""
    tenant = {"term": {"tenant_id": tenant_id}}
    if kept:
        return {"query": {"bool": {"filter": [tenant, _KEPT_TYPES]}}}
    return {"query": {"bool": {"filter": [tenant], "must_not": [_KEPT_TYPES]}}}


def _failures(response: dict[str, Any]) -> list[Any]:
    return list(response.get("failures") or [])


def _too_many_requests(exc: Exception) -> bool:
    """Whether OpenSearch refused the request for load (429), not for its content."""
    return getattr(exc, "status_code", None) == 429


def _delete_by_query(client: Any, pattern: str, query: dict[str, Any]) -> dict[str, Any]:
    """One ``_delete_by_query``, retried on 429 with bounded, jittered backoff.

    A 429 here is the scroll-context limit (other erasures are mid-request) and clears by
    itself, so each retry logs WARNING and only the last failure is an error: it is
    raised, and the caller's failure path logs it once.
    """
    for attempt in range(RETRY_429_TRIES):
        try:
            # No `slices`: `slices="auto"` needs indices:admin/shards/search_shards, which
            # the activity-audit role does not hold.
            return client.delete_by_query(
                index=pattern,
                body=query,
                conflicts="proceed",
                max_docs=BATCH_DOCS,
                scroll_size=SCROLL_SIZE,
                scroll=SCROLL_KEEPALIVE,
                wait_for_completion=True,
                request_timeout=REQUEST_TIMEOUT,
            )
        except OpenSearchException as exc:
            if not _too_many_requests(exc):
                raise
            if attempt == RETRY_429_TRIES - 1:
                logger.error(
                    "OpenSearch kept refusing the delete at its scroll-context limit",
                    extra={"pattern": pattern, "tries": RETRY_429_TRIES},
                )
                raise
            pause = random.uniform(0, min(RETRY_429_CAP, RETRY_429_BASE * 2**attempt))  # noqa: S311
            logger.warning(
                "OpenSearch is at its scroll-context limit; retrying the delete",
                extra={
                    "pattern": pattern,
                    "attempt": attempt + 1,
                    "pause_seconds": round(pause, 1),
                },
            )
            time.sleep(pause)
    raise AssertionError("unreachable")  # pragma: no cover


def _delete_passes(client: Any, pattern: str, query: dict[str, Any]) -> int:
    """Run ``_delete_by_query`` until a pass removes nothing; the documents deleted."""
    deleted = 0
    for _ in range(MAX_PASSES):
        response = _delete_by_query(client, pattern, query)
        failures = _failures(response)
        if failures or response.get("timed_out"):
            raise OpenSearchError(
                f"delete-by-query on {pattern} incomplete: {len(failures)} failures, "
                f"timed_out={response.get('timed_out')}: {failures[:3]}"
            )
        deleted += int(response.get("deleted", 0))
        # Conflicts are skipped by `proceed`; another pass takes them.
        if int(response.get("deleted", 0)) == 0 and int(response.get("version_conflicts", 0)) == 0:
            break
    return deleted


def _delete_pattern(client: Any, pattern: str, tenant_id: str) -> int:
    """Delete the tenant's non-kept documents from one index pattern; the count deleted.

    ``_delete_by_query`` only sees documents a refresh has made searchable, and the role may
    not request a refresh. A document indexed in the last refresh interval (30 s) is missed
    by the delete and shows in the count a moment later; waiting does not remove it. So each
    leftover count that is not zero is followed by another delete round.
    """
    query = _tenant_query(tenant_id, kept=False)
    deleted = _delete_passes(client, pattern, query)
    remaining = 0
    for attempt in range(COUNT_TRIES):
        remaining = int(client.count(index=pattern, body=query).get("count", 0))
        if not remaining:
            return deleted
        if attempt < COUNT_TRIES - 1:
            # Not an error yet: only the last attempt's failure raises.
            logger.info(
                "Documents became searchable after the delete; deleting again",
                extra={"pattern": pattern, "remaining": remaining, "attempt": attempt + 1},
            )
            time.sleep(COUNT_PAUSE)
            deleted += _delete_passes(client, pattern, query)
    raise OpenSearchError(f"{remaining} documents of the tenant remain in {pattern}")


def _scrub_document(source: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    """A kept document with its personal fields removed (activity-events shape)."""
    doc = dict(source)
    if "detail" in doc:
        doc["detail"] = scrub_detail(doc["detail"])
    # The actor id stays: a kept row is the record of who deleted or erased the tenant,
    # and the id (``user:<sub>``, ``service:<name>``) is pseudonymous. The names go.
    # Emit-time labels are personal data (names, emails).
    for field in ("actor_label", "resource_label"):
        if field in doc:
            doc[field] = ""
    if "summary" in doc:
        doc["summary"] = str(doc.get("detail_type", ""))
    if "resource_id" in doc:
        doc["resource_id"] = tenant_id
    return doc


def _rewrite_kept(client: Any, pattern: str, tenant_id: str) -> int:
    """Replace the tenant's kept erasure events in one pattern with their scrubbed form."""
    hits = (
        client.search(
            index=pattern,
            body={**_tenant_query(tenant_id, kept=True), "size": _KEPT_LIMIT},
            request_timeout=REQUEST_TIMEOUT,
        )
        .get("hits", {})
        .get("hits", [])
    )
    if not hits:
        return 0
    actions: list[dict[str, Any]] = []
    for hit in hits:
        actions.append({"index": {"_index": hit["_index"], "_id": hit["_id"]}})
        actions.append(_scrub_document(hit.get("_source", {}), tenant_id))
    response = client.bulk(body=actions, request_timeout=REQUEST_TIMEOUT)
    if response.get("errors"):
        bad = [i for i in response.get("items", []) if next(iter(i.values())).get("error")]
        raise OpenSearchError(f"rewriting kept events in {pattern} failed: {bad[:3]}")
    return len(hits)


def erase_tenant_search_documents(client: Any, tenant_id: str) -> int:
    """Erase the tenant from the audit and activity indexes; the documents deleted.

    Raises ``OpenSearchError`` (or ``FgacDenialError`` on a 403) on any failure.
    """
    if not tenant_id or tenant_id == "default":
        raise ValueError("refusing to erase search documents without a concrete tenant id")
    deleted = 0
    try:
        for pattern in INDEX_PATTERNS:
            deleted += _delete_pattern(client, pattern, tenant_id)
            _rewrite_kept(client, pattern, tenant_id)
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e
    logger.info(
        "Erased tenant search documents", extra={"tenant_id": tenant_id, "deleted": deleted}
    )
    return deleted

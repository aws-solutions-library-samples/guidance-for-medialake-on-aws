"""Per-path readiness of one namespace in the caller's content index.

``GET /indexes/content-indexes/{family}/paths?namespace=`` answers, from the reconciler's own
``CONTENTINDEX`` row, whether each path a block namespace put in the index mapping has been
applied. The row's ``paths`` map is the reconciler's record: a path is ``pending`` when the
mapping could not take it, ``backfilling`` once it is mapped and the documents written before
the mapping are being re-indexed, and ``ready`` when that backfill finished. The row's
``error`` carries the reason a namespace was refused, so a refused path reads as ``failed``
with that reason and not as ``pending`` for ever.

The read touches this service's own table only. It never calls the search cluster.

A path the row does not list is either not reconciled yet or was already in the mapping, which
the row cannot tell apart. ``revision`` (the ledger revision the last run read for the
namespace) lets the reader decide: a block whose ``publish_seq`` is above it has not been
reconciled, one at or below it has.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from shared_utilities.content_index_store import DynamoContentIndexStore
from shared_utilities.content_indexes import is_tenant_id
from shared_utilities.content_mapping import METADATA, Family
from shared_utilities.tenant_index import ContentIndexRow, PathState

__all__ = ["MAX_REASON_LENGTH", "PATH_STATES", "path_readiness"]

#: The states a path answers with.
PATH_STATES = ("applied", "pending", "failed")

#: A refusal reason is the engine's error text; the page shows the start of it.
MAX_REASON_LENGTH = 300

StoreFactory = Callable[[Family], DynamoContentIndexStore]


def _refusal(row: ContentIndexRow, namespace: str) -> str | None:
    """The reason the last run refused ``namespace`` (or the whole index), if it did.

    ``error`` is ``"{namespace}: {reason}"`` per refused namespace, joined with ``"; "``, or
    ``"capacity: ..."`` when the index itself was refused. ``schemas: ...`` (the catalog could
    not be read) is a retry in progress, not a refusal of any path.
    """
    if not row.error:
        return None
    prefix = f"{namespace}: "
    for part in row.error.split("; "):
        if part.startswith(prefix):
            return part[len(prefix) :][:MAX_REASON_LENGTH]
    if row.error.startswith("capacity:"):
        return row.error[:MAX_REASON_LENGTH]
    return None


def path_readiness(
    table_name: str,
    tenant: str,
    family: Family,
    namespace: str,
    *,
    stores: StoreFactory | None = None,
) -> dict[str, Any] | None:
    """The readiness of ``namespace``'s paths in the caller's ``family`` index.

    Returns ``None`` when the tenant has no row for the family yet.
    """
    if not is_tenant_id(tenant):
        return None
    store = (stores or (lambda f: DynamoContentIndexStore(table_name, f)))(family)
    row = store.get(tenant)
    if row is None:
        return None
    prefix = f"{METADATA}.{namespace}."
    refusal = _refusal(row, namespace)
    # A backfill that failed on consecutive reconcile runs: one failure is a retry the next
    # sweep usually repairs, so it stays pending until the row has counted enough of them.
    backfill = row.backfill_failures.get(namespace)
    stuck = (
        backfill.error[:MAX_REASON_LENGTH] if backfill is not None and backfill.failing else None
    )
    paths: dict[str, dict[str, Any]] = {}
    for key, state in sorted(row.paths.items()):
        if not key.startswith(prefix) or state is PathState.RETIRED:
            continue
        entry: dict[str, Any] = {}
        if state is PathState.READY:
            entry["state"] = "applied"
        elif state is PathState.PENDING and refusal is not None:
            entry["state"] = "failed"
            entry["reason"] = refusal
        elif state is PathState.BACKFILLING and stuck is not None:
            entry["state"] = "failed"
            entry["reason"] = stuck
        else:
            # Pending without a refusal (waiting for a run) and backfilling (mapped, the
            # earlier documents are still being re-indexed) are both not finished.
            entry["state"] = "pending"
        paths[key[len(prefix) :]] = entry
    return {
        "family": family.value,
        "namespace": namespace,
        "indexState": row.state.value,
        "revision": row.ledger_revisions.get(namespace),
        "lastRunAt": row.last_run_at,
        "paths": paths,
    }

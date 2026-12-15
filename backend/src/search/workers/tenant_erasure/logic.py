"""Erase one tenant's saved-match and search-config data. Pure over table objects and an OpenSearch client.

Four things hold a deleted tenant's Search data:

* the ``search-saved-matches`` table: the saved matches, their ``BACKFILL#`` job rows, the
  ``SAVEDMATCHCOUNT`` row and the tenant's limit row;
* the ``search-saved-match-state`` table: one row per document the tenant's matches evaluated;
* the ``search-config`` table: the tenant's search profiles, the binding projections, the search
  providers and their runtime-registry records, all Search's read models;
* the tenant's percolator index ``saved-matches_{tenant}``.

Every table holds the tenant in one partition (``PK = TENANT#{tenant}``), so the rows are read by
one ``Query`` on the key. No scan and no secondary index is involved.

**Progress is the data.** A deleted row no longer comes back from a consistent ``Query``, so a run
that stops (out of time, a throttled batch, a crash) and the redelivery that follows find exactly
what is left. There is no checkpoint row to go stale, and none to erase afterwards. Phases run in
a fixed order (saved matches, match state, search config, index), each to empty before the next starts.

**Why the index goes last.** The registrar follows the table's stream and removes the percolator
document of every deleted row. Those removals tolerate a missing index (404), but a write after
the index is gone would build it again, so the rows go first and the index last.

The index is deleted by name; an absent index is success.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from boto3.dynamodb.conditions import Key
from domain.tenant_erasure import (
    COUNT_INDEX_DELETED,
    COUNT_MATCH_STATE,
    COUNT_SAVED_MATCHES,
    COUNT_SEARCH_CONFIG,
)
from infra.saved_match_mapping import index_name
from infra.saved_match_store import pk

from shared_utilities.content_indexes import is_tenant_id

#: Keys per ``Query`` page. ``BatchWriteItem`` takes at most 25 and ``batch_writer`` splits.
PAGE_SIZE = 100


class ErasureIncomplete(RuntimeError):  # noqa: N818 - a state, not a fault: the run resumes
    """The run stopped before the tenant was empty. Redelivery resumes it."""


class InvalidTenant(ValueError):
    """The event carries no tenant id the data could be addressed by."""


@dataclass(frozen=True)
class Erased:
    """What one run deleted."""

    saved_match_rows: int
    match_state_rows: int
    search_config_rows: int
    index_deleted: bool

    def counts(self) -> dict[str, int]:
        return {
            COUNT_SAVED_MATCHES: self.saved_match_rows,
            COUNT_MATCH_STATE: self.match_state_rows,
            COUNT_SEARCH_CONFIG: self.search_config_rows,
            COUNT_INDEX_DELETED: int(self.index_deleted),
        }


def partition_key(tenant_id: str) -> str:
    """The partition of ``tenant_id`` in every table (``TENANT#{tenant}``)."""
    return pk(tenant_id)


def erase_partition(
    table: Any,
    tenant_id: str,
    *,
    has_time: Callable[[], bool],
) -> int:
    """Delete every row of the tenant's partition. Returns the rows this run deleted.

    Raises:
        ErasureIncomplete: ``has_time`` said no while rows remained.
    """
    deleted = 0
    while True:
        page = table.query(
            KeyConditionExpression=Key("PK").eq(partition_key(tenant_id)),
            ProjectionExpression="PK, SK",
            ConsistentRead=True,
            Limit=PAGE_SIZE,
        )
        items = page.get("Items", [])
        if not items:
            return deleted
        if not has_time():
            raise ErasureIncomplete(f"out of time after deleting {deleted} rows")
        with table.batch_writer() as batch:
            for item in items:
                batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
        deleted += len(items)


def _status(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def delete_index(client: Any, tenant_id: str) -> bool:
    """Delete the tenant's percolator index. ``False`` when there was none (success).

    One ``DELETE`` by exact name (``index_name`` refuses anything outside the tenant grammar, so
    no wildcard can reach another tenant's index). No ``HEAD`` probe: the role holds the delete
    action on ``saved-matches_*`` and nothing that answers an existence check.
    """
    try:
        client.indices.delete(index=index_name(tenant_id))
    except Exception as exc:  # noqa: BLE001 - only a missing index is expected
        if _status(exc) == 404 or "index_not_found" in str(exc).lower():
            return False
        raise
    return True


def erase_tenant(
    tenant_id: str,
    *,
    saved_matches_table: Any,
    match_state_table: Any,
    search_config_table: Any,
    client: Any,
    has_time: Callable[[], bool] = lambda: True,
) -> Erased:
    """Erase the tenant's saved matches, match state, search config and percolator index.

    Raises:
        InvalidTenant: ``tenant_id`` is not a tenant id.
        ErasureIncomplete: ``has_time`` said no; the redelivery resumes.
        Exception: Any storage or OpenSearch failure; the caller retries.
    """
    if not is_tenant_id(tenant_id):
        raise InvalidTenant(f"{tenant_id!r} is not a tenant id")
    saved = erase_partition(saved_matches_table, tenant_id, has_time=has_time)
    state = erase_partition(match_state_table, tenant_id, has_time=has_time)
    config = erase_partition(search_config_table, tenant_id, has_time=has_time)
    return Erased(saved, state, config, delete_index(client, tenant_id))

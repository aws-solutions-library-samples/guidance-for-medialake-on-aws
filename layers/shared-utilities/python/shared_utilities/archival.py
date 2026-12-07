"""The hot-to-cold transition, in the one order that cannot lose data.

WHY THIS IS SHARED AND THE ARCHIVER LAMBDAS ARE NOT
---------------------------------------------------
Every domain that tiers data needs the same four steps in the same order, and
getting the order wrong loses history silently. The steps are generic; the
pieces they operate on are not. So the ORDERING lives here, once and tested,
and each domain owns a thin archiver Lambda that supplies its own natural key,
cold store, pointer write and index delete.

This is lifted from ``backend/src/pipelines/workers/execution_archiver``, which discovered
the ordering the hard way. That worker should be
refactored onto this helper so the sequencing has one home rather than two.

THE ORDER, AND WHY EACH STEP IS WHERE IT IS
-------------------------------------------
1. MERGE the full record into the cold tier on its natural key. Idempotent, so
   an at-least-once redelivery never duplicates a cold row — and a duplicated
   cost row is double-counted money.
2. Confirm the archive landed. Without a confirmation step, step 4 is a guess.
3. Write a durable pointer in the hot store so the record stays retrievable by
   direct reference after the hot copy is gone.
4. ONLY NOW delete the warm-tier (search) document.

If any step fails, the warm document is NOT deleted and the exception
propagates, so the caller can return a batch-item failure and let the source
redeliver. The cost of a retry is one redundant MERGE; the cost of getting this
backwards is history that exists nowhere.

Because a single consumer owns the whole sequence, there is no archive/delete
race with the indexer that handles INSERT/MODIFY.

Usage:
    from shared_utilities.archival import archive_expired_record

    archive_expired_record(
        record,
        natural_key_fn=lambda r: {"tenant_id": r["tenant_id"], "fact_id": r["fact_id"]},
        cold_store=store,
        write_pointer_fn=repo.write_cold_pointer,   # optional
        delete_index_fn=os_client.delete_document,  # optional
    )
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

__all__ = [
    "ArchivalError",
    "ArchiveOutcome",
    "archive_expired_record",
    "process_expiry_batch",
]


class ArchivalError(RuntimeError):
    """A step in the transition failed.

    Always raised rather than logged-and-continued: the whole point of the
    ordering is that a failure leaves the warm copy in place.
    """


class ArchiveOutcome:
    """What actually happened, for metrics and for tests.

    ``pointer_written`` and ``index_deleted`` are False when the caller supplied
    no callback for that step — not every store has a warm tier or needs a
    pointer, and a domain should not have to pass a no-op to say so.
    """

    __slots__ = ("archived", "index_deleted", "pointer_written")

    def __init__(self, *, archived: bool, pointer_written: bool, index_deleted: bool) -> None:
        self.archived = archived
        self.pointer_written = pointer_written
        self.index_deleted = index_deleted

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return (
            f"ArchiveOutcome(archived={self.archived}, "
            f"pointer_written={self.pointer_written}, index_deleted={self.index_deleted})"
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ArchiveOutcome):
            return NotImplemented
        return (
            self.archived == other.archived
            and self.pointer_written == other.pointer_written
            and self.index_deleted == other.index_deleted
        )


def archive_expired_record(
    record: dict[str, Any],
    *,
    natural_key_fn: Callable[[dict[str, Any]], dict[str, Any]],
    cold_store: Any,
    write_pointer_fn: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    delete_index_fn: Callable[[dict[str, Any]], None] | None = None,
) -> ArchiveOutcome:
    """Move one expired record from hot to cold, in the safe order.

    Args:
        record: The full expired record — a DynamoDB Streams ``OLD_IMAGE``,
            already deserialised. It must be complete: this is the last moment
            the data exists in the hot tier.
        natural_key_fn: Derives the cold-store MERGE key. Domain knowledge, so
            the caller owns it.
        cold_store: Anything with ``merge(record)``. See
            ``shared_utilities.cold_store``.
        write_pointer_fn: ``(record, key) -> None``. Writes a durable reference
            so the archived record stays retrievable. Omit if the domain has no
            pointer concept.
        delete_index_fn: ``(record) -> None``. Removes the warm-tier document.
            Omit if the domain has no warm tier.

    Returns:
        What was done.

    Raises:
        ArchivalError: Any step failed. The warm document is left in place.
    """
    try:
        key = natural_key_fn(record)
    except Exception as exc:
        raise ArchivalError(f"could not derive the natural key: {exc}") from exc
    if not key:
        raise ArchivalError("natural key is empty — a MERGE without a predicate would append")

    # (1) + (2) archive and confirm. A raising merge is the confirmation: the
    # adapter waits for the query to reach a terminal state and raises on
    # anything other than success, so reaching the next line means it landed.
    try:
        cold_store.merge(record)
    except Exception as exc:
        raise ArchivalError(f"cold-tier archive failed, warm copy retained: {exc}") from exc

    # (3) pointer, so the record is still reachable by direct reference.
    pointer_written = False
    if write_pointer_fn is not None:
        try:
            write_pointer_fn(record, key)
            pointer_written = True
        except Exception as exc:
            # Deliberately fatal. Without the pointer the cold row is orphaned
            # from the application's point of view, and deleting the warm doc
            # now would make it unreachable. Retry is safe: MERGE is idempotent
            # and the pointer write should be too.
            raise ArchivalError(
                f"cold pointer write failed after archiving, warm copy retained: {exc}"
            ) from exc

    # (4) only now is it safe to drop the warm document.
    index_deleted = False
    if delete_index_fn is not None:
        try:
            delete_index_fn(record)
            index_deleted = True
        except Exception as exc:
            raise ArchivalError(f"warm-tier delete failed after archiving: {exc}") from exc

    return ArchiveOutcome(
        archived=True, pointer_written=pointer_written, index_deleted=index_deleted
    )


def process_expiry_batch(
    records: list[tuple[str, dict[str, Any]]],
    *,
    natural_key_fn: Callable[[dict[str, Any]], dict[str, Any]],
    cold_store: Any,
    write_pointer_fn: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    delete_index_fn: Callable[[dict[str, Any]], None] | None = None,
    on_error: Callable[[str, Exception], None] | None = None,
) -> list[dict[str, str]]:
    """Archive a batch, returning partial-batch failures for the source to retry.

    One bad record must not fail the whole batch, and a failed record must not be
    silently dropped — hence the AWS partial-batch-failure shape rather than an
    all-or-nothing raise. Records that fail here are redelivered and eventually
    land in the DLQ, which is what makes the tier transition lossless.

    Args:
        records: ``[(item_identifier, record)]``. The identifier is the
            source's own sequence number or message id, returned verbatim.
        on_error: Called with ``(item_identifier, exception)`` for each failure,
            for logging and metrics. Must not raise.

    Returns:
        ``[{"itemIdentifier": ...}]`` for every record that failed, in the shape
        Lambda expects for ``batchItemFailures``.
    """
    failures: list[dict[str, str]] = []
    for item_identifier, record in records:
        try:
            archive_expired_record(
                record,
                natural_key_fn=natural_key_fn,
                cold_store=cold_store,
                write_pointer_fn=write_pointer_fn,
                delete_index_fn=delete_index_fn,
            )
        except Exception as exc:
            if on_error is not None:
                on_error(item_identifier, exc)
            failures.append({"itemIdentifier": item_identifier})
    return failures

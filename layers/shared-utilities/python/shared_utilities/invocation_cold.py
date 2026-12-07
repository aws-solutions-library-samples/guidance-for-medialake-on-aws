"""The domain-agnostic half of archiving invocations to a cold Iceberg export.

WHY THIS IS SHARED
------------------
Four surfaces record invocations, and the path from a conformed
``shared_utilities.invocation.InvocationFact`` to a cold row is the same for all of
them: derive the partition, flatten the nested objects to JSON text, flatten the log
pointer to scalars, drop the empties, and drain an SQS batch into one idempotent
MERGE.

What differs per domain is only DATA: which columns the table declares, which of them
are JSON, and what the partition column is called. So the mechanism lives here once
and each domain supplies a :class:`ColdProjection` describing its own table.

The alternative — a copy per domain — is how the four exports would drift into four
subtly different shapes, which is exactly what the conformed contract exists to
prevent. It is also how a fix to the "absent is not zero" rule would land in one
archiver and not the other three.

WHAT STAYS IN THE DOMAIN
------------------------
The mapping from that domain's OWN stored record to an ``InvocationFact``. That is
genuine domain knowledge — only the Models domain knows that ``executedAt`` minus
``latencyMs`` is when the call started — and pretending it is generic would mean a
shared module full of per-domain special cases.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ARCHIVE_LIST_COLUMNS",
    "DEFAULT_ARCHIVE_LIMIT",
    "MAX_ARCHIVE_LIMIT",
    "ColdProjection",
    "archive_partition_bounds",
    "archive_row_to_item",
    "drain_to_cold",
    "project_fact_row",
    "read_archive",
    "rows_from_messages",
]


@dataclass(frozen=True)
class ColdProjection:
    """How one domain's cold table is shaped.

    Attributes:
        column_types: The declared cold schema, ``{column: athena_type}``. Only
            declared columns are ever written, so a field the contract gains but the
            table has not is dropped here rather than failing the MERGE.
        partition_column: Column holding the derived partition value.
        partition_of: ``(started_at, granularity) -> str``. Supplied rather than
            imported so a domain can partition at a different granularity, and so
            this module needs no knowledge of the format.
        json_columns: Columns stored as canonical JSON text. Heterogeneous nested
            values (ints, decimals, nested attribution) do not fit
            ``map(varchar,varchar)``, and Athena reads them with ``json_extract``.
        log_ref_prefix: Prefix for the flattened log-pointer columns. Flattened so a
            query can filter on size or content type without parsing JSON.
    """

    column_types: dict[str, str]
    partition_column: str
    partition_of: Callable[[str, str], str]
    json_columns: tuple[str, ...] = ("usage", "cost", "caller_context", "attributes")
    log_ref_prefix: str = "log_ref_"
    #: Populated lazily; kept so ``as_row`` output can be checked against the schema
    #: without recomputing the set per record.
    _declared: frozenset[str] = field(default_factory=frozenset, compare=False)


def project_fact_row(
    fact_row: dict[str, Any], projection: ColdProjection, *, granularity: str
) -> dict[str, Any]:
    """Project one ``InvocationFact.as_row()`` payload onto cold columns.

    Empty values are OMITTED rather than written as ``""``. The cold store skips
    absent columns, which yields SQL NULL on insert and PRESERVES the existing value
    on update — so a later partial delivery cannot blank a field an earlier one
    populated. Writing ``""`` instead would overwrite real data with a value that
    also reads as "measured, and empty".
    """
    row: dict[str, Any] = {}
    prefix = projection.log_ref_prefix
    for column in projection.column_types:
        if column in projection.json_columns or column.startswith(prefix):
            continue
        if column == projection.partition_column:
            continue
        value = fact_row.get(column)
        if value is None or value == "":
            continue
        row[column] = value

    started_at = fact_row.get("started_at")
    if not started_at:
        raise ValueError("invocation fact has no started_at; cannot derive its partition")
    row[projection.partition_column] = projection.partition_of(str(started_at), granularity)

    for column in projection.json_columns:
        value = fact_row.get(column)
        if value:
            # sort_keys so identical content always renders identically: an unstable
            # key order would make every redelivery look like a changed value and
            # rewrite the row for nothing.
            row[column] = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)

    log_ref = fact_row.get("log_ref") or {}
    if log_ref:
        flattened = {
            f"{prefix}bucket": log_ref.get("bucket", ""),
            f"{prefix}key": log_ref.get("key", ""),
            f"{prefix}size_bytes": int(log_ref.get("sizeBytes", 0) or 0),
            f"{prefix}content_type": log_ref.get("contentType", ""),
        }
        # Only columns the table actually declares, and only non-empty ones — same
        # omit rule as above.
        for column, value in flattened.items():
            if column in projection.column_types and value not in (None, ""):
                row[column] = value

    return row


def rows_from_messages(
    records: list[dict[str, Any]],
    projection: ColdProjection,
    *,
    granularity: str,
    on_error: Callable[[str, Exception], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Parse SQS records into cold rows, isolating the ones that cannot be parsed.

    A malformed message becomes its own partial-batch failure rather than failing the
    batch. Failing the batch would make one bad message block every good one behind
    it indefinitely: the message is redelivered, fails identically, and the queue
    stops draining. Isolating it lets the batch commit and sends only that message to
    the DLQ.
    """
    rows: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for record in records:
        message_id = record.get("messageId", "")
        try:
            fact_row = json.loads(record["body"])
            rows.append(project_fact_row(fact_row, projection, granularity=granularity))
        except Exception as exc:
            if on_error is not None:
                on_error(message_id, exc)
            failures.append({"itemIdentifier": message_id})
    return rows, failures


def drain_to_cold(
    records: list[dict[str, Any]],
    *,
    cold_store: Any,
    projection: ColdProjection,
    granularity: str,
    on_parse_error: Callable[[str, Exception], None] | None = None,
    on_write_error: Callable[[Exception], None] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Drain one SQS batch into one Iceberg commit PER ROW SHAPE.

    Returns the AWS partial-batch-failure shape. Losslessness comes from that rather
    than from deleting messages by hand: on a failed commit the whole batch is
    redelivered, and because the MERGE is idempotent a redelivery is a no-op. Deleting
    eagerly and then failing would lose the batch.

    WHY THE BATCH IS GROUPED BY COLUMN SET
    --------------------------------------
    ``merge_batch`` refuses a batch whose rows disagree about which columns are present,
    because a MERGE has one column list and filling the gap with NULL would record "zero"
    where the truth is "not measured". That guard is right, and this function used to
    ignore it — it passed every row in one call, so ANY batch mixing a success with a
    failure blew up on ``error_code``, which is close to every real batch.

    Measured in ``<dev-account>``: two invocations written a millisecond apart, one
    SUCCEEDED and one FAILED, and the archiver rejected the pair on the first attempt and
    every redelivery after it.

    So rows are grouped by their exact column set and each group is its own commit. That
    is more than one commit per batch, but bounded by the number of distinct shapes — in
    practice two or three — rather than by the number of records, which is the property
    batching exists to protect.

    A shape that fails does NOT stop the others. Its messages are reported for
    redelivery and the remaining shapes still land, because a schema problem affecting
    one shape is no reason to withhold rows that are fine.
    """
    if not records:
        return {"batchItemFailures": []}

    rows, failures = rows_from_messages(
        records, projection, granularity=granularity, on_error=on_parse_error
    )
    if not rows:
        return {"batchItemFailures": failures}

    # Grouped by the frozen set of present columns, which is exactly the property
    # merge_batch checks. Insertion order is preserved within a group so "last occurrence
    # wins" de-duplication behaves the same as it would in one call.
    groups: dict[frozenset[str], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(frozenset(row), []).append(row)

    failed_shapes = 0
    for group in groups.values():
        try:
            cold_store.merge_batch(group)
        except Exception as exc:
            if on_write_error is not None:
                on_write_error(exc)
            failed_shapes += 1

    if failed_shapes:
        # The whole batch is redelivered rather than only the failed shape's messages: SQS
        # partial-batch-failure works per MESSAGE, and a row cannot be traced back to the
        # message it came from once shapes are regrouped. Redelivering all of them is safe
        # because the MERGE is idempotent, and it is the honest option — reporting success
        # for messages whose rows may not have landed is not.
        isolated = {f["itemIdentifier"] for f in failures}
        return {
            "batchItemFailures": failures
            + [
                {"itemIdentifier": r["messageId"]}
                for r in records
                if r.get("messageId") not in isolated
            ]
        }

    return {"batchItemFailures": failures}


# ---------------------------------------------------------------------------
# Reading the export back
# ---------------------------------------------------------------------------
#
# The read is here rather than in a module of its own because it needs exactly what
# ColdProjection already carries: the declared schema (to validate a projection), the
# partition column and the partition function (to prune). A separate module would
# either duplicate those three or import them back, and the pair would drift.
#
# Like the write side, what differs per domain is only data: how the scope column is
# named in the API (``modelId``, ``agentId``) and which columns the list needs.

#: Columns an archive list returns. Deliberately not every column — ``attributes`` and
#: ``caller_context`` are large and a list view does not show them, and a narrower
#: projection is a cheaper Athena scan, which is the cost this tier exists to keep
#: proportionate.
ARCHIVE_LIST_COLUMNS: tuple[str, ...] = (
    "tenant_id",
    "domain",
    "invocation_id",
    "scope_id",
    "status",
    "started_at",
    "completed_at",
    "duration_ms",
    "error_code",
    "source_service",
    "usage",
    "cost",
    # Included despite its width: it is where each domain keeps the fields its own row
    # renders (an agent run's model and kind, a model call's provider). Without it an
    # archived row could not be shown in the same grid as a live one. Volume here is
    # low enough that the extra scan is noise.
    "attributes",
    "log_ref_bucket",
    "log_ref_key",
    "log_ref_size_bytes",
)

#: Hard cap, matching the fast tier's. An archive read scans a table holding the whole
#: history, so an unbounded limit would try to return it.
MAX_ARCHIVE_LIMIT = 200
DEFAULT_ARCHIVE_LIMIT = 50


def archive_partition_bounds(
    projection: ColdProjection,
    *,
    since: str = "",
    until: str = "",
    granularity: str = "day",
) -> tuple[dict[str, str], dict[str, str]]:
    """Translate timestamp bounds into PARTITION bounds as well.

    Filtering on the partition column rather than only on ``started_at`` is what lets
    Iceberg prune whole partitions — the difference between scanning a window and
    scanning the table. The timestamp predicates are kept too, because a partition is
    coarser than the requested window and would otherwise return rows just outside it.
    """
    at_least: dict[str, str] = {}
    at_most: dict[str, str] = {}
    if since:
        at_least[projection.partition_column] = projection.partition_of(since, granularity)
        at_least["started_at"] = since
    if until:
        at_most[projection.partition_column] = projection.partition_of(until, granularity)
        at_most["started_at"] = until
    return at_least, at_most


def _parse_json_cell(value: str | None, *, on_error: Callable[[str], None] | None = None) -> Any:
    """Parse one JSON column back out of Athena's all-text results.

    A malformed blob yields ``None`` rather than failing the page: the row's identity
    and outcome are still worth returning, and one bad ``usage`` value should not hide
    an invocation from an operator looking for it.
    """
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        if on_error is not None:
            on_error(value[:200])
        return None


def _parse_int_cell(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def archive_row_to_item(
    row: dict[str, str | None],
    *,
    scope_key: str,
    on_json_error: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Shape one Athena row into an API item.

    ``scope_key`` is the only domain-specific input: the conformed column is always
    ``scope_id``, but each surface names it for what it scopes — a model or an agent.
    Renaming here rather than in the contract keeps one cold schema readable by the
    cross-domain view while each API stays idiomatic to its own page.
    """
    item: dict[str, Any] = {
        "invocationId": row.get("invocation_id"),
        "domain": row.get("domain"),
        scope_key: row.get("scope_id"),
        "status": row.get("status"),
        "startedAt": row.get("started_at"),
        "completedAt": row.get("completed_at"),
        "durationMs": _parse_int_cell(row.get("duration_ms")),
        "errorCode": row.get("error_code"),
        "sourceService": row.get("source_service"),
        "usage": _parse_json_cell(row.get("usage"), on_error=on_json_error),
        "cost": _parse_json_cell(row.get("cost"), on_error=on_json_error),
        "attributes": _parse_json_cell(row.get("attributes"), on_error=on_json_error),
    }
    if row.get("log_ref_bucket") and row.get("log_ref_key"):
        item["logRef"] = {
            "bucket": row["log_ref_bucket"],
            "key": row["log_ref_key"],
            "sizeBytes": _parse_int_cell(row.get("log_ref_size_bytes")),
        }
    return item


def conformed_view(row: dict[str, Any], *, scope_key: str) -> dict[str, Any]:
    """One conformed row, whichever deeper tier returned it.

    The recent tier returns the index document as stored (snake_case, ``scope_id``) and
    the archive returns :func:`archive_row_to_item`'s API spelling (camelCase,
    ``scope_key``). A domain that renders both in one list has to read them through one
    shape, or the second tier it was not tested against renders blank - which is what
    happened to cost and model on every recent and archived row.
    """

    def pick(snake: str, camel: str) -> Any:
        value = row.get(snake)
        return row.get(camel) if value is None else value

    return {
        "invocation_id": pick("invocation_id", "invocationId") or "",
        "scope_id": pick("scope_id", scope_key) or "",
        "status": row.get("status") or "",
        "started_at": pick("started_at", "startedAt") or "",
        "completed_at": pick("completed_at", "completedAt"),
        "duration_ms": pick("duration_ms", "durationMs"),
        "error_code": pick("error_code", "errorCode") or "",
        "source_service": pick("source_service", "sourceService") or "",
        "usage": row.get("usage") or {},
        "cost": row.get("cost") or {},
        "attributes": row.get("attributes") or {},
    }


def read_archive(
    event: dict[str, Any],
    *,
    cold_store: Any,
    projection: ColdProjection,
    scope_key: str,
    granularity: str = "day",
    columns: tuple[str, ...] = ARCHIVE_LIST_COLUMNS,
    on_json_error: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Answer one archive query against a domain's cold export.

    The tenant is taken from the event and applied as a MANDATORY filter. The caller is
    the domain's own API role, which has already authenticated and authorised the
    request, so the tenant is an authorisation decision already made rather than user
    input — but it is still applied on every query, so a bug that dropped it returns no
    rows rather than another tenant's.

    Returns the tier alongside the items so the caller can pass it straight through.
    Deriving the tier in two places is how the two come to disagree.
    """
    tenant_id = str(event.get("tenantId") or "")
    if not tenant_id:
        raise ValueError("tenantId is required: an archive read is always tenant-scoped")

    # `or DEFAULT` would be wrong here: a supplied 0 is falsy, so it would silently
    # become 50 and a caller that asked for nothing would receive a full page. Absent
    # is not zero — absence takes the default, and 0 is an out-of-range REQUEST.
    requested = event.get("limit")
    limit = int(DEFAULT_ARCHIVE_LIMIT if requested is None or requested == "" else requested)
    if limit < 1 or limit > MAX_ARCHIVE_LIMIT:
        # Rejected rather than clamped, so a caller asking for more than the cap learns
        # it did not get what it asked for. A clamped page reads as "there are only
        # this many", which is a different and wrong statement.
        raise ValueError(f"limit must be between 1 and {MAX_ARCHIVE_LIMIT}")

    at_least, at_most = archive_partition_bounds(
        projection,
        since=str(event.get("since") or ""),
        until=str(event.get("until") or ""),
        granularity=granularity,
    )

    equals = {"tenant_id": tenant_id}
    if event.get(scope_key):
        equals["scope_id"] = str(event[scope_key])
    if event.get("status"):
        equals["status"] = str(event["status"])

    rows = cold_store.select(
        columns=columns,
        equals=equals,
        at_least=at_least,
        at_most=at_most,
        order_by="started_at",
        descending=True,
        limit=limit,
    )

    return {
        "items": [
            archive_row_to_item(row, scope_key=scope_key, on_json_error=on_json_error)
            for row in rows
        ],
        "searchedTier": "archive",
        # No cursor. Athena has no stable resume token, and emulating one with OFFSET
        # re-scans everything before it — so the archive returns a bounded newest-first
        # page and a caller who needs more narrows the window instead. Saying so
        # explicitly beats returning a cursor that quietly costs a full re-scan a page.
        "nextCursor": None,
    }

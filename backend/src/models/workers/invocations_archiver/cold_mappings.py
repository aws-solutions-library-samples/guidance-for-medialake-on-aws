"""The published cold schema for a model invocation, and the one place it is declared.

WHY A MODULE RATHER THAN AN INLINE DICT
---------------------------------------
Two consumers must agree on this schema exactly, and they run at different times:

* **CDK synth** — ``ColdTierTable`` reads it to create the Iceberg table and to
  drive the additive schema reconcile.
* **Runtime** — the drain worker reads it to build the batched MERGE.

A drift between the two surfaces as an Athena ``COLUMN_NOT_FOUND`` at write time,
against records that have nowhere else to go. Declaring it once removes the
possibility. Same reason ``pipelines/infra/cold_mappings.py`` exists.

WHY EVERY TIMESTAMP IS ``varchar``
----------------------------------
The cold tier is written through ``AthenaIcebergColdStore``, which renders values
as ``CAST(<literal> AS <type>)``. Trino's CAST from VARCHAR to TIMESTAMP accepts
only ``YYYY-MM-DD HH:MM:SS`` — it rejects both the ``T`` separator and the
``+00:00`` offset that ``datetime.isoformat()`` produces, which is the shape every
timestamp in this platform carries. A ``timestamp`` column here would deploy
cleanly and then fail every write.

``shared_utilities.invocation`` normalises timestamps to millisecond ISO-8601 with
an offset, so the strings sort and compare correctly as text — lexicographic order
on a fixed-width ISO-8601 string with a constant offset IS chronological order,
which is what makes the retention ``DELETE`` and the archive range queries work
without a temporal type. ``ColdTierTable`` can accept real temporal types when the
writer is Spark; this domain's writer is Athena.
"""

from __future__ import annotations

__all__ = [
    "INVOCATIONS_COLUMN_TYPES",
    "INVOCATIONS_KEY_COLUMNS",
    "INVOCATIONS_PARTITION_COLUMN",
    "INVOCATIONS_RETENTION_COLUMN",
    "INVOCATIONS_TABLE",
    "invocation_partition",
]

#: Iceberg table inside the domain's cold namespace.
INVOCATIONS_TABLE = "invocations"

#: The published cold schema for one invocation.
#:
#: Mirrors ``shared_utilities.invocation.InvocationFact.as_row()`` — that method is
#: the single projection feeding both the search index and this table, so a column
#: here without a field there is a column that is never written, and a field there
#: without a column here is data that is silently dropped at the boundary. A test
#: asserts the two agree.
INVOCATIONS_COLUMN_TYPES: dict[str, str] = {
    # --- natural key -------------------------------------------------------
    "tenant_id": "varchar",
    "domain": "varchar",
    "invocation_id": "varchar",
    # --- partition ---------------------------------------------------------
    # Derived from started_at, stored explicitly. Iceberg hidden partitioning
    # would normally derive this, but the partition spec cannot be declared
    # through any engine in this write path (s3tables:CreateTable takes only a
    # schema, and Athena's Iceberg DDL has no partition evolution), so it is a
    # real column that queries and the retention DELETE filter on directly.
    "started_date": "varchar",
    # --- what ran ----------------------------------------------------------
    "scope_id": "varchar",
    "status": "varchar",
    "source_service": "varchar",
    "correlation_id": "varchar",
    # --- when --------------------------------------------------------------
    "started_at": "varchar",
    "completed_at": "varchar",
    "duration_ms": "bigint",
    # --- outcome -----------------------------------------------------------
    "error_code": "varchar",
    "error_message": "varchar",
    # --- measured quantities and attribution -------------------------------
    # Stored as canonical JSON text rather than a map(varchar, varchar), because
    # the values are genuinely heterogeneous (integers, decimals, nested caller
    # context) and a map would force every reader to parse the strings anyway
    # while losing the ability to hold a nested object at all. Athena's
    # json_extract reads these directly.
    "usage": "varchar",
    "cost": "varchar",
    "caller_context": "varchar",
    "attributes": "varchar",
    # --- oversized payload pointer ----------------------------------------
    "log_ref_bucket": "varchar",
    "log_ref_key": "varchar",
    "log_ref_size_bytes": "bigint",
    "log_ref_content_type": "varchar",
    # --- provenance --------------------------------------------------------
    "schema_version": "varchar",
}

#: ``(tenant_id, domain, invocation_id)``.
#:
#: ``domain`` is in the key so two surfaces cannot collide on a shared id, and so
#: the predicate lines up with how the conformed cross-domain view filters. Every
#: part is non-empty by construction in ``InvocationFact``, which matters because a
#: NULL in a MERGE predicate matches nothing and would append a duplicate row on
#: every at-least-once redelivery.
INVOCATIONS_KEY_COLUMNS: tuple[str, ...] = ("tenant_id", "domain", "invocation_id")

#: The column the table is partitioned on and the retention DELETE filters.
INVOCATIONS_PARTITION_COLUMN = "started_date"

#: The column retention compares against. Deliberately the PARTITION column rather
#: than the full ``started_at`` timestamp: comparing on the partition column lets
#: Iceberg prune to whole partitions, so expiry is metadata work instead of a
#: row-by-row rewrite.
INVOCATIONS_RETENTION_COLUMN = INVOCATIONS_PARTITION_COLUMN


def invocation_partition(started_at: str, *, granularity: str = "day") -> str:
    """Derive the partition value from a normalised ISO-8601 timestamp.

    Returns a fixed-width, lexicographically ordered prefix, so a string ``<``
    comparison against another value of the same granularity is a chronological
    comparison — which is what lets the retention DELETE and the archive range
    queries work against a ``varchar`` column.

    Granularity is a deploy-config value (``cold_partition_granularity``) rather
    than a constant, because the right choice depends on write rate: ``day`` keeps
    the partition count low at this volume, while ``hour`` would only pay for
    itself under heavy write and otherwise multiplies small files — which also
    matters because files under 128 KB are not eligible for Intelligent-Tiering.

    Args:
        started_at: Millisecond ISO-8601 with an offset, as
            ``shared_utilities.invocation`` produces.
        granularity: ``hour`` | ``day`` | ``month``.
    """
    widths = {"month": 7, "day": 10, "hour": 13}
    width = widths.get(granularity)
    if width is None:
        raise ValueError(
            f"unsupported partition granularity {granularity!r}; expected one of {sorted(widths)}"
        )
    if len(started_at) < width:
        raise ValueError(
            f"started_at {started_at!r} is too short to derive a {granularity} "
            "partition; expected millisecond ISO-8601 with an offset"
        )
    # "2026-08-29T04" for hour: the T is retained deliberately, so the value is
    # unambiguous on sight and cannot be mistaken for a date.
    return started_at[:width]

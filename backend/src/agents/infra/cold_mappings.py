"""Published cold-tier schema for agent cost facts — the single declaration.

WHY THIS IS ITS OWN DEPENDENCY-FREE MODULE
------------------------------------------
Two things must agree on this schema exactly: the archiver Lambda that MERGEs
rows in, and the CDK construct that CREATES the Iceberg table. If they drift, the
failure is not a deploy error — it is an Athena "column not found" at TTL-expiry
time, hours later, on the only remaining copy of a cost record.

So it is declared once here and both sides read it. This module imports nothing,
which is what lets ``infra/constants`` load it by file path at synth time. That is
the same discipline the OpenSearch mappings modules already follow in this repo,
and for the same reason.

WHY THE TYPES ARE THE ATHENA DIALECT
------------------------------------
The archiver binds values through ``CAST(? AS <type>)`` in Athena SQL, so Athena
is the dialect the runtime actually needs. The CDK side converts to Iceberg types
when it declares the table — a mechanical, total mapping. Declaring Iceberg here
instead would put the conversion in the hot path, where a mistake surfaces as a
failed write rather than a failed synth.

MONEY COLUMNS
-------------
``amount`` is ``decimal(38,12)`` and never a float. Twelve fractional digits
because a per-token price is routinely in the 1e-8 range and a per-request price
smaller still; rounding at the fact level would make a monthly total wrong by an
amount that grows with usage. ``decimal`` and not ``double`` because binary
floating point cannot represent a decimal price exactly, and "the total is off by
a cent and nobody can say why" is the exact failure this avoids.
"""

from __future__ import annotations

__all__ = [
    "COST_FACTS_COLUMN_TYPES",
    "COST_FACTS_KEY_COLUMNS",
    "COST_FACTS_TABLE",
    "INVOCATIONS_COLUMN_TYPES",
    "INVOCATIONS_KEY_COLUMNS",
    "INVOCATIONS_PARTITION_COLUMN",
    "INVOCATIONS_RETENTION_COLUMN",
    "INVOCATIONS_TABLE",
    "invocation_partition",
]

#: Table name inside this domain's cold namespace. The same name in every
#: participating domain, so the conformed cross-domain union is one template
#: rather than a per-domain special case.
COST_FACTS_TABLE = "cost_facts"

#: The published cold schema. Owned by the agents domain: the conformed
#: cross-domain views READ this namespace and never write it, and no other domain
#: writes it either.
#:
#: ``dimension`` is a column rather than a table split so one query sums model
#: tokens and AgentCore runtime together per agent.
COST_FACTS_COLUMN_TYPES: dict[str, str] = {
    "tenant_id": "varchar",
    "fact_id": "varchar",
    "occurred_at": "varchar",
    "schema_version": "varchar",
    "dimension": "varchar",
    "source_service": "varchar",
    "provider": "varchar",
    "resource_id": "varchar",
    "region": "varchar",
    "agent_id": "varchar",
    "session_id": "varchar",
    "turn_id": "varchar",
    #: The reverse of the record's ``cost_fact_ids``. Load-bearing HERE in
    #: particular: the invocation record lives in DynamoDB under a 30-day TTL, so
    #: once a fact reaches this tier the record that pointed at it is gone. Without
    #: this column, "what did that run cost" is unanswerable for any run older than
    #: the hot window — which is most of the history this tier exists to keep.
    "invocation_id": "varchar",
    "amount": "decimal(38,12)",
    "currency": "varchar",
    "cost_status": "varchar",
    "rate_version": "varchar",
    "rate_effective_from": "varchar",
    "input_tokens": "bigint",
    "output_tokens": "bigint",
    "vcpu_seconds": "decimal(38,6)",
    "gb_seconds": "decimal(38,6)",
    "unit_count": "bigint",
}

#: Natural key: the same key the hot tier uses, which is why a redelivered
#: ``REMOVE`` updates the cold row in place instead of double-counting it.
#:
#: Deliberately excludes ``occurred_at``. Including a per-attempt timestamp would
#: make every redelivery a new row, and a duplicated cost row is double-billed
#: money. Time ordering is served by the GSI in the hot tier and by ``occurred_at``
#: as an ordinary column here.
COST_FACTS_KEY_COLUMNS: tuple[str, ...] = ("tenant_id", "fact_id")


# ---------------------------------------------------------------------------
# Agent invocations — the observability export
# ---------------------------------------------------------------------------
#
# Distinct from the cost facts above in one way that shapes everything else: cost
# facts are archived at TTL EXPIRY, so the Iceberg row is the last copy and the write
# must be ordered against the hot delete. Invocations are archived CONTINUOUSLY from
# the same stream, so the cold row exists long before the hot one expires — which is
# what lets the UI's archive fallback be truthful, and reduces the TTL to a
# hot-window knob.

#: Iceberg table inside the agents invocations namespace.
INVOCATIONS_TABLE = "invocations"

#: The published cold schema for one agent invocation.
#:
#: Mirrors ``shared_utilities.invocation.InvocationFact.as_row()``, which is the single
#: projection feeding both the search index and this table — so a column here without a
#: field there is never written, and a field there without a column here is silently
#: dropped at the boundary.
#:
#: Every timestamp is ``varchar`` for the reason ``cold_store`` documents: the writer
#: renders values as ``CAST(<literal> AS <type>)``, and Trino's CAST from VARCHAR to
#: TIMESTAMP rejects both the ``T`` separator and the ``+00:00`` offset that
#: ``isoformat()`` produces. The contract normalises to millisecond ISO-8601, whose
#: lexicographic order IS its chronological order — which is what makes the retention
#: DELETE and the archive range queries work without a temporal type.
INVOCATIONS_COLUMN_TYPES: dict[str, str] = {
    # --- natural key -------------------------------------------------------
    "tenant_id": "varchar",
    "domain": "varchar",
    "invocation_id": "varchar",
    # --- partition ---------------------------------------------------------
    # A real stored column rather than Iceberg hidden partitioning, because no engine
    # in this write path can declare a partition spec: s3tables:CreateTable takes only
    # a schema, and Athena's Iceberg DDL has no partition evolution.
    "started_date": "varchar",
    # --- what ran ----------------------------------------------------------
    # The AGENT, because "last X for this thing" on the Agents page means per agent.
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
    # Canonical JSON text rather than map(varchar,varchar): the values are genuinely
    # heterogeneous and a map would force every reader to parse the strings anyway
    # while losing the ability to hold a nested object at all.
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
#: ``domain`` is in the key so two surfaces cannot collide on a shared id, and so the
#: predicate lines up with how the conformed cross-domain view filters. Every part is
#: non-empty by construction in ``InvocationFact``, which matters because a NULL in a
#: MERGE predicate matches nothing and would append a duplicate on every
#: at-least-once redelivery.
INVOCATIONS_KEY_COLUMNS: tuple[str, ...] = ("tenant_id", "domain", "invocation_id")

#: The column the table is partitioned on and the retention DELETE compares against.
#: Comparing the partition column rather than the full timestamp is what lets Iceberg
#: prune whole partitions instead of rewriting rows.
INVOCATIONS_PARTITION_COLUMN = "started_date"
INVOCATIONS_RETENTION_COLUMN = INVOCATIONS_PARTITION_COLUMN


def invocation_partition(started_at: str, *, granularity: str = "day") -> str:
    """Derive the partition value from a normalised ISO-8601 timestamp.

    Returns a fixed-width, lexicographically ordered prefix, so a string ``<``
    comparison against another value of the same granularity is a chronological
    comparison.

    Granularity is a deploy-config value rather than a constant because the right
    choice depends on write rate: ``day`` keeps the partition count low at this
    volume, while ``hour`` only pays off under heavy write and otherwise multiplies
    small files — which matters because files under 128 KB are not eligible for
    Intelligent-Tiering auto-tiering.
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
    return started_at[:width]

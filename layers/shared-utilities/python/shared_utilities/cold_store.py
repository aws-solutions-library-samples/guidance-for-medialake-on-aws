"""Cold-tier adapter: idempotent MERGE into an S3 Tables (Iceberg) table.

WHY THIS IS IN THE SHARED LAYER
-------------------------------
``backend/src/pipelines/workers/execution_archiver/handler.py`` has assumed this
adapter for a while and never had it: its ``ColdStore.merge``
raises ``NotImplementedError`` and it imports ``from infra.cold_store import
S3TablesColdStore``, which does not exist. That is a bare ``infra.*`` import, so
it resolves to the *pipelines* domain layer — building it there would make the
adapter pipelines-owned code that no other domain could use without a domain
violation. It has never been implemented, so building it here costs nothing and
every domain gets it automatically.

The adapter holds no domain knowledge. The table, its column types, and the
natural key all come from the caller, so pipeline executions and cost facts use
the same code with different arguments.

WHY MERGE AND NOT INSERT
------------------------
The archiver is driven by DynamoDB Streams, which are at-least-once. An append
would duplicate a cold row on every re-delivery, and a duplicated cost row is
double-counted money. MERGE on the natural key makes re-delivery a no-op.

WHY ATHENA
----------
Writing Iceberg from Lambda otherwise means bundling pyarrow + pyiceberg, which
is hundreds of megabytes in a layer that every function in the platform loads.
Athena speaks Iceberg MERGE natively, needs only botocore, and the caller is a
background TTL-driven worker where seconds of latency are irrelevant. Athena is
also already the query engine for the conformed cross-domain views, so this adds
no new technology to the platform.

SQL SAFETY
----------
Identifiers cannot be parameterised in any SQL engine, so table, namespace and
column names are validated against a strict pattern and their declared types
against an allowlist. A caller cannot smuggle SQL through a column name.

Values in the MERGE below are rendered as VALIDATED INLINE LITERALS, not sent
through ``ExecutionParameters``. The reason is measured, not theoretical: a ``?``
in Athena is NOT a bound value — the parameter text is substituted and evaluated
as a SQL expression (see :func:`sql_string_literal` for the proof, including a
function call that executed). ``ExecutionParameters`` is therefore not a safety
boundary at all. The previous version survived on it only because of what the
current callers write — an ISO-8601 timestamp, an opaque id, or a decimal amount,
none of which parse as an expression — which is a property of the CALLERS, not of
the mechanism, and this is the money-write path. String values now go through
:func:`sql_string_literal` (validated, quoted, quote-doubled); numeric and boolean
values render from their Python types where no expression ambiguity exists; and
the ``CAST(... AS type)`` wrapper still applies the declared Iceberg column types.

MERGE ROUND-TRIP — VERIFIED AGAINST REAL ATHENA
------------------------------------------------------------------------
Recorded because it has been questioned, and because the unit tests here use a
fake client and so cannot answer it. On a dev environment (account 123456789012,
us-east-1), the cold table written exclusively through this adapter holds real
rows::

    SELECT count(*), min(occurred_at), max(occurred_at)
    FROM "s3tablescatalog/<prefix>-dev-cold"."ml2_dev_agents_cost"."cost_facts"
    -- 10 | 2026-08-12T10:00:00Z | 2026-08-13T19:53:16.847461+00:00

An ISO-8601 timestamp carrying both the ``T`` separator and a ``+00:00`` offset
round-trips exactly — because ``occurred_at`` is a ``varchar`` column. See
``_UNBINDABLE_TYPES`` for why it must stay one.

Usage:
    store = AthenaIcebergColdStore(
        database="agents_cost",
        table="cost_facts",
        workgroup="medialake-cold",
        column_types={"tenant_id": "varchar", "fact_id": "varchar", "amount": "decimal(38,12)"},
        key_columns=("tenant_id", "fact_id"),
    )
    store.merge({"tenant_id": "t-1", "fact_id": "abc", "amount": "0.0653"})
"""

from __future__ import annotations

import logging
import random
import re
import time
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "AthenaIcebergColdStore",
    "ColdRecordWriter",
    "ColdStore",
    "ColdStoreError",
    "sql_string_literal",
    "validate_sql_catalog",
    "validate_sql_identifier",
]

# Identifiers are interpolated (SQL cannot parameterise them), so they are held to
# a strict pattern. Anything outside it is rejected rather than escaped.
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")

# The catalog is also interpolated, and it is NOT a plain identifier: S3 Tables is
# addressed as ``s3tablescatalog/{table_bucket_name}``, so a slash and the hyphens
# of a bucket name are legitimate. It still cannot be parameterised, and it now
# arrives from an environment variable, so it gets its own pattern rather than
# being trusted — a catalog of ``x"."y`` would otherwise re-target the whole
# statement at a different table.
_CATALOG = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}(/[A-Za-z0-9][A-Za-z0-9.-]{1,62})?$")

# Column types are also interpolated, inside CAST(? AS <type>). Allowlisted by
# shape so a caller cannot append arbitrary SQL after a type name.
_TYPE = re.compile(
    r"^(boolean|tinyint|smallint|int|integer|bigint|real|double|varchar|string|"
    r"timestamp|date|varbinary|decimal\(\s*\d{1,2}\s*,\s*\d{1,2}\s*\)|"
    r"varchar\(\s*\d{1,5}\s*\)|map\(varchar,\s*varchar\)|array\(varchar\))$",
    re.IGNORECASE,
)

logger = logging.getLogger(__name__)

#: Athena's failure reason when two writers commit to one Iceberg table at once (two tenant
#: erasures, or an erasure and the archiver). The loser fails and a retry succeeds.
_COMMIT_CONFLICT = "ICEBERG_COMMIT_ERROR"
#: Attempts per statement (one try plus retries), and the backoff between them: full jitter
#: over ``min(cap, base * 2**retry)`` seconds. Bounded so the invocation keeps its time.
COMMIT_ATTEMPTS = 10  # four erasures at once exhausted 5 on dev20
COMMIT_BACKOFF_BASE_S = 2.0
COMMIT_BACKOFF_CAP_S = 15.0

_TERMINAL_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})

#: Athena's ``StartQueryExecution`` refuses a ``QueryString`` longer than 262,144
#: characters. Measured in UTF-8 bytes here, which is never shorter, so a statement
#: that fits by this count fits by Athena's.
MAX_STATEMENT_BYTES = 262_144

#: Types the MERGE cannot write, even though the type allowlist above accepts the
#: spelling (it also guards the CREATE TABLE path, where they are legal).
#:
#: Every value is bound as ``CAST(? AS <type>)`` from a string parameter, and
#: Trino's ``CAST(VARCHAR AS TIMESTAMP)`` accepts only ``YYYY-MM-DD HH:MM:SS`` —
#: it rejects both the ``T`` separator and the ``+00:00`` offset that
#: ``datetime.now(UTC).isoformat()`` produces, which is the form every timestamp
#: in this platform carries. A mapping that declared one would deploy fine and
#: then fail every archival MERGE, at TTL-expiry time, on the last remaining copy
#: of the record. No cold mapping declares one today; this keeps it that way.
_UNBINDABLE_TYPES = frozenset({"timestamp", "date"})


class ColdStoreError(RuntimeError):
    """A cold-tier write failed.

    Raised rather than swallowed: the archival sequence must not delete the warm
    copy when the cold copy did not land.
    """


@runtime_checkable
class ColdRecordWriter(Protocol):
    """Somewhere a single record can be durably and idempotently placed.

    Separate from :class:`ColdStore` because that is what the TTL-expiry archivers
    actually depend on: ``shared_utilities.archival`` calls ``merge`` and nothing else.
    Requiring them to satisfy the fuller protocol would make their test fakes implement
    ``merge_batch`` they never call, and a conformance assertion over methods the code
    does not use is a guarantee about nothing.

    Kept minimal so tests can substitute a plain object and so the archival helper
    depends on behaviour rather than on Athena.
    """

    def merge(self, record: dict[str, Any]) -> None:
        """Write ``record``, replacing any existing row with the same natural key."""


@runtime_checkable
class ColdStore(ColdRecordWriter, Protocol):
    """A cold store that can also write a whole batch in one commit.

    What the STREAM writers depend on. The distinction is not cosmetic: they rely on the
    one-commit-per-batch property, not merely on the rows landing, because one commit
    per record is what makes Iceberg accumulate snapshots and conflict under
    concurrency.
    """

    def merge_batch(self, records: list[dict[str, Any]]) -> None:
        """Write many records in ONE commit, replacing rows with matching keys."""


class AthenaIcebergColdStore:
    """``ColdStore`` backed by Athena MERGE against an S3 Tables Iceberg table.

    Args:
        database: Glue/S3 Tables database (namespace) holding the table. One per
            domain — a domain publishes into its own namespace and nothing else.
        table: Target Iceberg table.
        workgroup: Athena workgroup. Carries the result location and any
            encryption/limits configuration, so this class does not.
        column_types: ``{column: athena_type}`` for every column the caller
            writes. Declared by the owning domain, because the schema is domain
            knowledge; validated here.
        key_columns: Columns forming the natural key. The MERGE predicate. Must
            be a subset of ``column_types``, and every one must carry a non-empty
            value on every write — see ``merge``.
        catalog: Athena catalog name. Defaults to the S3 Tables catalog.
        athena_client: Injectable for tests.
        poll_interval_s / timeout_s: Bounded wait for the query to finish. On
            timeout this raises, so the caller retries rather than assuming
            success.
    """

    def __init__(
        self,
        *,
        database: str,
        table: str,
        workgroup: str,
        column_types: dict[str, str],
        key_columns: tuple[str, ...],
        catalog: str = "s3tablescatalog",
        athena_client: Any = None,
        poll_interval_s: float = 1.0,
        timeout_s: float = 120.0,
    ) -> None:
        _validate_identifier(database, "database")
        _validate_identifier(table, "table")
        validate_sql_catalog(catalog)
        if not workgroup:
            raise ValueError("workgroup is required")
        if not column_types:
            raise ValueError("column_types is required — the caller owns its schema")
        for column, type_name in column_types.items():
            _validate_identifier(column, "column")
            normalised = type_name.strip().lower()
            if not _TYPE.match(type_name.strip()):
                raise ValueError(f"unsupported Athena type for {column!r}: {type_name!r}")
            if normalised in _UNBINDABLE_TYPES:
                raise ValueError(
                    f"column {column!r} declares {type_name!r}, which cannot be written "
                    "through a bound parameter: the MERGE binds every value as "
                    f"CAST(? AS {normalised}), and Trino's CAST from VARCHAR rejects "
                    "both the 'T' separator and the '+00:00' offset that "
                    "datetime.isoformat() produces. Declare 'varchar' and store the "
                    "ISO-8601 string (what every cold mapping in this platform does), "
                    "or normalise the value before it reaches this store."
                )
        if not key_columns:
            raise ValueError("key_columns is required — MERGE needs a predicate")
        missing = set(key_columns) - set(column_types)
        if missing:
            raise ValueError(f"key_columns not present in column_types: {sorted(missing)}")

        self._database = database
        self._table = table
        self._workgroup = workgroup
        self._column_types = dict(column_types)
        self._key_columns = tuple(key_columns)
        self._catalog = catalog
        self._client = athena_client
        self._poll_interval_s = poll_interval_s
        self._timeout_s = timeout_s

    # -- public API --------------------------------------------------------

    def merge(self, record: dict[str, Any]) -> None:
        """Idempotently upsert one record on its natural key.

        Only declared columns are written, and only those carrying a real value:
        a column that is absent, ``None`` or empty is OMITTED from the statement
        entirely. Omission gives the right semantics: on INSERT the column is
        NULL, and on UPDATE it keeps its existing value — which for an
        archive-once cold row is what you want, and is far better than the
        alternative of writing the four-character string ``"NULL"`` into a
        varchar column.

        Every key column must be present and non-empty. A NULL or missing value
        in a MERGE predicate matches nothing, so the statement would append a
        fresh row on every redelivery instead of updating in place — and for a
        cost row that is double-counted money. An empty key is therefore a hard
        error rather than a sentinel: a domain that needs a "not applicable" key
        must encode it as a real value (see the pipelines ``row_key``
        discriminator).
        """
        for key in self._key_columns:
            value = record.get(key)
            if value is None or value == "":
                raise ValueError(
                    f"natural key column {key!r} is required and must be non-empty: "
                    "a NULL or empty value in a MERGE predicate matches nothing and "
                    "would append a duplicate row on every redelivery"
                )

        columns = [
            c
            for c in self._column_types
            if c in record and record[c] is not None and record[c] != ""
        ]
        sql = self._build_merge_sql(columns, record)
        self._execute(sql)

    def merge_batch(self, records: list[dict[str, Any]]) -> None:
        """Idempotently upsert MANY records, in as few Iceberg commits as fit.

        One commit when the MERGE fits Athena's statement limit, which a typical
        batch does; a batch that renders past it is split (see
        :meth:`_merge_within_statement_limit`).

        WHY THIS EXISTS
        ---------------
        :meth:`merge` issues one MERGE — and therefore one Iceberg commit and one
        snapshot — per record. That is correct but the wrong granularity for a
        stream: Iceberg degrades under many tiny commits, snapshot management has
        more to expire than it needs to, and concurrent single-row commits are
        what produce the "iceberg commit conflict" this platform has already had
        to handle. One commit per batch removes all three.

        Every record must declare the SAME columns. A batch whose rows disagree
        about which columns are present cannot be expressed as a single VALUES
        list without inventing NULLs for the gaps — and a NULL written into a
        column that the row simply did not measure is exactly the "absent means
        zero" confusion the invocation contract exists to prevent. So a mixed
        batch is a hard error, and the caller groups by column set (which is
        cheap: records of one kind have one shape).

        De-duplication is the caller's job for one reason Athena will not forgive:
        a MERGE whose source contains two rows with the same natural key fails
        outright, because the target row would match twice. At-least-once delivery
        makes that routine, so the batch is de-duplicated here — last occurrence
        wins, since a later delivery of the same key is the fresher state.
        """
        if not records:
            return

        deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
        for record in records:
            for key in self._key_columns:
                value = record.get(key)
                if value is None or value == "":
                    raise ValueError(
                        f"natural key column {key!r} is required and must be non-empty: "
                        "a NULL or empty value in a MERGE predicate matches nothing and "
                        "would append a duplicate row on every redelivery"
                    )
            # Last occurrence wins: a later delivery of the same key is the
            # fresher state, and Athena rejects a MERGE whose source matches a
            # target row twice.
            deduped[tuple(record[k] for k in self._key_columns)] = record

        rows = list(deduped.values())
        columns = [
            c
            for c in self._column_types
            if c in rows[0] and rows[0][c] is not None and rows[0][c] != ""
        ]
        expected = set(columns)
        for row in rows[1:]:
            present = {
                c for c in self._column_types if c in row and row[c] is not None and row[c] != ""
            }
            if present != expected:
                raise ValueError(
                    "every record in a batch must declare the same columns; "
                    f"{sorted(present ^ expected)} differ. Group by column set before "
                    "merging — writing NULL for a column a row did not measure would "
                    "record 'zero' where the truth is 'not measured'."
                )

        self._merge_within_statement_limit(columns, rows)

    def _merge_within_statement_limit(self, columns: list[str], rows: list[dict[str, Any]]) -> None:
        """One MERGE when it fits Athena's statement limit; otherwise halve and recurse.

        A full SQS batch of audit events (1,000 rows with their detail JSON) renders
        well past :data:`MAX_STATEMENT_BYTES`, and Athena rejects the statement before
        running it, so the whole batch failed on every redelivery until it
        dead-lettered. Splitting costs one Iceberg commit per part, which is still a
        handful per batch rather than one per row, and each part is the same
        idempotent MERGE, so a redelivery after a partial write is harmless.
        """
        sql = self._build_batch_merge_sql(columns, rows)
        if len(sql.encode("utf-8")) <= MAX_STATEMENT_BYTES:
            self._execute(sql)
            return
        if len(rows) == 1:
            raise ValueError(
                f"one cold-tier row renders a MERGE of {len(sql.encode('utf-8'))} bytes, "
                f"over Athena's {MAX_STATEMENT_BYTES}-byte statement limit"
            )
        middle = len(rows) // 2
        self._merge_within_statement_limit(columns, rows[:middle])
        self._merge_within_statement_limit(columns, rows[middle:])

    def _build_batch_merge_sql(self, columns: list[str], rows: list[dict[str, Any]]) -> str:
        """MERGE from a multi-row VALUES source.

        Same construction as :meth:`_build_merge_sql` — validated inline literals
        wrapped in ``CAST(... AS <declared type>)``, never ``ExecutionParameters``
        (see :func:`sql_string_literal` for why a ``?`` is not a safety boundary)
        — but the source is ``VALUES (...), (...)`` instead of a one-row SELECT.

        The CASTs go on the FIRST row only. Trino takes the column types of a
        ``VALUES`` list from its first row and requires the rest to be
        assignment-compatible, so repeating the casts on every row is redundant
        text that grows the statement without changing its meaning — and statement
        size is the practical bound on batch size.
        """
        qualified = f'"{self._catalog}"."{self._database}"."{self._table}"'
        quoted = ", ".join(f'"{c}"' for c in columns)

        first, *rest = rows
        values = [
            "("
            + ", ".join(f"CAST({_sql_value(first[c])} AS {self._column_types[c]})" for c in columns)
            + ")"
        ]
        values.extend("(" + ", ".join(_sql_value(row[c]) for c in columns) + ")" for row in rest)

        predicate = " AND ".join(f't."{c}" = s."{c}"' for c in self._key_columns)
        updatable = [c for c in columns if c not in self._key_columns]
        insert_vals = ", ".join(f's."{c}"' for c in columns)

        clauses = [
            f"MERGE INTO {qualified} t",
            f"USING (SELECT * FROM (VALUES {', '.join(values)}) AS v({quoted})) s",
            f"ON {predicate}",
        ]
        if updatable:
            assignments = ", ".join(f'"{c}" = s."{c}"' for c in updatable)
            clauses.append(f"WHEN MATCHED THEN UPDATE SET {assignments}")
        clauses.append(f"WHEN NOT MATCHED THEN INSERT ({quoted}) VALUES ({insert_vals})")
        return "\n".join(clauses)

    def delete_before(self, *, column: str, value: str) -> None:
        """Delete every row whose ``column`` is strictly older than ``value``.

        The retention primitive. Expressed as a predicate rather than a partition
        drop because Athena has no partition-level DDL for Iceberg — but when the
        table is partitioned on this column, Iceberg still prunes to whole
        partitions, so the work is metadata rather than a row-by-row rewrite.

        ``column`` is validated as an identifier and must be a DECLARED column: it
        is interpolated, and SQL cannot parameterise an identifier. ``value`` goes
        through :func:`sql_string_literal`.

        Deliberately NOT expressed through Iceberg table properties. S3 Tables
        fails snapshot management for the ENTIRE table if
        ``history.expire.max-snapshot-age-ms`` or
        ``history.expire.min-snapshots-to-keep`` is set as a table property, so
        retention that looked declarative would silently disable the maintenance
        that reclaims the space it frees.
        """
        if column not in self._column_types:
            raise ValueError(
                f"cannot delete on {column!r}: it is not a declared column, and an "
                "identifier cannot be parameterised so it must be one we know"
            )
        validate_sql_identifier(column, "column")
        qualified = f'"{self._catalog}"."{self._database}"."{self._table}"'
        literal = sql_string_literal(str(value), "retention bound")
        self._execute(f'DELETE FROM {qualified} WHERE "{column}" < {literal}')

    def delete_where(
        self, *, column: str, value: str, keep: tuple[str, tuple[str, ...]] | None = None
    ) -> None:
        """Delete every row whose ``column`` equals ``value`` (a tenant's rows).

        ``keep=(column, values)`` spares the rows whose ``column`` is one of ``values``
        (the audit service keeps a tenant's erasure events as proof of the wipe).

        Same guards as :meth:`delete_before`: every column must be a declared column
        and is validated as an identifier; every value goes through
        :func:`sql_string_literal`. Idempotent: deleting nothing is a no-op.
        """
        names = (column, *((keep[0],) if keep else ()))
        for name in names:
            if name not in self._column_types:
                raise ValueError(
                    f"cannot delete on {name!r}: it is not a declared column, and an "
                    "identifier cannot be parameterised so it must be one we know"
                )
            validate_sql_identifier(name, "column")
        qualified = f'"{self._catalog}"."{self._database}"."{self._table}"'
        literal = sql_string_literal(str(value), "delete value")
        sql = f'DELETE FROM {qualified} WHERE "{column}" = {literal}'
        if keep:
            kept = ", ".join(sql_string_literal(str(v), "kept value") for v in keep[1])
            sql += f' AND "{keep[0]}" NOT IN ({kept})'
        self._execute(sql)

    def select(
        self,
        *,
        columns: tuple[str, ...],
        equals: dict[str, str] | None = None,
        at_least: dict[str, str] | None = None,
        at_most: dict[str, str] | None = None,
        order_by: str | None = None,
        descending: bool = True,
        limit: int = 50,
    ) -> list[dict[str, str | None]]:
        """Read rows back out of the cold table.

        WHY READS LIVE HERE TOO
        ----------------------
        This class already owns the only validated path from a Python value to
        cold-tier SQL: the identifier rule, the type allowlist, and
        :func:`sql_string_literal` with its measured proof that an Athena ``?`` is
        NOT a bound value. A reader built elsewhere would need all three again, and
        the second copy is the one that gets it wrong — so the archive read is a
        method here rather than a new module.

        Every column name is checked against the DECLARED schema, not merely
        against the identifier pattern. A name that is syntactically fine but not a
        column of this table can only be a caller mistake or an injection attempt,
        and both are better refused than passed to Athena.

        Args:
            columns: Columns to project. Must all be declared.
            equals: ``{column: value}`` equality filters, ANDed.
            at_least / at_most: Inclusive range bounds, ANDed. Both take strings
                because every filterable temporal column in this schema is a
                ``varchar`` ISO-8601 value, whose lexicographic order IS its
                chronological order.
            order_by: Column to sort by. Defaults to no ordering, which for an
                archive read is almost never what a caller wants — so callers pass
                it explicitly rather than inheriting a guess.
            descending: Newest-first when ordering by a timestamp column.
            limit: Hard row cap. Bounded because a cold table holds the whole
                history and an unbounded read would try to return it.
        """
        if not columns:
            raise ValueError("select requires at least one column")
        if limit < 1:
            raise ValueError("limit must be at least 1")

        for name in (
            *columns,
            *(equals or {}),
            *(at_least or {}),
            *(at_most or {}),
            *((order_by,) if order_by else ()),
        ):
            if name not in self._column_types:
                raise ValueError(
                    f"{name!r} is not a declared column of "
                    f"{self._database}.{self._table}: identifiers cannot be "
                    "parameterised, so only known columns may be interpolated"
                )
            validate_sql_identifier(name, "column")

        predicates: list[str] = []
        for column, value in (equals or {}).items():
            predicates.append(f'"{column}" = {sql_string_literal(str(value), column)}')
        for column, value in (at_least or {}).items():
            predicates.append(f'"{column}" >= {sql_string_literal(str(value), column)}')
        for column, value in (at_most or {}).items():
            predicates.append(f'"{column}" <= {sql_string_literal(str(value), column)}')

        qualified = f'"{self._catalog}"."{self._database}"."{self._table}"'
        projection = ", ".join(f'"{c}"' for c in columns)
        sql = f"SELECT {projection} FROM {qualified}"  # nosec B608 — validated above
        if predicates:
            sql += " WHERE " + " AND ".join(predicates)
        if order_by:
            sql += f' ORDER BY "{order_by}" {"DESC" if descending else "ASC"}'
        # An integer formatted from an int cannot carry SQL.
        sql += f" LIMIT {int(limit)}"

        return self._select_rows(sql, columns)

    def _select_rows(self, sql: str, columns: tuple[str, ...]) -> list[dict[str, str | None]]:
        client = self._athena()
        try:
            started = client.start_query_execution(QueryString=sql, WorkGroup=self._workgroup)
        except Exception as exc:
            raise ColdStoreError(f"failed to start cold-tier read: {exc}") from exc

        execution_id = started["QueryExecutionId"]
        state, reason = self._wait(client, execution_id)
        if state != "SUCCEEDED":
            raise ColdStoreError(
                f"cold-tier read {execution_id} ended {state}: {reason or 'no reason given'}"
            )

        response = client.get_query_results(QueryExecutionId=execution_id)
        # Row 0 is the header, which Athena always returns for a SELECT.
        rows = response.get("ResultSet", {}).get("Rows", [])[1:]
        out: list[dict[str, str | None]] = []
        for row in rows:
            cells = row.get("Data", [])
            # Zipped against the projection rather than read positionally by index:
            # a shorter Data list (Athena omits trailing nulls in some shapes) would
            # otherwise shift every remaining value into the wrong column.
            out.append(
                {
                    column: (cells[i].get("VarCharValue") if i < len(cells) else None)
                    for i, column in enumerate(columns)
                }
            )
        return out

    # -- internals ---------------------------------------------------------

    def _build_merge_sql(self, columns: list[str], record: dict[str, Any]) -> str:
        """MERGE with every value rendered as a validated inline literal.

        The source is a one-row SELECT of ``CAST(<literal> AS type)`` so Athena
        applies the Iceberg column types rather than inferring varchar for
        everything.

        Values are NOT sent through ``ExecutionParameters``: an Athena ``?`` is
        not a bound value — the parameter text is substituted and EVALUATED as a
        SQL expression (see :func:`sql_string_literal` for the measured proof,
        including a function call that ran). String values therefore go through
        ``sql_string_literal`` (validated, quoted, quote-doubled), and numeric /
        boolean values are rendered from their Python types, where no expression
        ambiguity exists. This is the money-write path; "the current callers
        only write values that don't parse as expressions" is a property of the
        callers, not a mechanism, and it stops being true the first time anyone
        writes a free-text column.
        """
        qualified = f'"{self._catalog}"."{self._database}"."{self._table}"'
        source = ", ".join(
            f'CAST({_sql_value(record[c])} AS {self._column_types[c]}) AS "{c}"' for c in columns
        )
        predicate = " AND ".join(f't."{c}" = s."{c}"' for c in self._key_columns)
        updatable = [c for c in columns if c not in self._key_columns]
        insert_cols = ", ".join(f'"{c}"' for c in columns)
        insert_vals = ", ".join(f's."{c}"' for c in columns)

        clauses = [f"MERGE INTO {qualified} t", f"USING (SELECT {source}) s", f"ON {predicate}"]
        if updatable:
            assignments = ", ".join(f'"{c}" = s."{c}"' for c in updatable)
            clauses.append(f"WHEN MATCHED THEN UPDATE SET {assignments}")
        clauses.append(f"WHEN NOT MATCHED THEN INSERT ({insert_cols}) VALUES ({insert_vals})")
        return "\n".join(clauses)

    def _execute(self, sql: str) -> None:
        """Run one statement; an Iceberg commit conflict is retried with backoff and jitter.

        Each retry logs a WARNING; only the exhausted retries raise (the caller logs the
        ERROR). Every other failure raises at once, as before. A repeated MERGE or DELETE
        is idempotent, so a retry cannot duplicate or lose a row.
        """
        for attempt in range(1, COMMIT_ATTEMPTS + 1):
            try:
                return self._execute_once(sql)
            except ColdStoreError as exc:
                if _COMMIT_CONFLICT not in str(exc) or attempt == COMMIT_ATTEMPTS:
                    raise
                delay = random.uniform(
                    0, min(COMMIT_BACKOFF_CAP_S, COMMIT_BACKOFF_BASE_S * 2 ** (attempt - 1))
                )
                logger.warning(
                    "Iceberg commit conflict; retrying",
                    extra={"attempt": attempt, "max_attempts": COMMIT_ATTEMPTS, "delay_s": delay},
                )
                time.sleep(delay)

    def _execute_once(self, sql: str) -> None:
        client = self._athena()
        try:
            started = client.start_query_execution(
                QueryString=sql,
                WorkGroup=self._workgroup,
            )
        except Exception as exc:
            raise ColdStoreError(f"failed to start cold-tier MERGE: {exc}") from exc

        execution_id = started["QueryExecutionId"]
        state, reason = self._wait(client, execution_id)
        if state != "SUCCEEDED":
            raise ColdStoreError(
                f"cold-tier MERGE {execution_id} ended {state}: {reason or 'no reason given'}"
            )

    def _wait(self, client: Any, execution_id: str) -> tuple[str, str]:
        deadline = time.monotonic() + self._timeout_s
        while True:
            response = client.get_query_execution(QueryExecutionId=execution_id)
            status = response["QueryExecution"]["Status"]
            state = status["State"]
            if state in _TERMINAL_STATES:
                return state, status.get("StateChangeReason", "")
            if time.monotonic() >= deadline:
                # Deliberately not treated as success: the caller must retry, and
                # MERGE makes a duplicate attempt harmless.
                raise ColdStoreError(
                    f"cold-tier MERGE {execution_id} still {state} after {self._timeout_s}s"
                )
            time.sleep(self._poll_interval_s)

    def _athena(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("athena")
        return self._client


def validate_sql_identifier(value: str, kind: str) -> None:
    """Reject anything that is not a plain SQL identifier.

    Public because every Athena caller in the platform interpolates the same three
    identifier positions and must hold them to the same rule. A second copy of
    this pattern elsewhere would be a second chance to get it subtly wrong, in the
    one place where being wrong means a caller can re-target the statement.
    """
    if not value or not _IDENTIFIER.match(value):
        raise ValueError(
            f"invalid {kind} {value!r}: must match {_IDENTIFIER.pattern} "
            "(identifiers cannot be parameterised, so they are validated, not escaped)"
        )


def validate_sql_catalog(value: str) -> None:
    """Reject anything that is not a valid Athena catalog reference.

    Deliberately NOT :func:`validate_sql_identifier`: the S3 Tables catalog is
    addressed as ``s3tablescatalog/{table_bucket_name}``, so a slash and the
    hyphens of a bucket name are legitimate and the identifier rule rejects every
    real federated catalog.
    """
    if not value or not _CATALOG.match(value):
        raise ValueError(
            f"invalid catalog {value!r}: must match {_CATALOG.pattern} "
            "(catalogs cannot be parameterised, so they are validated, not escaped)"
        )


def sql_string_literal(value: str, kind: str = "value", *, allow_backslash: bool = False) -> str:
    """A validated, quoted SQL string literal — for values Athena cannot bind.

    WHY THIS EXISTS, AND WHY IT IS NOT A REGRESSION
    -----------------------------------------------
    Athena's ``ExecutionParameters`` do NOT bind a value; each ``?`` is replaced
    with the parameter TEXT and then evaluated as a SQL expression. Measured
    against real Athena (account 123456789012, workgroup ``<prefix>-dev-cost-analytics``)
    with ``SELECT CAST(? AS VARCHAR)``::

        parameter "2026-07-15"   -> "2004"     # evaluated as 2026 - 7 - 15
        parameter "'2026-07-15'" -> "2026-07-15"
        parameter "1+1"          -> "2"
        parameter "upper('ab')"  -> "AB"        # a FUNCTION CALL ran
        parameter "(SELECT 1)"   -> rejected, but only in the logical planner

    So an unquoted ``YYYY-MM-DD`` window bound silently became the integer 2004,
    which made ``occurred_at >= '2004'`` true for every row and
    ``occurred_at < '2004'`` false for every row. The cross-domain cost read
    therefore returned zero rows for every window and reported ``$0`` with a 200 —
    "nothing was spent" rather than an error. The behaviour is value-dependent:
    a value that cannot parse as an expression (an ISO timestamp carrying ``T``
    and ``+00:00``) is left as a string, which is why the cold-tier MERGE was
    unaffected and the defect stayed hidden.

    A ``?`` is therefore not a safety boundary either, so a value that reaches SQL
    must be validated the same way identifiers already are, then quoted. Quoting
    alone is not enough and validation alone is not enough: both apply here.

    Rejects control characters and backslashes outright rather than escaping them,
    and doubles single quotes — the only escape Trino string literals define.

    ``allow_backslash`` is for values the cold-tier MERGE WRITES (``_sql_value``),
    where a backslash is data: any JSON text with a quote, a newline or a
    non-ASCII character carries one (``json.dumps`` writes ``\\u2014`` for an em
    dash). Refusing it there failed the audit archiver's whole batch for one
    asset title with an em dash. It is safe because a Trino string literal has no
    backslash escape (only ``''``; only a ``U&'...'`` literal, never emitted here,
    gives ``\\`` a meaning), so a backslash cannot end the literal. Filter values
    in a read keep the refusal.
    """
    if "\x00" in value or any(ord(c) < 0x20 for c in value):
        raise ValueError(f"invalid {kind}: control characters are not allowed")
    if "\\" in value and not allow_backslash:
        # Trino treats a backslash literally, but a value carrying one is never
        # legitimate here and accepting it invites engine-specific surprises.
        raise ValueError(f"invalid {kind}: backslashes are not allowed")
    return "'" + value.replace("'", "''") + "'"


def _validate_identifier(value: str, kind: str) -> None:
    validate_sql_identifier(value, kind)


def _sql_value(value: Any) -> str:
    """Render a value as a safe inline SQL fragment for the cold-tier MERGE.

    Replaces the old ``_as_parameter`` / ``ExecutionParameters`` path: an Athena
    ``?`` is NOT a bound value — the parameter text is substituted and evaluated
    as a SQL expression (see :func:`sql_string_literal`), so "parameterising"
    was never a safety boundary. Rendering rules:

    * ``bool`` → bare ``true`` / ``false``;
    * ``Decimal`` → plain (non-scientific) notation at full precision.
      ``str(Decimal("1E-12"))`` is ``"1E-12"``, which Trino rejects in a
      varchar→decimal cast, and a per-token cost is routinely that small —
      ``format(..., "f")`` keeps the cheap-invocation write alive;
    * ``int`` → decimal digits;
    * ``float`` → ``repr`` (floats should not reach money, but a caller may
      pass one for a non-monetary column);
    * everything else → ``str()`` then :func:`sql_string_literal` — validated
      (no control characters; a backslash is written as data, since stored JSON
      text carries one for every quote, newline or non-ASCII character), quoted,
      quotes doubled. The
      surrounding ``CAST(... AS type)`` still applies the real Iceberg type.

    ``None`` and empty are NOT handled here, deliberately: the column is
    omitted from the statement instead (see ``merge``), which yields NULL on
    INSERT and keeps the existing value on UPDATE.
    """
    if value is None or value == "":
        raise ValueError(
            "empty and null values must be omitted from the MERGE, not rendered: "
            "omission yields SQL NULL on insert and preserves the column on update"
        )
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"non-finite Decimal is not a valid cold-tier value: {value}")
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        # Same stance as Decimal above: repr(nan)/repr(inf) are not SQL
        # literals — they'd parse as bare identifiers — so refuse them here
        # with the real cause rather than letting Athena produce a confusing
        # resolution error (or worse, resolve them as column references).
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"non-finite float is not a valid cold-tier value: {value}")
        return repr(value)
    return sql_string_literal(str(value), allow_backslash=True)

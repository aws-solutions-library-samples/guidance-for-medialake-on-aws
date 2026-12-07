"""The conformed cross-domain invocation view.

WHY A VIEW AND NOT A TABLE
-------------------------
``shared_utilities/cost.py`` states the platform rule this follows: facts from
different domains are merged downstream *by querying each domain's published export*,
never by reading another domain's operational store. A cross-domain TABLE would need a
writer, and that writer would be a second recorder of records that already exist —
producing two rows per invocation that can disagree about its status, which is the exact
drift the conformed contract exists to prevent.

A view has no writer, cannot drift from its sources, and costs nothing to keep.

WHY A PLAIN VIEW AND NOT A MATERIALIZED ONE
-------------------------------------------
An Iceberg materialized view has to be created from Spark (Glue 5.1+ / EMR 7.12+), and
this repo has no Spark anywhere — the same reason the cold writer is a batched Athena
MERGE rather than a Glue job. Introducing a Spark runtime to precompute a join over a
low-volume dataset would be the most expensive part of the whole design, and the owner's
constraint is explicit: volume is not high, optimise for simplicity.

If scan cost ever justifies materialising this, the view definition here is what would
be materialised, unchanged.

WHY PLAYBACK AND NODES APPEAR HERE RATHER THAN AS EXPORTS
---------------------------------------------------------
They are already exported. The pipelines ``executions`` table distinguishes rows by
``row_key``: ``EXEC#`` is the parent execution (Playback), ``STEP#{name}#{n}`` is one
step (a node). The Nodes domain itself stores only node DEFINITIONS — a node does not
run on its own, it runs as a step inside an execution — so there is nothing there to
project. Naming those columns conformally at query time is what "re-shaping Playback
onto the conformed contract" means in practice.

WHY THIS IS A QUERY AND NOT A VIEW
----------------------------------
This was designed as an Athena view. Athena will not allow one. Measured against
`<dev-account>`:

    CREATE VIEW statements are not yet supported for Cross-Account Glue DataCatalogs

because every source namespace lives under the FEDERATED S3 Tables catalog. The
constraint is specifically the federated REFERENCE, not the target database and not the
query — all three confirmed by running them:

* a trivial view in an ordinary Glue database SUCCEEDS;
* the full four-branch union runs fine as a plain ``SELECT``;
* the view fails whether the target is ``awsdatacatalog`` or the S3 Tables catalog
  itself, so there is no placement that avoids it.

Three-part names like ``"s3tablescatalog/{bucket}"."{ns}"."{table}"`` DO work in a
``FROM`` clause — that was the risk flagged here before, and it is not the real one.

So this builder emits the bare ``SELECT``, and the infrastructure publishes it as an
Athena NAMED QUERY: one canonical, versioned definition that appears in the workgroup's
saved queries and materialises nothing. The same conclusion ``cost_analytics.py`` reached
for cost facts, and for the same reason — this module should have started there.

What it gives up is being addressable as ``FROM conformed.invocations`` by a BI tool,
which is a real loss in ergonomics and the reason to revisit if Athena lifts the
restriction. A CTAS table refreshed on a schedule was rejected for the reason a second
writer is rejected everywhere else in this design: it is a second record of facts that
already exist, and it can disagree with them.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "CONFORMED_COLUMNS",
    "CONFORMED_QUERY_NAME",
    "ConformedSource",
    "build_conformed_query_sql",
    "executions_source",
    "invocations_source",
]

#: The view's name inside the cold catalog.
CONFORMED_QUERY_NAME = "invocations_conformed"

#: The columns every branch of the union must produce, in order.
#:
#: Order matters and is asserted: a UNION ALL matches by POSITION, not by name, so two
#: branches listing the same columns differently would silently swap values between them
#: — a status ending up in ``scope_id`` reads as a corrupt export rather than a bad view.
CONFORMED_COLUMNS: tuple[str, ...] = (
    "tenant_id",
    "domain",
    "invocation_id",
    "started_date",
    "scope_id",
    "status",
    "source_service",
    "correlation_id",
    "started_at",
    "completed_at",
    "duration_ms",
    "error_code",
    "error_message",
    "usage",
    "cost",
)

#: Step Functions' vocabulary mapped onto the conformed statuses.
#:
#: ``TIMED_OUT`` and ``ABORTED`` collapse into FAILED and CANCELLED rather than becoming
#: conformed statuses only one surface emits — every cross-domain reader would otherwise
#: have to learn a vocabulary specific to pipelines. The original is preserved in the
#: ``error_code`` column for a failure, so nothing is lost.
_EXECUTION_STATUS_MAP: tuple[tuple[str, str], ...] = (
    ("SUCCEEDED", "SUCCEEDED"),
    ("COMPLETED", "SUCCEEDED"),
    ("FAILED", "FAILED"),
    ("TIMED_OUT", "FAILED"),
    ("ABORTED", "CANCELLED"),
    ("CANCELLED", "CANCELLED"),
    ("RUNNING", "IN_PROGRESS"),
)


@dataclass(frozen=True)
class ConformedSource:
    """One branch of the union: a fully qualified table and its column expressions."""

    #: Fully qualified as ``"catalog"."database"."table"``.
    qualified_table: str
    #: ``{conformed_column: sql_expression}``. Every key in
    #: :data:`CONFORMED_COLUMNS` must be present, so a source cannot omit one and
    #: silently shift every column after it.
    expressions: dict[str, str]
    #: Optional ``WHERE`` predicate, used where one table feeds two domains.
    where: str = ""

    def __post_init__(self) -> None:
        missing = [column for column in CONFORMED_COLUMNS if column not in self.expressions]
        if missing:
            raise ValueError(
                f"source {self.qualified_table} is missing conformed columns {missing}; "
                "a UNION ALL matches by position, so an omitted column shifts every "
                "value after it into the wrong field"
            )
        extra = sorted(set(self.expressions) - set(CONFORMED_COLUMNS))
        if extra:
            raise ValueError(
                f"source {self.qualified_table} declares unknown columns {extra}; "
                "the union's shape is fixed by CONFORMED_COLUMNS"
            )


def _qualified(catalog: str, database: str, table: str) -> str:
    return f'"{catalog}"."{database}"."{table}"'


def invocations_source(*, catalog: str, database: str, table: str, domain: str) -> ConformedSource:
    """A branch over a domain's native invocations export.

    These tables are already written from the conformed contract, so every column is a
    straight pass-through. ``domain`` is asserted as a literal rather than read from the
    column so a mis-tagged row cannot make one domain's invocations appear as another's.
    """
    return ConformedSource(
        qualified_table=_qualified(catalog, database, table),
        expressions={
            "tenant_id": "tenant_id",
            # Literal, not the stored column: this branch reads ONE domain's table, so
            # the domain is a property of where the row came from. Trusting the column
            # would let a projector bug relabel rows across the whole view.
            "domain": f"'{domain}'",
            "invocation_id": "invocation_id",
            "started_date": "started_date",
            "scope_id": "scope_id",
            "status": "status",
            "source_service": "source_service",
            "correlation_id": "correlation_id",
            "started_at": "started_at",
            "completed_at": "completed_at",
            "duration_ms": "duration_ms",
            "error_code": "error_code",
            "error_message": "error_message",
            "usage": "usage",
            "cost": "cost",
        },
    )


def _status_case(column: str) -> str:
    """A CASE mapping one vocabulary onto the conformed statuses.

    Anything unrecognised becomes ``IN_PROGRESS`` rather than being dropped or passed
    through. Passing it through would put a value in the status column that no reader's
    filter matches, so the row would be invisible to every status query while still
    counting in totals — the worst of both. Treating it as not-yet-terminal is the
    honest reading of "we do not know that this finished".
    """
    whens = " ".join(f"WHEN '{source}' THEN '{target}'" for source, target in _EXECUTION_STATUS_MAP)
    return f"CASE upper({column}) {whens} ELSE 'IN_PROGRESS' END"


def executions_source(
    *, catalog: str, database: str, table: str, domain: str, step_rows: bool
) -> ConformedSource:
    """A branch over the pipelines executions export.

    One table feeds two conformed domains, split on ``row_key``:

    * ``step_rows=False`` → the ``EXEC#`` parent rows, which are **playback**.
    * ``step_rows=True``  → the ``STEP#...`` rows, which are **nodes**.

    The split is on ``row_key`` and not on ``step_name`` because a record carrying an
    explicit ``step_name: None`` once made a parent row look like a step row; the
    pipelines module documents that bug and settled on ``row_key`` as the single rule.
    """
    if step_rows:
        # Unique across the whole view: the execution id alone repeats for every step,
        # and the conformed natural key is (tenant, domain, invocation_id). Two steps
        # sharing an id would collapse into one row in any grouped query.
        invocation_id = "execution_id || '#' || row_key"
        # The node is what ran. The pipeline is attribution, not identity.
        scope_id = "step_name"
        where = "row_key <> 'EXEC#'"
    else:
        invocation_id = "execution_id"
        scope_id = "pipeline_id"
        where = "row_key = 'EXEC#'"

    return ConformedSource(
        qualified_table=_qualified(catalog, database, table),
        where=where,
        expressions={
            "tenant_id": "tenant_id",
            "domain": f"'{domain}'",
            "invocation_id": invocation_id,
            # Derived, because this table has no partition column of its own. substr on
            # a millisecond ISO-8601 timestamp is a date prefix, and lexicographic order
            # is chronological order — the same property the retention DELETE relies on.
            "started_date": "substr(start_time, 1, 10)",
            "scope_id": scope_id,
            "status": _status_case("status"),
            "source_service": "'pipelines'",
            # Executions carry no correlation id. Emitted as empty rather than NULL so
            # the column's meaning matches the native exports, where the contract
            # guarantees a string.
            "correlation_id": "''",
            "started_at": "start_time",
            "completed_at": "end_time",
            "duration_ms": "duration_ms",
            # The original Step Functions status, kept for a failure so collapsing
            # TIMED_OUT into FAILED loses nothing.
            "error_code": (
                "CASE WHEN upper(status) IN ('FAILED', 'TIMED_OUT') THEN upper(status) ELSE '' END"
            ),
            "error_message": "error_message",
            # Executions measure no usage and carry no cost of their own — pipeline cost
            # is published by the domains the steps invoke. Emitted as NULL rather than
            # an empty object, because absent is not empty: '{}' would read as "measured
            # nothing", which is a different claim.
            "usage": "CAST(NULL AS varchar)",
            "cost": "CAST(NULL AS varchar)",
        },
    )


def build_conformed_query_sql(sources: list[ConformedSource]) -> str:
    """Render the conformed cross-domain union as a bare ``SELECT``.

    No ``CREATE VIEW`` wrapper: Athena refuses a view whose definition references the
    federated S3 Tables catalog, whatever database the view is targeted at. See the module
    docstring for the measured error. The infrastructure publishes this text as an Athena
    named query instead.

    Fully qualified sources, always. A query resolved against whatever database the session
    happens to be in reads different data depending on who runs it — and a SAVED query is
    precisely the thing that gets run by someone who did not write it.

    Every branch names its columns explicitly and in the same order. Athena would accept
    branches whose column lists merely have matching arity, and would then align them by
    position: one source listing ``status`` before ``scope_id`` would put statuses in the
    scope column with no error at all.

    ``UNION ALL``, never ``UNION``: plain ``UNION`` deduplicates on the whole row, which
    would silently merge two genuinely distinct invocations that happen to agree on every
    projected column.
    """
    if not sources:
        raise ValueError(
            "a conformed query with no source is not a query: it would return zero rows "
            "and read as 'nothing ran'"
        )

    branches = []
    for source in sources:
        projection = ",\n        ".join(
            f"{source.expressions[column]} AS {column}" for column in CONFORMED_COLUMNS
        )
        branch = f"    SELECT\n        {projection}\n    FROM {source.qualified_table}"
        if source.where:
            branch += f"\n    WHERE {source.where}"
        branches.append(branch)

    return "\n    UNION ALL\n".join(branches)

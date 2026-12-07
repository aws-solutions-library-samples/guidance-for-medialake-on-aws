"""Published cold-tier schema for pipeline executions — the single declaration.

Same discipline and the same reason as ``agents/infra/cold_mappings.py``: the
archiver Lambda that MERGEs rows in and the CDK construct that CREATES the
Iceberg table must agree exactly, and a drift between them surfaces at TTL-expiry
time on the last remaining copy of an execution record rather than at deploy time.

This module imports nothing, so ``infra/constants`` can load it by file path at
synth time.

WHY EXECUTIONS ARE A SEPARATE TABLE FROM COST FACTS
---------------------------------------------------
An execution is not a cost fact. Sharing one table would force a union schema
that is mostly nulls for both, and would make the conformed cost views read rows
they must then filter out — a filter that, if forgotten anywhere, quietly counts
executions as money.
"""

from __future__ import annotations

__all__ = [
    "EXECUTIONS_COLUMN_TYPES",
    "EXECUTIONS_KEY_COLUMNS",
    "EXECUTIONS_TABLE",
    "execution_row_key",
    "is_step_row",
    "step_name_of",
]

#: Table name inside the pipelines cold namespace.
EXECUTIONS_TABLE = "executions"

#: Discriminator for the parent execution row. A literal rather than an empty
#: value because the key must be non-empty (see ``EXECUTIONS_KEY_COLUMNS``), and
#: it carries a ``#`` so it cannot collide with a step row's ``STEP#{name}#{n}``
#: no matter what a step is named.
EXECUTION_ROW_KEY = "EXEC#"


def execution_row_key(*, row_type: str = "", step_name: str = "", attempt: int | str = 0) -> str:
    """Which row within an execution this is — ``EXEC#`` or ``STEP#{name}#{n}``.

    One derived, always-non-empty column instead of a pair of ``step_name`` /
    ``epoch`` key columns that are empty on a parent row. That pair was the
    original design and it cannot work: Athena's ``ExecutionParameters`` rejects
    a zero-length value ("valid min length: 1"), so a parent execution row could
    never be written at all, and there is no empty-string sentinel that would
    make it writable.

    Collapsing them also states the identity honestly — "which row of this
    execution" is one fact, not two — while ``step_name`` and ``attempt`` remain
    ordinary columns so queries can still filter and group on them.
    """
    if row_type == "STEP_EXECUTION" or step_name:
        return f"STEP#{step_name}#{attempt}"
    return EXECUTION_ROW_KEY


def step_name_of(item: dict[str, object]) -> str:
    """The step name a record carries, normalised — absent or null becomes ``""``.

    Exists because ``str(item.get("step_name", ""))`` does NOT do this: a record
    carrying an explicit ``step_name: None`` returns ``None`` from ``get`` (the
    default only applies to a MISSING key), and ``str(None)`` is the truthy string
    ``"None"``. That made a parent execution row look like a step row.
    """
    return str(item.get("step_name") or "")


def is_step_row(item: dict[str, object]) -> bool:
    """Whether this record is a step row rather than the parent execution row.

    Defined as "its row key is not the parent's", so there is exactly ONE rule and
    it lives in :func:`execution_row_key`. It was previously decided in two
    places with two spellings — here via ``type``/``step_name`` and again in the
    archiver's ``cold_row`` — and they disagreed for a record with an explicit
    ``step_name: None``: the key became ``STEP#None#0`` while ``cold_row`` treated
    the same record as a parent. The parent's real ``EXEC#`` row was then never
    written, so the execution simply had no row in the cold tier.
    """
    return (
        execution_row_key(
            row_type=str(item.get("type") or ""),
            step_name=step_name_of(item),
        )
        != EXECUTION_ROW_KEY
    )


#: The published cold schema for an execution or step row.
EXECUTIONS_COLUMN_TYPES: dict[str, str] = {
    "tenant_id": "varchar",
    "execution_id": "varchar",
    # Identity of the row WITHIN the execution: "EXEC#" or "STEP#{name}#{n}".
    "row_key": "varchar",
    # Kept as ordinary columns so a query can still filter and group on them.
    "step_name": "varchar",
    "epoch": "varchar",
    "type": "varchar",
    "pipeline_id": "varchar",
    "pipeline_name": "varchar",
    "status": "varchar",
    "start_time": "varchar",
    "end_time": "varchar",
    "duration_ms": "bigint",
    "error_message": "varchar",
    "expected_step_count": "bigint",
    "asset_id": "varchar",
    "trigger_type": "varchar",
}

#: ``(tenant_id, execution_id, row_key)``.
#:
#: ``row_key`` rather than a ``(step_name, epoch)`` pair, because those are empty
#: on a parent execution row and Athena cannot bind an empty parameter — a
#: parent row was literally unwritable under the original key. The derived
#: discriminator is always non-empty, so the MERGE predicate is always valid, and
#: a step row can never collide with its parent.
EXECUTIONS_KEY_COLUMNS: tuple[str, ...] = ("tenant_id", "execution_id", "row_key")

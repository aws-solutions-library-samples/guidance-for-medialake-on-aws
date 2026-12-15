"""Production cold-tier fetcher for ``GET /pipelines/executions/{id}``.

``get_execution`` falls back to a cold read when the hot ``EXEC#`` row has
expired. The read gateway (``infra.cold_read``) takes a ``ColdFetcher``; this is
the one that talks to the same Iceberg table the execution archiver writes
(``workers/execution_archiver``), through the shared adapter's validated
``select`` path. Until this module existed the import in ``get_execution`` failed,
was swallowed as "cold store not wired", and every archived run answered 404.

The ``location`` handed in is the cold-pointer's ``cold_location``: the archiver's
natural key ``{tenant_id, execution_id, row_key}``.
"""

from __future__ import annotations

import os
from typing import Any

from infra.cold_mappings import (
    EXECUTION_ROW_KEY,
    EXECUTIONS_COLUMN_TYPES,
    EXECUTIONS_KEY_COLUMNS,
    EXECUTIONS_TABLE,
)

from shared_utilities.cold_store import AthenaIcebergColdStore

#: Columns read back. All of them: the cold schema is small.
_COLUMNS: tuple[str, ...] = tuple(EXECUTIONS_COLUMN_TYPES)

#: Hard cap on rows read for one execution (its parent row + every step attempt).
#: shortcut: an execution with more step rows than this is returned truncated and
#: signalled partial via ``expected_step_count``; page by ``row_key`` if that bites.
_MAX_ROWS = 1000

#: Athena + S3 Tables is seconds per query; the API Lambda is bounded at 35s and
#: API Gateway at 29s, and a read makes two queries.
_QUERY_TIMEOUT_S = 10.0


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _clean(row: dict[str, Any]) -> dict[str, Any]:
    """Drop null columns so the shape matches a hot row (absent, not ``None``)."""
    return {k: v for k, v in row.items() if v is not None}


def execution_item_from_cold(row: dict[str, str | None]) -> dict[str, Any]:
    """Cold parent row -> the attribute names a hot ``EXEC#`` item carries.

    The cold table names two fields differently from the hot item
    (``duration_ms`` vs ``duration_seconds``, ``trigger_type`` vs
    ``trigger_source``); mapped here so the route can build the same
    ``Execution`` model for both tiers.
    """
    item = _clean(dict(row))
    ms = _int_or_none(item.pop("duration_ms", None))
    if ms is not None:
        item["duration_seconds"] = ms // 1000
    trigger = item.pop("trigger_type", None)
    if trigger is not None:
        item["trigger_source"] = trigger
    expected = _int_or_none(item.pop("expected_step_count", None))
    if expected is not None:
        item["expected_step_count"] = expected
    return item


def step_item_from_cold(row: dict[str, str | None]) -> dict[str, Any]:
    item = _clean(dict(row))
    ms = _int_or_none(item.pop("duration_ms", None))
    if ms is not None:
        item["duration_ms"] = ms
    epoch = _int_or_none(item.get("epoch"))
    if epoch is not None:
        item["epoch"] = epoch
    return item


class ColdExecutionFetcher:
    """``infra.cold_read.ColdFetcher`` over the archiver's Iceberg table."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def _rows(self, location: dict[str, Any]) -> list[dict[str, str | None]]:
        tenant_id = str(location.get("tenant_id") or "")
        execution_id = str(location.get("execution_id") or "")
        if not tenant_id or not execution_id:
            # Never query without both: an unscoped read would cross tenants.
            return []
        return self._store.select(
            columns=_COLUMNS,
            equals={"tenant_id": tenant_id, "execution_id": execution_id},
            limit=_MAX_ROWS,
        )

    def fetch_execution(self, location: dict[str, Any]) -> dict[str, Any] | None:
        for row in self._rows(location):
            if row.get("row_key") == EXECUTION_ROW_KEY:
                return execution_item_from_cold(row)
        return None

    def fetch_steps(self, location: dict[str, Any]) -> list[dict[str, Any]]:
        steps = [
            step_item_from_cold(row)
            for row in self._rows(location)
            if row.get("row_key") != EXECUTION_ROW_KEY
        ]
        steps.sort(key=lambda s: (str(s.get("start_time", "")), str(s.get("row_key", ""))))
        return steps


def get_cold_fetcher() -> ColdExecutionFetcher:
    """Build the fetcher from the Lambda environment.

    Raises when the cold tier is not configured (no workgroup); the route treats
    that as a miss. Also raises without COLD_CATALOG: the bare ``s3tablescatalog``
    names no table bucket, so a silent default would fail every query.
    """
    catalog = os.environ.get("COLD_CATALOG", "")
    if not catalog:
        raise ValueError("COLD_CATALOG is not set (expected s3tablescatalog/<table-bucket>)")
    store = AthenaIcebergColdStore(
        database=os.environ.get("COLD_NAMESPACE", "pipeline_executions"),
        table=os.environ.get("COLD_TABLE", EXECUTIONS_TABLE),
        workgroup=os.environ.get("COLD_WORKGROUP", ""),
        column_types=EXECUTIONS_COLUMN_TYPES,
        key_columns=EXECUTIONS_KEY_COLUMNS,
        catalog=catalog,
        timeout_s=_QUERY_TIMEOUT_S,
    )
    return ColdExecutionFetcher(store)

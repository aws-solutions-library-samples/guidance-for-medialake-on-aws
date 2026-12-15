"""Rebuild the collections and items indexes from the table (operator tool).

The logic behind ``scripts/reindex-collections.py``. It lives in ``scripts/`` and not in the
Collections package because it reads the table with a ``Scan``, which no code that ships in a
Lambda may do (``tests/collections/test_table_helpers.py`` and
``tests/guardrails/test_no_unscoped_tenant_scan.py`` enforce that). It never runs inside a
Lambda. The row-to-document mapping is the package's own ``domain.index_documents``, the same
functions the stream indexer uses, so a document does not depend on which of the two wrote it.

**How it reads.** The table's partition key is ``TENANT#{tenantId}#COLLECTION#{id}``, and
a ``Query`` needs the whole partition key, so no ``Query`` can list a tenant's rows by
prefix. The tool reads the table in key-hash order with a paged ``Scan`` (``Limit`` rows
per call, no ``FilterExpression``) and keeps the rows whose partition key starts with a
listed tenant's prefix. Because the filter runs here, a page is never empty for the
reader: the checkpoint advances by the page's ``LastEvaluatedKey`` even when no row of a
listed tenant was on it, so a small tenant cannot make the read restart from the head or
stall. Cost is one pass over the table, whatever the number of tenants listed.

**Resume.** After each written page the tool stores ``LastEvaluatedKey`` in the
checkpoint file. A run started with the same file continues from there. A finished run
stores ``done`` and a later run with that file does nothing; delete the file to start over.

**Idempotent and safe beside the live indexer.** Writes carry the same external versions
as the stream indexer's, so a row the indexer already wrote with a newer version is not
overwritten, and running the tool twice changes nothing. Tombstones are not recreated:
rows deleted from the table are not read, and documents of rows deleted before the run are
left to the indexer's REMOVE records (or to a new index name for a breaking change).

An item document copies the collection's ``path``. The scan can meet an item before its
core row, so the path comes from the core row read by key (``GetItem``) and is cached.
"""

from __future__ import annotations

import json
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from aws_lambda_powertools import Logger
from domain.index_documents import (
    CORE_SORT_KEY,
    ITEM_SK_PREFIX,
    Operation,
    UnprocessableRow,
    collection_document,
    item_document,
    parse_key,
    plain_row,
    tenant_of_partition,
    upsert_operation,
)
from infra.index_writer import IndexWriter

logger = Logger(child=True)

DEFAULT_PAGE_SIZE = 100
_PATH_CACHE_SIZE = 5000
_WRITE_ATTEMPTS = 4


class ReindexError(RuntimeError):
    """A page could not be written after its retries. The checkpoint stays on the page."""


@dataclass
class Checkpoint:
    """Resume state, stored as JSON."""

    last_key: dict[str, Any] | None = None
    done: bool = False
    pages: int = 0
    collections: int = 0
    items: int = 0
    orphans: int = 0
    skipped: int = 0
    tenants: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | None) -> Checkpoint:
        if path is None or not path.exists():
            return cls()
        return cls(**json.loads(path.read_text()))

    def save(self, path: Path | None) -> None:
        if path is None:
            return
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(asdict(self), sort_keys=True))
        tmp.replace(path)


class _PathCache:
    """Bounded cache of collection paths; a miss reads the core row by key."""

    def __init__(self, dynamodb: Any, table: str) -> None:
        self._dynamodb = dynamodb
        self._table = table
        self._paths: OrderedDict[tuple[str, str], list[str] | None] = OrderedDict()

    def put(self, tenant_id: str, collection_id: str, path: list[str]) -> None:
        self._remember((tenant_id, collection_id), path)

    def get(self, tenant_id: str, collection_id: str, partition_key: str) -> list[str] | None:
        cache_key = (tenant_id, collection_id)
        if cache_key in self._paths:
            self._paths.move_to_end(cache_key)
            return self._paths[cache_key]
        response = self._dynamodb.get_item(
            TableName=self._table,
            Key={"PK": {"S": partition_key}, "SK": {"S": CORE_SORT_KEY}},
            ConsistentRead=True,
        )
        image = response.get("Item")
        path = list(plain_row(image).get("path") or []) if image else None
        self._remember(cache_key, path)
        return path

    def _remember(self, key: tuple[str, str], path: list[str] | None) -> None:
        self._paths[key] = path
        self._paths.move_to_end(key)
        while len(self._paths) > _PATH_CACHE_SIZE:
            self._paths.popitem(last=False)


def reindex(
    dynamodb: Any,
    writer: IndexWriter,
    *,
    table: str,
    tenants: Iterable[str],
    checkpoint_path: Path | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    sleep: Callable[[float], None] = time.sleep,
    on_page: Callable[[Checkpoint], None] | None = None,
) -> Checkpoint:
    """Rebuild both indexes for ``tenants``. Returns the final checkpoint."""
    wanted = sorted(set(tenants))
    if not wanted:
        raise ValueError("at least one tenant is required")
    state = Checkpoint.load(checkpoint_path)
    if state.tenants and state.tenants != wanted:
        raise ValueError("the checkpoint belongs to a run with a different tenant list")
    state.tenants = wanted
    if state.done:
        return state

    wanted_set = set(wanted)
    paths = _PathCache(dynamodb, table)
    while True:
        kwargs: dict[str, Any] = {"TableName": table, "Limit": page_size}
        if state.last_key:
            kwargs["ExclusiveStartKey"] = state.last_key
        page = dynamodb.scan(**kwargs)

        operations = _page_operations(page.get("Items") or [], wanted_set, paths, state)
        _write_with_retries(writer, operations, sleep)
        state.collections += sum(1 for op in operations if op.index_kind == "collections")
        state.items += sum(1 for op in operations if op.index_kind == "items")

        state.pages += 1
        state.last_key = page.get("LastEvaluatedKey")
        state.done = state.last_key is None
        state.save(checkpoint_path)
        if on_page is not None:
            on_page(state)
        if state.done:
            return state


def _page_operations(
    items: list[dict[str, Any]], wanted: set[str], paths: _PathCache, state: Checkpoint
) -> list[Operation]:
    rows = [plain_row(item) for item in items]
    selected = [
        row
        for row in rows
        if isinstance(row.get("PK"), str)
        and tenant_of_partition(row["PK"]) in wanted
        and isinstance(row.get("SK"), str)
        and (row["SK"] == CORE_SORT_KEY or row["SK"].startswith(ITEM_SK_PREFIX))
    ]
    state.skipped += len(rows) - len(selected)

    # Core rows first, so the items of the same page find their path in the cache.
    operations: list[Operation] = []
    for row in selected:
        if row["SK"] != CORE_SORT_KEY:
            continue
        try:
            key, doc, version = collection_document(row)
        except UnprocessableRow:
            logger.exception("Row skipped", extra={"pk": row.get("PK")})
            state.skipped += 1
            continue
        paths.put(key.tenant_id, key.collection_id, doc["path"])
        operations.append(upsert_operation(key, doc, version))
    for row in selected:
        if row["SK"] == CORE_SORT_KEY:
            continue
        try:
            key = parse_key(row)
            path = paths.get(key.tenant_id, key.collection_id, row["PK"])
            if path is None:
                state.orphans += 1
                continue
            key, doc, version = item_document(row, path)
        except UnprocessableRow:
            logger.exception("Row skipped", extra={"pk": row.get("PK")})
            state.skipped += 1
            continue
        operations.append(upsert_operation(key, doc, version))
    return operations


def _write_with_retries(
    writer: IndexWriter, operations: list[Operation], sleep: Callable[[float], None]
) -> None:
    pending = operations
    for attempt in range(_WRITE_ATTEMPTS):
        if not pending:
            return
        result = writer.bulk(pending)
        pending = [pending[i] for i in sorted(result.failed)]
        if pending and attempt < _WRITE_ATTEMPTS - 1:
            sleep(2.0**attempt)
    if pending:
        raise ReindexError(f"{len(pending)} documents failed after {_WRITE_ATTEMPTS} attempts")

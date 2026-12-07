"""The adapters the reconciler runs on: family, OpenSearch, rows, token bucket, catalog.

One worker package serves the three families; each function is deployed once per family
with ``CONTENT_INDEX_FAMILY`` set, so the family is wiring rather than a literal here. The
rows and the ``PUT _mapping`` token bucket live in the indexes service's table
(``CONFIG_TABLE_NAME``), under ``CONTENTINDEX#{family}`` and the bucket's own partition.

Every adapter is built lazily and cached on the module, so importing the handler opens no
connection and a warm container keeps one client of each.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from infra.content_index_baselines import index_body

from shared_utilities.content_index_store import DynamoContentIndexStore
from shared_utilities.content_indexes import DocumentKind
from shared_utilities.content_mapping import Family
from shared_utilities.mapping_tokens import MappingTokenBucket
from shared_utilities.schema_client import SchemaClient
from shared_utilities.tenant_index import CatalogRead

try:  # Lambda runtime: the handler's directory is the import root
    import catalog_adapter
except ModuleNotFoundError:  # tests import the worker as a package
    from workers.content_index_reconcile import catalog_adapter

__all__ = [
    "catalog_reader",
    "family",
    "hold_mapping_token",
    "index_body_of_record",
    "kinds",
    "opensearch",
    "reads_catalog",
    "reset",
    "row_store",
    "table_name",
]

_FAMILY_ENV = "CONTENT_INDEX_FAMILY"
_TABLE_ENV = "CONFIG_TABLE_NAME"

#: The families whose mapping comes from Schema's block catalog. Vectors take no block
#: field: their reconciler creates the index and reads nothing.
_SCHEMA_DERIVED = frozenset({Family.ASSETS, Family.ENTITIES})

_client: Any | None = None
_stores: dict[Family, DynamoContentIndexStore] = {}
_buckets: dict[Family, MappingTokenBucket] = {}
_schema: SchemaClient | None = None


def family() -> Family:
    """The family this function serves."""
    raw = os.environ.get(_FAMILY_ENV, "")
    try:
        return Family(raw)
    except ValueError as exc:
        raise RuntimeError(
            f"{_FAMILY_ENV} is {raw!r}; expected assets, entities or vectors"
        ) from exc


def table_name() -> str:
    """The indexes service's table, which holds the rows and the token bucket."""
    name = os.environ.get(_TABLE_ENV, "")
    if not name:
        raise RuntimeError(f"{_TABLE_ENV} is not configured; the reconciler has no rows to read")
    return name


def reads_catalog(fam: Family | None = None) -> bool:
    """Whether ``fam``'s mapping is derived from Schema's block catalog."""
    return (fam or family()) in _SCHEMA_DERIVED


def kinds(fam: Family | None = None) -> dict[str, DocumentKind]:
    """``{block kind: document kind}`` this family maps; empty for vectors."""
    fam = fam or family()
    return catalog_adapter.kinds_for(fam) if reads_catalog(fam) else {}


def opensearch() -> Any:
    """The OpenSearch client, built once per container."""
    global _client
    if _client is None:
        from opensearch_client import get_client

        _client = get_client()
    return _client


def row_store(fam: Family | None = None) -> DynamoContentIndexStore:
    """The family's ``CONTENTINDEX`` rows."""
    fam = fam or family()
    if fam not in _stores:
        _stores[fam] = DynamoContentIndexStore(table_name(), fam)
    return _stores[fam]


@contextmanager
def hold_mapping_token() -> Iterator[int]:
    """Hold one of the family's ``PUT _mapping`` tokens."""
    fam = family()
    if fam not in _buckets:
        _buckets[fam] = MappingTokenBucket(table_name(), fam)
    with _buckets[fam].hold() as slot:
        yield slot


def schema_client() -> SchemaClient:
    """The worker's schema client, signed as ``index-service``: 15 s per attempt."""
    global _schema
    if _schema is None:
        _schema = SchemaClient.for_worker(source_service=catalog_adapter.SOURCE_SERVICE)
    return _schema


def index_body_of_record(fam: Family | None = None) -> dict[str, Any]:
    """The body ``{family}_{t}_r001`` is created with."""
    return index_body(fam or family())


def _empty_catalog(full: bool) -> CatalogRead:
    del full
    return CatalogRead()


def catalog_reader(tenant: str, fam: Family | None = None) -> Callable[[bool], CatalogRead]:
    """A ``read_catalog(full)`` for one tenant; an empty one for vectors."""
    fam = fam or family()
    if not reads_catalog(fam):
        return _empty_catalog
    return catalog_adapter.catalog_reader(tenant, fam, client=schema_client())


def reset() -> None:
    """Drop the cached adapters. For tests."""
    global _client, _schema
    _client = None
    _schema = None
    _stores.clear()
    _buckets.clear()

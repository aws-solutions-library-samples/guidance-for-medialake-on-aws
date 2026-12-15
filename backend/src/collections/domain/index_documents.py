"""Index documents of the Collections table rows — pure Python, no AWS imports.

The indexer (table stream) and the reindex tool (paged table read) project rows through
the same functions, so a document never depends on which of the two wrote it.

Two projections, matching the mappings in ``infra/constants/_services/opensearch.py``
(both ``dynamic: strict``, so a field not listed there fails the bulk item):

* a core row (``SK = META#CORE``) becomes a collection document, versioned by ``version``;
* an item row (``SK = ITEM#{refKey}``) becomes an item document, versioned by
  ``item_version`` and carrying the owning collection's ``path``.

**Rows are snake_case, documents are camelCase.** The repositories store the models of
:mod:`domain.models` (``parent_id``, ``path_version``, ``item_version`` ...); the index
mappings use camelCase. The tables below (:data:`_CORE_FIELDS`, :data:`_ITEM_FIELDS`) are the
one place the two meet, and ``tests/collections/test_indexer.py`` builds its stream records from
rows the real repositories wrote, so a drift fails there.

Neither document carries access data. A list reads candidate ids from the index and decides
access on rows read from the table.

Every id and routing value starts from the tenant in the partition key, so a document of
one tenant can never be addressed through another's id.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from domain.keys import is_other_partition

CORE_SORT_KEY = "META#CORE"
ITEM_SK_PREFIX = "ITEM#"
_TENANT_PREFIX = "TENANT#"
_COLLECTION_MARKER = "#COLLECTION#"

#: Core-row attribute -> collection-document field, for the attributes that map one to one.
_CORE_FIELDS = (
    ("name", "name"),
    ("description", "description"),
    ("parent_id", "parentId"),
    ("path_version", "pathVersion"),
    ("type_id", "typeId"),
    ("status", "status"),
    ("created_at", "createdAt"),
    ("created_by", "createdBy"),
    ("updated_at", "updatedAt"),
    ("updated_by", "updatedBy"),
    ("deleted_at", "deletedAt"),
)

#: Item-row attribute -> item-document field. ``excluded`` is always written (below).
_ITEM_FIELDS = (
    ("kind", "kind"),
    ("order_key", "orderKey"),
    ("inclusions", "inclusions"),
)

_REF_KEY_SEPARATOR = "#"


class UnprocessableRow(ValueError):
    """A stream record or row that cannot be projected. Retrying cannot fix it."""


class NotACollectionRow(UnprocessableRow):
    """A valid row of this table that is not a collection's (a type, a favorite, a lookup).

    Nothing is wrong with it and nothing is owed for it: consumers skip it without an error.
    """


@dataclass(frozen=True)
class RowKey:
    """The identity parsed from a row's keys."""

    tenant_id: str
    collection_id: str
    #: ``None`` for a core row, the ref key (``ASSET#...``) for an item row.
    ref_key: str | None

    @property
    def is_core(self) -> bool:
        return self.ref_key is None


@dataclass(frozen=True)
class Operation:
    """One write to one index.

    ``body`` is ``None`` for a delete. ``version`` is the external version: the row's own
    version for an index write, and one more for a delete so the tombstone beats every
    write that row ever made.
    """

    index_kind: str  # "collections" | "items"
    doc_id: str
    routing: str
    version: int
    body: dict[str, Any] | None
    tenant_id: str
    collection_id: str

    @property
    def is_delete(self) -> bool:
        return self.body is None


# --- DynamoDB attribute values --------------------------------------------------------


def _number(raw: Any) -> int | float:
    number = Decimal(str(raw))
    return int(number) if number % 1 == 0 else float(number)


def plain(value: Any) -> Any:
    """A plain value from a typed stream attribute (``{"S": "x"}``) or a Python value.

    Python values (``Decimal`` from the resource API) pass through, so the reindex tool
    can read with either client.
    """
    if isinstance(value, Decimal):
        return _number(value)
    if isinstance(value, list):
        return [plain(v) for v in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        ((kind, inner),) = value.items()
        if kind in {"S", "B"}:
            return inner
        if kind == "N":
            return _number(inner)
        if kind == "BOOL":
            return bool(inner)
        if kind == "NULL":
            return None
        if kind == "L":
            return [plain(v) for v in inner]
        if kind == "M":
            return {k: plain(v) for k, v in inner.items()}
        if kind in {"SS", "BS"}:
            return list(inner)
        if kind == "NS":
            return [_number(v) for v in inner]
    return {k: plain(v) for k, v in value.items()}


def plain_row(image: dict[str, Any]) -> dict[str, Any]:
    return {k: plain(v) for k, v in image.items()}


# --- Keys -----------------------------------------------------------------------------


def parse_key(row: dict[str, Any]) -> RowKey:
    """Tenant, collection and (for an item) ref key from ``PK`` and ``SK``.

    ``PK`` is ``TENANT#{tenantId}#COLLECTION#{collectionId}``. A tenant id is taken up to
    the first ``#COLLECTION#``, so it must not contain that marker; ids are generated.
    """
    pk = row.get("PK")
    sk = row.get("SK")
    if not isinstance(pk, str) or not isinstance(sk, str):
        raise UnprocessableRow("row has no PK or SK")
    if is_other_partition(pk):
        raise NotACollectionRow("PK is not a collection partition")
    if not pk.startswith(_TENANT_PREFIX) or _COLLECTION_MARKER not in pk:
        raise UnprocessableRow("PK is not a collection partition")
    tenant_id, _, collection_id = pk[len(_TENANT_PREFIX) :].partition(_COLLECTION_MARKER)
    if not tenant_id or not collection_id:
        raise UnprocessableRow("PK has an empty tenant or collection id")
    if sk == CORE_SORT_KEY:
        return RowKey(tenant_id, collection_id, None)
    if sk.startswith(ITEM_SK_PREFIX) and len(sk) > len(ITEM_SK_PREFIX):
        return RowKey(tenant_id, collection_id, sk[len(ITEM_SK_PREFIX) :])
    raise UnprocessableRow("SK is neither a core row nor an item row")


def tenant_of_partition(pk: str) -> str | None:
    """The tenant id of a partition key, or ``None`` when it is not a tenant key."""
    if not pk.startswith(_TENANT_PREFIX):
        return None
    tenant_id, _, _ = pk[len(_TENANT_PREFIX) :].partition("#")
    return tenant_id or None


def collection_doc_id(tenant_id: str, collection_id: str) -> str:
    return f"{tenant_id}#{collection_id}"


def item_doc_id(tenant_id: str, collection_id: str, ref_key: str) -> str:
    return f"{tenant_id}#{collection_id}#{ref_key}"


def ref_id_of(ref_key: str) -> str:
    """The referenced id of a ref key: ``ASSET#a`` and ``ENTITY#e`` give the id,
    ``ASEG#a#...`` gives the asset id."""
    parts = ref_key.split(_REF_KEY_SEPARATOR)
    if len(parts) < 2 or not parts[1]:
        raise UnprocessableRow("ref key has no id")
    return parts[1]


def _check_tenant(row: dict[str, Any], tenant_id: str) -> None:
    declared = row.get("tenant_id")
    if declared is not None and declared != tenant_id:
        raise UnprocessableRow("tenant_id attribute disagrees with the partition key")


def _version(row: dict[str, Any], attribute: str) -> int:
    value = row.get(attribute)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise UnprocessableRow(f"row has no valid {attribute}")
    return value


def _path(row: dict[str, Any]) -> list[str]:
    value = row.get("path") or []
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        raise UnprocessableRow("path is not a list of ids")
    return list(value)


# --- Documents ------------------------------------------------------------------------


def collection_document(row: dict[str, Any]) -> tuple[RowKey, dict[str, Any], int]:
    """``(key, document, version)`` of a plain core row."""
    key = parse_key(row)
    if not key.is_core:
        raise UnprocessableRow("not a core row")
    _check_tenant(row, key.tenant_id)
    version = _version(row, "version")
    doc: dict[str, Any] = {
        "tenantId": key.tenant_id,
        "collectionId": key.collection_id,
        "path": _path(row),
        "version": version,
    }
    for attribute, field in _CORE_FIELDS:
        if row.get(attribute) is not None:
            doc[field] = row[attribute]
    owner = row.get("owner")
    if isinstance(owner, dict) and owner.get("kind") and owner.get("id"):
        doc["owner"] = {"kind": owner["kind"], "id": owner["id"]}
    tags = row.get("tags")
    if isinstance(tags, list | set | tuple):
        doc["tags"] = sorted(str(t) for t in tags)
    return key, doc, version


def item_document(row: dict[str, Any], path: list[str]) -> tuple[RowKey, dict[str, Any], int]:
    """``(key, document, version)`` of a plain item row, with its collection's ``path``."""
    key = parse_key(row)
    if key.ref_key is None:
        raise UnprocessableRow("not an item row")
    _check_tenant(row, key.tenant_id)
    version = _version(row, "item_version")
    doc: dict[str, Any] = {
        "tenantId": key.tenant_id,
        "collectionId": key.collection_id,
        "path": list(path),
        "refKey": key.ref_key,
        "refId": ref_id_of(key.ref_key),
        "itemVersion": version,
        "excluded": bool(row.get("excluded", False)),
    }
    for attribute, field in _ITEM_FIELDS:
        if row.get(attribute) is not None:
            doc[field] = row[attribute]
    return key, doc, version


def upsert_operation(key: RowKey, doc: dict[str, Any], version: int) -> Operation:
    if key.ref_key is None:
        return Operation(
            "collections",
            collection_doc_id(key.tenant_id, key.collection_id),
            key.tenant_id,
            version,
            doc,
            key.tenant_id,
            key.collection_id,
        )
    return Operation(
        "items",
        item_doc_id(key.tenant_id, key.collection_id, key.ref_key),
        key.tenant_id,
        version,
        doc,
        key.tenant_id,
        key.collection_id,
    )


def delete_operation(old_row: dict[str, Any]) -> Operation:
    """The delete of the document of a removed row.

    The external version is the removed row's version plus one: a delete carrying the
    same version as the document would be refused as a conflict, and a delete that sits
    below any later write would let a stale upsert resurrect the document.
    """
    key = parse_key(old_row)
    _check_tenant(old_row, key.tenant_id)
    version = _version(old_row, "version" if key.is_core else "item_version") + 1
    op = upsert_operation(key, {}, version)
    return Operation(
        op.index_kind, op.doc_id, op.routing, version, None, key.tenant_id, key.collection_id
    )


def path_changed(old_row: dict[str, Any] | None, new_row: dict[str, Any]) -> bool:
    """Whether a core row write moved the collection (``path`` or ``path_version`` differs).

    An insert is not a change: no item document exists before its collection does.
    """
    if old_row is None:
        return False
    return _path(old_row) != _path(new_row) or old_row.get("path_version") != new_row.get(
        "path_version"
    )

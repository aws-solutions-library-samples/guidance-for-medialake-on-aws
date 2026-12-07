"""Entity metadata fields in the search projection: what is indexed, and how it is queried.

Each tenant's entities are in its own ``entities_{t}`` index (``tenant_id`` is still a filter
field), and entity types are tenant-authored. Mapping each type's fields at their own
path (``metadata.<namespace>.<field>``) would give one shared mapping entries whose types
tenants choose, so one tenant's ``season: number`` would refuse another's
``season: keyword``, and the field count would grow with every authored type. So the
document carries one fixed ``metadata_fields`` list of nested ``{k, s|n|b}`` rows instead:

* ``k`` is the field name inside the entity type's own namespace (its ``source_schema_id``),
* ``s`` holds a string value (keyword, exact) and ``l`` the same value lowercased (the sort
  key), ``n`` a number, ``b`` a boolean.

The mapping never changes when a type is authored, and a filter or sort on one field is a
``nested`` query on ``k`` plus the typed value, so it cannot match a value from another field.

**What is indexed.** Every top-level scalar (and list of scalars) in the type's namespace.
Objects (a geo point, a map view) are skipped. The schema is the authority on what may be
queried: the API accepts a filter or sort only on a field the type's compiled capabilities
mark ``filterable`` or ``sortable``. Indexing the superset keeps the indexer free of a
Schema read, and a field that becomes filterable later needs no reindex.

Pure Python, no AWS imports.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

#: The nested field on the entity search document.
FIELDS_PATH = "metadata_fields"

#: Longest string value indexed. Longer values (a provider place id, an address paragraph)
#: are kept out of the index; they are never useful as a filter value or a sort key.
MAX_STRING_LENGTH = 256

#: Cap on rows per document, so one entity cannot carry an unbounded nested list.
MAX_FIELD_ROWS = 200

#: Query parameter prefix for a field filter: ``field.country=France`` (repeat for OR).
FIELD_PARAM_PREFIX = "field."

#: Cap on field filters in one request, and on values per field.
MAX_FIELD_FILTERS = 10
MAX_FILTER_VALUES = 50

#: Built-in sort keys and the document field each sorts on.
BUILTIN_SORTS: dict[str, str] = {
    "name": "name_sort",
    "createdAt": "created_at",
    "updatedAt": "updated_at",
}

#: Value kinds on a ``metadata_fields`` row.
KIND_STRING = "s"
#: A string row's lowercased copy, which a string field sorts on.
SORT_STRING = "l"
KIND_NUMBER = "n"
KIND_BOOLEAN = "b"

#: Declared field types that index as numbers, and as booleans. Everything else indexes as
#: a string (dates are ISO strings, so their string order is their time order).
_NUMBER_TYPES = frozenset({"number", "integer", "float", "double", "long", "decimal"})
_BOOLEAN_TYPES = frozenset({"boolean", "bool"})

#: Sort ``missing`` values that put a document without the field LAST in either direction.
#: Explicit values rather than ``_last``: a keyword sort reports ``null`` for a missing
#: value, and a ``search_after`` cursor must carry a concrete one.
_MISSING_STRING = {"asc": "\U0010ffff", "desc": ""}
_MISSING_NUMBER = {"asc": 1.7976931348623157e308, "desc": -1.7976931348623157e308}


class FieldQueryError(ValueError):
    """A field filter or sort the request may not make. The message names the field."""


@dataclass(frozen=True)
class QueryField:
    """One field of an entity type, as the list endpoint may filter or sort on it."""

    name: str
    field_type: str
    filterable: bool
    sortable: bool

    @property
    def kind(self) -> str:
        return kind_for_type(self.field_type)

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.field_type,
            "filterable": self.filterable,
            "sortable": self.sortable,
        }


@dataclass(frozen=True)
class SortSpec:
    """A parsed ``sort`` parameter: a built-in key or one metadata field."""

    key: str
    direction: str
    field: QueryField | None = None

    @property
    def token(self) -> str:
        """The canonical form, folded into the cursor binding."""
        prefix = "-" if self.direction == "desc" else ""
        return f"{prefix}{self.key}"


def kind_for_type(field_type: str | None) -> str:
    """The ``metadata_fields`` value kind a declared field type indexes as."""
    value = (field_type or "").strip().lower()
    if value in _NUMBER_TYPES:
        return KIND_NUMBER
    if value in _BOOLEAN_TYPES:
        return KIND_BOOLEAN
    return KIND_STRING


def sort_key(text: str) -> str:
    """The case-insensitive sort form of a string (``name_sort``, a row's ``l``)."""
    return text.casefold()[:MAX_STRING_LENGTH]


def _scalar_row(name: str, value: Any) -> dict[str, Any] | None:
    if isinstance(value, bool):
        return {"k": name, KIND_BOOLEAN: value}
    if isinstance(value, (int, float, Decimal)):
        return {"k": name, KIND_NUMBER: float(value)}
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > MAX_STRING_LENGTH:
            return None
        return {"k": name, KIND_STRING: text, SORT_STRING: sort_key(text)}
    return None


def index_rows(metadata: Mapping[str, Any] | None, namespace: str | None) -> list[dict[str, Any]]:
    """The ``metadata_fields`` rows for one entity: its type namespace's scalar values.

    ``metadata`` is the assembled production metadata keyed by namespace, and
    ``namespace`` the entity type's ``source_schema_id``. Other namespaces on the entity
    (a pipeline's analysis namespace) are not the type's fields and are not indexed.
    """
    if not namespace or not isinstance(metadata, Mapping):
        return []
    values = metadata.get(namespace)
    if not isinstance(values, Mapping):
        return []
    rows: list[dict[str, Any]] = []
    for name in sorted(values):
        if not isinstance(name, str) or not name:
            continue
        value = values[name]
        items: Iterable[Any] = value if isinstance(value, list) else [value]
        for item in items:
            row = _scalar_row(name, item)
            if row is not None:
                rows.append(row)
            if len(rows) >= MAX_FIELD_ROWS:
                return rows
    return rows


#: Capability keys that are attributes of the entity itself, not fields in its type's
#: metadata namespace. The capabilities document lists them for every type; they are
#: queried through their own parameters and sorts (``name``, ``identityKind``, ...), and
#: the indexer never writes them as ``metadata_fields`` rows, so a field filter on one
#: would match nothing.
CORE_KEYS = frozenset(
    {
        "id",
        "slug",
        "name",
        "aliases",
        "externalIds",
        "identityKind",
        "lifecycleState",
        "verificationState",
        "mergedInto",
    }
)


def query_fields_from_capabilities(capabilities: Mapping[str, Any]) -> dict[str, QueryField]:
    """The type's queryable fields from its compiled ``x-medialake-capabilities`` block.

    Two shapes reach here: system types (V1) key the block by field name, and V2 blocks
    by ``blockId:fieldId`` with the name inside the entry. Only fields that are
    filterable or sortable are returned.
    """
    fields: dict[str, QueryField] = {}
    for key, caps in (capabilities or {}).items():
        if not isinstance(caps, Mapping):
            continue
        name = caps.get("name") if isinstance(caps.get("name"), str) else key
        if not isinstance(name, str) or not name or name in CORE_KEYS:
            continue
        filterable = bool(caps.get("filterable"))
        sortable = bool(caps.get("sortable"))
        if not (filterable or sortable):
            continue
        field_type = str(caps.get("fieldType") or caps.get("type") or "string")
        fields[name] = QueryField(name, field_type, filterable, sortable)
    return fields


def parse_field_filters(
    params: Mapping[str, list[str]], fields: Mapping[str, QueryField] | None
) -> dict[str, list[Any]]:
    """``field.<name>`` parameters → ``{name: [typed values]}``, validated against the type.

    ``params`` maps each parameter to ALL its values (a repeated parameter is an OR).
    ``fields`` is ``None`` when the request names no single entity type, which a field
    filter needs: without one there is no schema to say what the field is.

    Raises:
        FieldQueryError: no single type, an undeclared or non-filterable field, too many
            filters or values, or a value that does not parse as the field's type.
    """
    names = [p for p in params if p.startswith(FIELD_PARAM_PREFIX)]
    if not names:
        return {}
    if fields is None:
        raise FieldQueryError(
            "field filters need exactly one entity type (?type=): the type's schema says "
            "which fields exist and how they compare"
        )
    if len(names) > MAX_FIELD_FILTERS:
        raise FieldQueryError(f"at most {MAX_FIELD_FILTERS} field filters per request")
    out: dict[str, list[Any]] = {}
    for param in names:
        name = param[len(FIELD_PARAM_PREFIX) :]
        field = fields.get(name)
        if field is None or not field.filterable:
            raise FieldQueryError(f"field {name!r} is not a filterable field of this type")
        raw = [v for v in (params.get(param) or []) if isinstance(v, str) and v != ""]
        if not raw:
            raise FieldQueryError(f"field filter {name!r} has no value")
        if len(raw) > MAX_FILTER_VALUES:
            raise FieldQueryError(f"at most {MAX_FILTER_VALUES} values for field {name!r}")
        out[name] = [_typed(field, value) for value in raw]
    return out


def _typed(field: QueryField, value: str) -> Any:
    if field.kind == KIND_NUMBER:
        try:
            return float(value)
        except ValueError as exc:
            raise FieldQueryError(f"field {field.name!r} takes a number, not {value!r}") from exc
    if field.kind == KIND_BOOLEAN:
        lowered = value.lower()
        if lowered not in ("true", "false"):
            raise FieldQueryError(f"field {field.name!r} takes true or false, not {value!r}")
        return lowered == "true"
    return value


def parse_sort(raw: str | None, fields: Mapping[str, QueryField] | None) -> SortSpec | None:
    """``sort=[-]name|createdAt|updatedAt|field.<name>`` → a :class:`SortSpec`.

    ``None`` when absent (the endpoint's default order). A leading ``-`` is descending.

    Raises:
        FieldQueryError: an unknown key, or a field sort without a single type or on a
            field the type does not mark sortable.
    """
    if raw is None or not raw.strip():
        return None
    token = raw.strip()
    direction = "desc" if token.startswith("-") else "asc"
    key = token.lstrip("-")
    if key in BUILTIN_SORTS:
        return SortSpec(key, direction)
    if key.startswith(FIELD_PARAM_PREFIX):
        name = key[len(FIELD_PARAM_PREFIX) :]
        if fields is None:
            raise FieldQueryError("a field sort needs exactly one entity type (?type=)")
        field = fields.get(name)
        if field is None or not field.sortable:
            raise FieldQueryError(f"field {name!r} is not a sortable field of this type")
        return SortSpec(key, direction, field)
    raise FieldQueryError(
        f"unknown sort {key!r}; use name, createdAt, updatedAt or field.<name>, "
        "with a leading '-' for descending"
    )


def field_filter_clauses(
    filters: Mapping[str, list[Any]], fields: Mapping[str, QueryField]
) -> list[dict[str, Any]]:
    """One ``nested`` clause per filtered field. Values of one field OR; fields AND."""
    clauses: list[dict[str, Any]] = []
    for name in sorted(filters):
        kind = fields[name].kind
        clauses.append(
            {
                "nested": {
                    "path": FIELDS_PATH,
                    "query": {
                        "bool": {
                            "filter": [
                                {"term": {f"{FIELDS_PATH}.k": name}},
                                {"terms": {f"{FIELDS_PATH}.{kind}": list(filters[name])}},
                            ]
                        }
                    },
                }
            }
        )
    return clauses


def sort_clauses(sort: SortSpec) -> list[dict[str, Any]]:
    """The OpenSearch sort for ``sort``, ending in the unique ``entity_id`` tiebreaker.

    A built-in key sorts on its document field; a metadata field sorts on its typed value
    inside the nested row whose ``k`` is that field (``min`` for ascending and ``max``
    for descending, so a multi-valued field sorts by its first value in that order).
    """
    if sort.field is None:
        primary: dict[str, Any] = {
            BUILTIN_SORTS[sort.key]: {"order": sort.direction, "missing": "_last"}
        }
    else:
        kind = sort.field.kind
        missing: Any
        if kind == KIND_STRING:
            missing = _MISSING_STRING[sort.direction]
        elif kind == KIND_NUMBER:
            missing = _MISSING_NUMBER[sort.direction]
        else:
            # A boolean sorts as 0/1 and reports a number for a missing value, which a
            # cursor can carry; a custom missing value would have to parse as a boolean.
            missing = "_last"
        sort_on = SORT_STRING if kind == KIND_STRING else kind
        primary = {
            f"{FIELDS_PATH}.{sort_on}": {
                "order": sort.direction,
                "mode": "min" if sort.direction == "asc" else "max",
                "missing": missing,
                "nested": {
                    "path": FIELDS_PATH,
                    "filter": {"term": {f"{FIELDS_PATH}.k": sort.field.name}},
                },
            }
        }
    return [primary, {"entity_id": {"order": "asc"}}]


def facet_aggregation(
    fields: Mapping[str, QueryField], filters: Mapping[str, list[Any]], *, size: int = 50
) -> dict[str, Any]:
    """Aggregations for :func:`facet_buckets`: per-field value counts and the total.

    Each field's counts sit under a filter holding every OTHER field's selection, so a
    field never narrows its own value list. ``matching`` holds every selection.
    """
    aggs: dict[str, Any] = {
        "matching": {"filter": _all_of(field_filter_clauses(filters, fields))},
    }
    for name, field in fields.items():
        if not field.filterable:
            continue
        others = {k: v for k, v in filters.items() if k != name}
        aggs[f"field:{name}"] = {
            "filter": _all_of(field_filter_clauses(others, fields)),
            "aggs": {
                "rows": {
                    "nested": {"path": FIELDS_PATH},
                    "aggs": {
                        "named": {
                            "filter": {"term": {f"{FIELDS_PATH}.k": name}},
                            "aggs": {
                                "values": {
                                    "terms": {
                                        "field": f"{FIELDS_PATH}.{field.kind}",
                                        "size": size,
                                    },
                                    # Count entities, not rows: a multi-valued field has
                                    # one row per value.
                                    "aggs": {"entities": {"reverse_nested": {}}},
                                }
                            },
                        }
                    },
                }
            },
        }
    return aggs


def _all_of(clauses: list[dict[str, Any]]) -> dict[str, Any]:
    return {"bool": {"filter": clauses}} if clauses else {"match_all": {}}


def facet_buckets(
    aggregations: Mapping[str, Any], fields: Mapping[str, QueryField]
) -> dict[str, Any]:
    """``{"total", "fields": {name: [{"value", "count"}]}}`` from :func:`facet_aggregation`."""
    total = int(((aggregations or {}).get("matching") or {}).get("doc_count") or 0)
    out: dict[str, list[dict[str, Any]]] = {}
    for name, field in fields.items():
        if not field.filterable:
            continue
        node = (aggregations or {}).get(f"field:{name}") or {}
        named = ((node.get("rows") or {}).get("named") or {}).get("values") or {}
        rows = []
        for bucket in named.get("buckets") or []:
            if field.kind == KIND_BOOLEAN:
                value: Any = bool(bucket.get("key"))
            elif field.kind == KIND_NUMBER:
                value = float(bucket.get("key"))
            else:
                value = bucket.get("key")
            entities = (bucket.get("entities") or {}).get("doc_count")
            count = int(entities if entities is not None else bucket.get("doc_count") or 0)
            rows.append({"value": value, "count": count})
        out[name] = rows
    return {"total": total, "fields": out}

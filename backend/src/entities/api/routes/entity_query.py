"""Shared request handling for metadata field filters and sorts on the entity list routes.

``GET /entities`` and ``GET /entities/facets`` both accept ``field.<name>`` filters for one
entity type, and the list also takes ``sort``. Both need the type's queryable fields, which
come from the compiled schema of the type's namespace (its ``source_schema_id``), so the
schema stays the one authority on what may be filtered or sorted.
"""

from __future__ import annotations

import json
import time
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.metadata_fields import (
    FIELD_PARAM_PREFIX,
    FieldQueryError,
    QueryField,
    SortSpec,
    parse_field_filters,
    parse_sort,
    query_fields_from_capabilities,
)
from handler import app
from infra.capabilities_gateway import type_capabilities_from_document
from infra.repositories import EntityRepository
from infra.schema_validator_adapter import CompiledSchemaValidator

_repository = EntityRepository()
_validator = CompiledSchemaValidator()

#: Resolved fields per (tenant, type, schema, major), for this warm container. Keyed on
#: the major, so a newly published major is a new entry at once; the TTL bounds how long
#: an edit within a major, or a recovered Schema Service, takes to show. A system type's
#: artifact never resolves (404), and without this every field query paid that miss
#: (about 600 ms and a WARNING per call on a test deployment) before falling back.
_FIELDS_TTL_SECONDS = 60.0
_FIELDS_CACHE_MAX = 256
_fields_cache: dict[tuple[str, str, str, int], tuple[float, dict[str, QueryField]]] = {}


def _cached_fields(key: tuple[str, str, str, int]) -> dict[str, QueryField] | None:
    hit = _fields_cache.get(key)
    if hit is None:
        return None
    stored_at, fields = hit
    if time.monotonic() - stored_at > _FIELDS_TTL_SECONDS:
        _fields_cache.pop(key, None)
        return None
    return fields


def _remember_fields(key: tuple[str, str, str, int], fields: dict[str, QueryField]) -> None:
    if len(_fields_cache) >= _FIELDS_CACHE_MAX:
        _fields_cache.pop(next(iter(_fields_cache)))
    _fields_cache[key] = (time.monotonic(), fields)


class SchemaUnavailableError(RuntimeError):
    """The type's compiled schema could not be resolved, so its fields are unknown."""


def all_params() -> dict[str, list[str]]:
    """Every query parameter with ALL its values (a repeated ``field.x`` is an OR).

    API Gateway puts repeats only in ``multiValueQueryStringParameters``; the single-value
    map keeps the last one. Falls back to the single-value map when the multi map is
    absent (a direct invoke).
    """
    event = app.current_event
    multi = event.multi_value_query_string_parameters or {}
    if multi:
        return {key: list(values or []) for key, values in multi.items()}
    return {key: [value] for key, value in (event.query_string_parameters or {}).items()}


def wants_fields(params: dict[str, list[str]]) -> bool:
    """Whether the request filters or sorts on a metadata field."""
    if any(name.startswith(FIELD_PARAM_PREFIX) for name in params):
        return True
    sort = (params.get("sort") or [""])[-1].lstrip("-")
    return sort.startswith(FIELD_PARAM_PREFIX)


def query_fields_for(tenant_id: str, entity_type: str | None) -> dict[str, QueryField] | None:
    """The type's filterable and sortable fields, or ``None`` when no single type is named.

    Read from the compiled capabilities of the type block's resolvable major (the one new
    writes are validated against, ``ENTITYTYPE#.resolvable_major``; major 1 when none is
    recorded),
    else from the Schema Service's capabilities document. Attributes of the entity itself
    (``domain.metadata_fields.CORE_KEYS``) are never fields here.

    Raises:
        BadRequestError: the type does not exist.
        SchemaUnavailableError: the type's schema cannot be resolved right now. Reported
            as unavailable rather than as "no such field": the fields exist, and the
            caller should retry.
    """
    if not entity_type:
        return None
    row = _repository.get_entity_type_by_slug(tenant_id, entity_type)
    if not row:
        raise BadRequestError(f"unknown entity type {entity_type!r}")
    namespace = row.get("source_schema_id")
    if not namespace:
        return {}
    # The major new writes validate against, projected onto the type row from the block's
    # version events. Major 1 for a row projected before any publish recorded one.
    major = int(row.get("resolvable_major") or 1)
    key = (tenant_id, entity_type, str(namespace), major)
    cached = _cached_fields(key)
    if cached is not None:
        return cached
    artifact = _validator.resolve_entity_artifact(tenant_id, str(namespace), major)
    if artifact is not None:
        fields = query_fields_from_capabilities(artifact.capabilities())
    else:
        # The block artifact did not resolve; the capabilities document carries the same
        # flags. Same fallback as the location route (infra/capabilities_gateway.py).
        document = type_capabilities_from_document(tenant_id, entity_type)
        if document is None:
            # Not cached: an unavailable schema is retried on the next request.
            raise SchemaUnavailableError(f"schema {namespace!r} could not be resolved")
        fields = query_fields_from_capabilities(document)
    _remember_fields(key, fields)
    return fields


def parse_field_query(
    params: dict[str, list[str]], fields: dict[str, QueryField] | None
) -> tuple[dict[str, list[Any]], SortSpec | None]:
    """Validated ``field.*`` filters and ``sort``; a 400 names the offending field."""
    try:
        filters = parse_field_filters(params, fields)
        sort = parse_sort((params.get("sort") or [None])[-1], fields)
    except FieldQueryError as exc:
        raise BadRequestError(str(exc)) from exc
    return filters, sort


def binding_extras(filters: dict[str, list[Any]], sort: SortSpec | None) -> dict[str, str]:
    """Cursor-binding entries for the field query, so a cursor is refused under another one."""
    extras: dict[str, str] = {}
    if filters:
        extras["_fields"] = json.dumps(filters, sort_keys=True, default=str)
    if sort is not None:
        extras["_sort"] = sort.token
    return extras

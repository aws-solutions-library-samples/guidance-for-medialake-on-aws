"""The one path to the per-tenant content indexes: names, kind-scoped reads, guarded writes.

Every OpenSearch call that names a family, a family alias or a family pattern goes
through this module:

* **Names.** Only this module builds and parses ``{family}_{t}_r{rev}``,
  ``{family}_{t}_read``, ``{family}_{t}_write``, the ``segments_{t}_*`` aliases, the
  S3 Vectors index names and the vector field names. It matches fixed prefixes and
  suffixes and never splits a name on ``_``, because tenant ids contain one.
* **Reads** (search, count, aggregation) and ``delete_by_query``, ``update_by_query``
  and ``_reindex`` always carry the system clauses: a ``tenant_id`` term and exactly one
  ``document_kind`` term, or for vectors one ``vector_field`` term. User-facing reads add
  the lifecycle clauses. In a k-NN body every clause goes inside ``knn.filter``.
* **Writes** go through :func:`resolve_write_target` and :func:`assert_document_matches`.
* **Cached pages** and every other fetch by id are an ``ids`` search with the same
  clauses (:func:`fetch_by_ids`), never ``mget``.
* **Admin helpers** create and delete indexes, read and put mappings and settings, move
  aliases, force-merge, read task status and list a family's indexes.

The OpenSearch client is a parameter: an ``opensearchpy.OpenSearch``, or anything with
its methods. This module imports no AWS or OpenSearch package and builds no client;
client errors propagate unchanged, so a missing index is never read as an empty result.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal

from shared_utilities.content_mapping import Family
from shared_utilities.exceptions import MediaLakeError

#: ``default`` or ``tnt_`` plus 16 hex digits: what ``POST /tenants`` mints
#: (``new_prefixed_id("tnt")``) plus the bootstrap tenant. Index names embed it, so the
#: grammar is closed and a name parses by position.
TENANT_ID_PATTERN = r"default|tnt_[0-9a-f]{16}"
_TENANT_ID = re.compile(TENANT_ID_PATTERN)


def is_tenant_id(value: object) -> bool:
    """Whether ``value`` is a tenant id: ``default`` or ``tnt_`` plus 16 hex digits."""
    return isinstance(value, str) and _TENANT_ID.fullmatch(value) is not None


def tenant_from_name(name: str, *, prefix: str, suffix_pattern: str = "") -> str | None:
    """The tenant id inside ``{prefix}{tenant}{suffix}``, or ``None`` when ``name`` is not one.

    Tenant ids contain ``_``, and so do the names built from them, so a name is never split
    on ``_``: the prefix is matched literally, the tenant against :data:`TENANT_ID_PATTERN`
    and the suffix against ``suffix_pattern``.
    """
    if not isinstance(name, str):
        return None
    match = re.fullmatch(
        rf"{re.escape(prefix)}(?P<tenant>{TENANT_ID_PATTERN})(?:{suffix_pattern})", name
    )
    return match.group("tenant") if match else None


__all__ = [
    "EXCLUDED_STATUSES",
    "FAMILY_KINDS",
    "FAMILY_OF_KIND",
    "KIND_FIELD",
    "KIND_FIELDS",
    "LIFECYCLE_STATE_FIELD",
    "NAME_PREFIXES",
    "PUBLIC_READ_FIELDS",
    "SEGMENTS",
    "SELECTABLE_FIELDS",
    "STATUS_FIELD",
    "SUPERSEDED_LIFECYCLE",
    "TENANT_FIELD",
    "VECTOR_FIELD",
    "AliasRole",
    "ContentIndexError",
    "DocumentKind",
    "DocumentMismatchError",
    "FieldIndexing",
    "IndexName",
    "InvalidTenantError",
    "MultiSearchTarget",
    "WriteTarget",
    "alias_exists",
    "alias_names",
    "aliases",
    "assert_document_matches",
    "assert_tenant",
    "count",
    "create_index",
    "delete_aliases",
    "delete_by_query",
    "delete_index",
    "family_of",
    "family_pattern",
    "fetch_by_ids",
    "forcemerge",
    "get_field_mapping",
    "get_mapping",
    "lifecycle_clauses",
    "list_indexes",
    "move_aliases",
    "msearch",
    "open_pit",
    "parse_name",
    "parse_s3_vector_index",
    "physical",
    "put_mapping",
    "put_settings",
    "read_alias",
    "reindex",
    "resolve_write_target",
    "s3_vector_index",
    "s3_vector_index_pattern",
    "scoped_body",
    "search",
    "search_with_pit",
    "system_clauses",
    "task_status",
    "update_by_query",
    "vector_field",
    "write_alias",
]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ContentIndexError(MediaLakeError):
    """A content-index rule was broken by the caller. Never retryable."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="CONTENT_INDEX", status_code=500)


class InvalidTenantError(ContentIndexError):
    """A tenant id outside the grammar (``default`` or ``tnt_`` plus 16 hex digits)."""


class DocumentMismatchError(ContentIndexError):
    """A document's kind, vector field or tenant does not belong to its write target."""


# ---------------------------------------------------------------------------
# Kinds and system fields
# ---------------------------------------------------------------------------


class DocumentKind(StrEnum):
    """The ``document_kind`` of each assets and entities document.

    Vector documents have none: their ``vector_field`` tells them apart.
    """

    ASSET = "asset"
    SEGMENT = "segment"
    ENTITY = "entity"
    RELATIONSHIP = "relationship"


#: The document kinds each family holds. Vectors hold none (their term is the vector field).
FAMILY_KINDS: Mapping[Family, frozenset[DocumentKind]] = MappingProxyType(
    {
        Family.ASSETS: frozenset({DocumentKind.ASSET, DocumentKind.SEGMENT}),
        Family.ENTITIES: frozenset({DocumentKind.ENTITY, DocumentKind.RELATIONSHIP}),
        Family.VECTORS: frozenset(),
    }
)

#: The family each document kind lives in — the inverse of :data:`FAMILY_KINDS`.
#:
#: Derived rather than written out, so a kind added to a family above cannot be forgotten
#: here. A caller that holds a ``document_kind`` (a cached result row, a suggestion
#: request, a channel) needs the family to name the index, and deriving it beats every
#: such caller keeping its own map: those maps are what let a kind read the wrong family's
#: index when one of them was not updated.
FAMILY_OF_KIND: Mapping[DocumentKind, Family] = MappingProxyType(
    {kind: family for family, kinds in FAMILY_KINDS.items() for kind in kinds}
)


def family_of(kind: DocumentKind | str) -> Family:
    """The family holding ``kind``'s documents.

    Raises:
        ContentIndexError: ``kind`` is not a document kind of any family — including the
            vector "kinds", which are vector FIELDS and have no ``document_kind`` at all.
    """
    try:
        return FAMILY_OF_KIND[DocumentKind(kind)]
    except (KeyError, ValueError) as exc:
        raise ContentIndexError(
            f"{kind!r} is not a document kind of any family; the kinds are "
            f"{sorted(k.value for k in FAMILY_OF_KIND)}"
        ) from exc


TENANT_FIELD = "tenant_id"
KIND_FIELD = "document_kind"
VECTOR_FIELD = "vector_field"
STATUS_FIELD = "status"
LIFECYCLE_STATE_FIELD = "lifecycle_state"

#: Statuses no user-facing read returns (``backend/src/search/domain/query_builder.py:87``).
EXCLUDED_STATUSES: tuple[str, ...] = ("deleted", "archived")

#: A merged entity is superseded by its survivor (``query_builder.py:95``).
SUPERSEDED_LIFECYCLE: tuple[str, ...] = ("merged",)

#: Which lifecycle fields each kind carries. Asset and segment documents carry the
#: owning asset's ``status``; entity documents carry ``status`` and ``lifecycle_state``.
#: Versions live inside one asset, so no document carries an ``is_latest_version`` flag
#: and no read may filter on one: a term on an unmapped field matches nothing.
#: Relationship, entity-embedding and vector documents carry none, so their hydration
#: applies the lifecycle clauses instead.
_LIFECYCLE_FIELDS: Mapping[DocumentKind, frozenset[str]] = MappingProxyType(
    {
        DocumentKind.ASSET: frozenset({STATUS_FIELD}),
        DocumentKind.SEGMENT: frozenset({STATUS_FIELD}),
        DocumentKind.ENTITY: frozenset({STATUS_FIELD, LIFECYCLE_STATE_FIELD}),
    }
)

#: How a fixed field is indexed. ``scored``: analysed text a search channel scores.
#: ``analysed``: it has an analysed form that no default channel scores. ``keyword``: never
#: analysed, for filters, sorts and display. ``disabled``: kept in ``_source`` and not
#: indexed (an object with ``enabled: false``).
FieldIndexing = Literal["scored", "analysed", "keyword", "disabled"]

#: The fixed fields of each kind whose indexing is fixed: the fields its no-cross-kind
#: scoring rule is about. BM25 statistics are kept per field, so two kinds of one
#: index never both write an analysed or scored field, except ``entity_names``: one index
#: holds one mapping per field, so segment documents fill its text form, and no channel
#: scores it there. Paths under ``metadata.{ns}`` are derived per namespace, and each
#: namespace has one kind, so they are not listed.
KIND_FIELDS: Mapping[tuple[Family, DocumentKind], Mapping[str, FieldIndexing]] = MappingProxyType(
    {
        (Family.ASSETS, DocumentKind.ASSET): MappingProxyType(
            {
                "search_text": "scored",
                "title": "keyword",
                "entity_name_map": "disabled",
                # Scored only by an explicit entity-names channel.
                "entity_names": "analysed",
            }
        ),
        (Family.ASSETS, DocumentKind.SEGMENT): MappingProxyType(
            {
                "segment_text": "scored",
                "segment_phrase": "scored",
                "members": "disabled",
                # Asset values copied onto segments: filters and display only.
                "asset_title": "keyword",
                "entity_name_map": "disabled",
                "entity_names": "analysed",
            }
        ),
        (Family.ENTITIES, DocumentKind.ENTITY): MappingProxyType(
            {
                "name": "scored",
                "aliases": "scored",
                "external_id_values": "scored",
                "entity_text": "scored",
            }
        ),
        (Family.ENTITIES, DocumentKind.RELATIONSHIP): MappingProxyType({"edge_fields": "disabled"}),
    }
)

#: The TOP-LEVEL field names of each kind's documents, as its owner's baseline declares
#: them. One entry per kind, and the owner's test asserts that its baseline's top level is
#: exactly this set — so the copy cannot drift, it can only fail the owner's own suite.
#:
#: **Why a published set rather than a cross-domain import.** Search validates a caller's
#: ``fields`` selection against it (``POST /search``'s ``fields`` parameter), so a typo is
#: a 400 naming the field rather than a silently blank column. Search cannot import
#: ``assets.infra.index_mapping``: each Lambda unpacks flat at ``/var/task``, so the
#: import is an ``ImportError`` at cold start rather than a layering argument. The same
#: reasoning that put ``KIND_FIELDS`` and ``PUBLIC_READ_FIELDS`` here puts this here.
#:
#: NESTED paths are deliberately absent. A selection names a top-level field or a dotted
#: path into one (``metadata.technical.video``), and only the head is validated: a nested
#: segment is resolved against each document when the row is shaped, where an absent path
#: is an absent value rather than a malformed request. Listing the nested shape would make
#: this the mapping, which is the owner's.
SELECTABLE_FIELDS: Mapping[DocumentKind, frozenset[str]] = MappingProxyType(
    {
        DocumentKind.ASSET: frozenset(
            {
                "asset_id",
                "asset_type",
                "collections",
                "compliance_status",
                "connector_id",
                "created_at",
                "created_by",
                "document_kind",
                "effective_storage_class",
                "effective_storage_status",
                "entity_ids_related",
                "entity_links",
                "entity_name_map",
                "entity_names",
                "entity_types_related",
                "format",
                "group_key",
                "indexed_at",
                "is_latest_version",
                "metadata",
                "metadata_namespaces",
                "projects",
                "provenance",
                "purposes",
                "relationships",
                "representations",
                "search_text",
                "sensitivity",
                "status",
                "tenant_id",
                "title",
                "updated_at",
            }
        ),
        DocumentKind.SEGMENT: frozenset(
            {
                "asset_id",
                "asset_title",
                "asset_type",
                "document_kind",
                "end_ms",
                "entity_ids",
                "entity_ids_here",
                "entity_ids_related",
                "entity_name_map",
                "entity_names",
                "entity_types_related",
                "indexed_at",
                "is_latest_version",
                "lane_version",
                "member_entity_ids",
                "members",
                "metadata",
                "namespace",
                "provenance",
                "segment_phrase",
                "segment_text",
                "start_ms",
                "status",
                "tenant_id",
                "time_range",
            }
        ),
        DocumentKind.ENTITY: frozenset(
            {
                "aliases",
                "asset_count",
                "created_at",
                "document_kind",
                "entity_id",
                "entity_text",
                "entity_type_id",
                "external_id_values",
                "identity_kind",
                "indexed_at",
                "lifecycle_state",
                "merged_into",
                "metadata",
                "name",
                "provenance",
                "related_entity_ids",
                "relationship_types",
                "status",
                "tenant_id",
                "updated_at",
                "verification_state",
            }
        ),
        DocumentKind.RELATIONSHIP: frozenset(
            {
                "anchor",
                "document_kind",
                "edge_fields",
                "indexed_at",
                "provenance",
                "relationship_id",
                "relationship_type",
                "source",
                "source_name",
                "symmetric",
                "target",
                "target_name",
                "tenant_id",
                "type_version",
            }
        ),
    }
)

#: The fields other domains query in each kind's documents. The writing
#: domain owns them, readers query only these, and the owner test asserts that its
#: baseline maps them. The system and lifecycle fields are this module's own clauses.
#:
#: * Asset documents: ``entity_links`` for Related assets and the card cue, the entity
#:   filters and the one outgoing hop, and the scored text.
#: * Segment documents: ``entity_ids_here`` for the moments that show an entity, the
#:   direct-link filter, the one outgoing hop and the scored text.
#: * Entity documents: the scored text. Entity-embedding documents: the k-NN field and
#:   the entity id the hits are hydrated by. No field is listed of relationship
#:   documents that another domain queries.
PUBLIC_READ_FIELDS: Mapping[tuple[Family, DocumentKind], frozenset[str]] = MappingProxyType(
    {
        (Family.ASSETS, DocumentKind.ASSET): frozenset(
            {
                "entity_links.entity_id",
                "entity_links.relationship_type",
                "entity_links.first_start_ms",
                "entity_ids_related",
                "entity_types_related",
                "search_text",
                "entity_names",
            }
        ),
        (Family.ASSETS, DocumentKind.SEGMENT): frozenset(
            {
                "entity_ids_here",
                "entity_ids",
                "entity_ids_related",
                "entity_types_related",
                "segment_text",
                "segment_phrase",
            }
        ),
        (Family.ENTITIES, DocumentKind.ENTITY): frozenset(
            {"name", "aliases", "external_id_values", "entity_text"}
        ),
        (Family.ENTITIES, DocumentKind.RELATIONSHIP): frozenset(),
    }
)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

#: The alias prefix of segment documents, which live in the assets index.
SEGMENTS = "segments"

#: Every content and vector name starts with one of these. None matches a deleted index
#: (``assets-0001``, ``entities-vectors-0001``, ``vec-osm-*``) or a kept one
#: (``collections-0001``, ``models-0001``, ``search-telemetry-*``), so the auto-create
#: exclusions and the FGAC patterns can use bare prefixes.
NAME_PREFIXES: tuple[str, ...] = ("assets_", "segments_", "entities_", "vectors_")

_REVISION_SUFFIX = r"_r\d{3}"
_READ_SUFFIX = "_read"
_WRITE_SUFFIX = "_write"
_VECTOR_FIELD = re.compile(r"emb_(?P<ordinal>\d{4})_r(?P<revision>\d{3})")
#: S3 Vectors index names do not allow ``_``, so a tenant is written with ``-`` there.
_S3_TENANT_PATTERN = TENANT_ID_PATTERN.replace("_", "-")
_S3_INDEX_NAME_MAX = 63


class AliasRole(StrEnum):
    """Which alias of a family: reads go to ``_read``, writes to ``_write``."""

    READ = "read"
    WRITE = "write"


@dataclass(frozen=True)
class IndexName:
    """A parsed content index or alias name.

    Attributes:
        name: The name as given.
        family: Its family; a ``segments_{t}_*`` alias belongs to assets.
        tenant: The tenant id it carries.
        role: ``None`` for a physical index, else the alias role.
        revision: The physical revision (``r001`` is 1); ``None`` for an alias.
        kind: ``segment`` for a ``segments_{t}_*`` alias, else ``None``.
    """

    name: str
    family: Family
    tenant: str
    role: AliasRole | None
    revision: int | None
    kind: DocumentKind | None = None


def assert_tenant(tenant: object) -> str:
    """``tenant`` when it is a tenant id; one tenant's names are never a prefix of another's.

    Raises:
        InvalidTenantError: anything outside ``default`` or ``tnt_[0-9a-f]{16}``.
    """
    if not is_tenant_id(tenant):
        raise InvalidTenantError(f"{tenant!r} is not a tenant id.")
    return str(tenant)


def _family(family: Family | str) -> Family:
    return Family(family)


def _revision(revision: int) -> int:
    if isinstance(revision, bool) or not isinstance(revision, int) or not 1 <= revision <= 999:
        raise ContentIndexError(f"{revision!r} is not a revision from 1 to 999.")
    return revision


def physical(family: Family | str, tenant: str, revision: int = 1) -> str:
    """``{family}_{t}_r{rev:03d}``, such as ``assets_tnt_3f9c2a71b0d84e6a_r001``."""
    return f"{_family(family)}_{assert_tenant(tenant)}_r{_revision(revision):03d}"


def _alias_prefix(family: Family, kind: DocumentKind | str | None) -> str:
    if kind is None:
        return family.value
    if family is Family.VECTORS:
        _vector_kind(kind)
        return family.value
    kind = _document_kind(family, kind)
    return SEGMENTS if kind is DocumentKind.SEGMENT else family.value


def read_alias(family: Family | str, tenant: str, kind: DocumentKind | str | None = None) -> str:
    """The read alias of a family, or of one kind: segments read ``segments_{t}_read``."""
    return f"{_alias_prefix(_family(family), kind)}_{assert_tenant(tenant)}{_READ_SUFFIX}"


def write_alias(family: Family | str, tenant: str, kind: DocumentKind | str | None = None) -> str:
    """The write alias of a family, or of one kind: segments write ``segments_{t}_write``."""
    return f"{_alias_prefix(_family(family), kind)}_{assert_tenant(tenant)}{_WRITE_SUFFIX}"


def aliases(family: Family | str, tenant: str) -> dict[str, dict[str, Any]]:
    """Every alias of a family's index, as an index-create ``aliases`` body.

    Only ``segments_{t}_read`` and ``segments_{t}_write`` carry a filter
    (``document_kind: segment``). It is a second line of defence: every request carries
    its own kind term, so nothing relies on it.
    """
    family = _family(family)
    tenant = assert_tenant(tenant)
    out: dict[str, dict[str, Any]] = {
        read_alias(family, tenant): {},
        write_alias(family, tenant): {},
    }
    if family is Family.ASSETS:
        segment_filter = {"filter": {"term": {KIND_FIELD: DocumentKind.SEGMENT.value}}}
        out[read_alias(family, tenant, DocumentKind.SEGMENT)] = deepcopy(segment_filter)
        out[write_alias(family, tenant, DocumentKind.SEGMENT)] = deepcopy(segment_filter)
    return out


def alias_names(family: Family | str, tenant: str, role: AliasRole | str) -> list[str]:
    """The aliases of one role: for assets both the assets and the segments alias."""
    suffix = _READ_SUFFIX if AliasRole(role) is AliasRole.READ else _WRITE_SUFFIX
    return [name for name in aliases(family, tenant) if name.endswith(suffix)]


def family_pattern(family: Family | str, tenant: str | None = None) -> str:
    """``{family}_*``, or ``{family}_{t}_r*`` for one tenant's physical revisions."""
    family = _family(family)
    if tenant is None:
        return f"{family}_*"
    return f"{family}_{assert_tenant(tenant)}_r*"


def parse_name(name: object) -> IndexName | None:
    """The family, tenant and role a content index or alias name carries, or ``None``.

    Fixed prefixes and suffixes are matched; the tenant is matched against its grammar,
    never found by splitting on ``_``.
    """
    if not isinstance(name, str):
        return None
    for family in Family:
        prefix = f"{family}_"
        tenant = tenant_from_name(name, prefix=prefix, suffix_pattern=_REVISION_SUFFIX)
        if tenant is not None:
            return IndexName(name, family, tenant, None, int(name[-3:]))
        for role, suffix in ((AliasRole.READ, _READ_SUFFIX), (AliasRole.WRITE, _WRITE_SUFFIX)):
            tenant = tenant_from_name(name, prefix=prefix, suffix_pattern=suffix)
            if tenant is not None:
                return IndexName(name, family, tenant, role, None)
    for role, suffix in ((AliasRole.READ, _READ_SUFFIX), (AliasRole.WRITE, _WRITE_SUFFIX)):
        tenant = tenant_from_name(name, prefix=f"{SEGMENTS}_", suffix_pattern=suffix)
        if tenant is not None:
            return IndexName(name, Family.ASSETS, tenant, role, None, DocumentKind.SEGMENT)
    return None


def vector_field(ordinal: int, revision: int) -> str:
    """``emb_{ordinal:04d}_r{rev:03d}``: the route ordinal plus the route revision."""
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or not 1 <= ordinal <= 9999:
        raise ContentIndexError(f"{ordinal!r} is not a route ordinal from 1 to 9999.")
    return f"emb_{ordinal:04d}_r{_revision(revision):03d}"


def _vector_kind(kind: object) -> str:
    if not isinstance(kind, str) or _VECTOR_FIELD.fullmatch(kind) is None:
        raise ContentIndexError(f"{kind!r} is not a vector field (emb_NNNN_rNNN).")
    return kind


def _deployment_prefix() -> str:
    prefix = os.environ.get("RESOURCE_PREFIX", "")
    environment = os.environ.get("ENVIRONMENT", "")
    if not prefix or not environment:
        raise ContentIndexError(
            "S3 Vectors index names need RESOURCE_PREFIX and ENVIRONMENT; one is empty."
        )
    return f"{prefix}-{environment}-tvec-"


def s3_vector_index(tenant: str, ordinal: int) -> str:
    """``{prefix}-{env}-tvec-{t'}-{ordinal:04d}``, where ``t'`` writes the tenant's ``_`` as ``-``.

    The deployment prefix keeps the name inside the sweeper's IAM glob (AGENTS.md,
    runtime resource registration, point 3). The name has no revision: a geometry or
    model change takes a new ordinal.

    Raises:
        ContentIndexError: ``RESOURCE_PREFIX`` or ``ENVIRONMENT`` is empty, the ordinal
            is out of range, or the name passes the S3 Vectors limit of 63 characters.
    """
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or not 1 <= ordinal <= 9999:
        raise ContentIndexError(f"{ordinal!r} is not a route ordinal from 1 to 9999.")
    name = f"{_deployment_prefix()}{assert_tenant(tenant).replace('_', '-')}-{ordinal:04d}"
    if len(name) > _S3_INDEX_NAME_MAX:
        raise ContentIndexError(f"{name!r} is longer than {_S3_INDEX_NAME_MAX} characters.")
    return name


def s3_vector_index_pattern(tenant: str | None = None) -> str:
    """``{prefix}-{env}-tvec-*``, or ``{prefix}-{env}-tvec-{t'}-*`` for one tenant."""
    if tenant is None:
        return f"{_deployment_prefix()}*"
    return f"{_deployment_prefix()}{assert_tenant(tenant).replace('_', '-')}-*"


def parse_s3_vector_index(name: object) -> tuple[str, int] | None:
    """``(tenant, ordinal)`` of this deployment's S3 Vectors index name, or ``None``."""
    if not isinstance(name, str):
        return None
    match = re.fullmatch(
        rf"{re.escape(_deployment_prefix())}(?P<tenant>{_S3_TENANT_PATTERN})-(?P<ordinal>\d{{4}})",
        name,
    )
    if match is None:
        return None
    # Tenant ids hold no ``-``, so the only ``-`` in ``t'`` is the one written for ``_``.
    return match.group("tenant").replace("-", "_"), int(match.group("ordinal"))


# ---------------------------------------------------------------------------
# Clauses
# ---------------------------------------------------------------------------


def _document_kind(family: Family, kind: DocumentKind | str) -> DocumentKind:
    try:
        document_kind = DocumentKind(kind)
    except ValueError:
        raise ContentIndexError(f"{kind!r} is not a document kind.") from None
    if document_kind not in FAMILY_KINDS[family]:
        raise ContentIndexError(f"{family} holds no {document_kind} documents.")
    return document_kind


def _kind_term(family: Family, kind: DocumentKind | str) -> tuple[str, str]:
    """``(field, value)`` of the one kind term: ``document_kind``, or ``vector_field``."""
    if family is Family.VECTORS:
        return VECTOR_FIELD, _vector_kind(kind)
    return KIND_FIELD, _document_kind(family, kind).value


def system_clauses(family: Family | str, kind: DocumentKind | str, tenant: str) -> list[dict]:
    """The clauses every read, count, aggregation and by-query operation carries.

    A ``tenant_id`` term and exactly one ``document_kind`` term; for vectors, a
    ``vector_field`` term in its place.
    """
    field, value = _kind_term(_family(family), kind)
    return [{"term": {TENANT_FIELD: assert_tenant(tenant)}}, {"term": {field: value}}]


def lifecycle_clauses(
    family: Family | str, kind: DocumentKind | str
) -> tuple[list[dict], list[dict]]:
    """``(filter, must_not)``: the lifecycle clauses of user-facing reads.

    Excluded statuses, and for entity documents ``lifecycle_state`` not ``merged``. Each
    clause is added only on a kind that carries its field, because a filter on an absent
    field would hide every document.

    Raises:
        ContentIndexError: the kind carries no lifecycle field (relationship,
            entity-embedding and vector documents); apply the lifecycle at hydration.
    """
    family = _family(family)
    field, value = _kind_term(family, kind)
    carried = _LIFECYCLE_FIELDS.get(DocumentKind(value)) if field == KIND_FIELD else None
    if not carried:
        raise ContentIndexError(
            f"{value} documents carry no lifecycle fields; apply the lifecycle clauses "
            "to the documents they hydrate from."
        )
    filters: list[dict] = []
    must_not: list[dict] = []
    if STATUS_FIELD in carried:
        must_not.append({"terms": {STATUS_FIELD: list(EXCLUDED_STATUSES)}})
    if LIFECYCLE_STATE_FIELD in carried:
        must_not.append({"terms": {LIFECYCLE_STATE_FIELD: list(SUPERSEDED_LIFECYCLE)}})
    return filters, must_not


def _bool(filters: list[dict], must_not: list[dict], must: Any = None) -> dict[str, Any]:
    clauses: dict[str, Any] = {"filter": filters}
    if must_not:
        clauses["must_not"] = must_not
    if must is not None:
        clauses["must"] = [must]
    return {"bool": clauses}


def _contains_knn(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(key == "knn" or _contains_knn(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_knn(item) for item in value)
    return False


def scoped_body(
    family: Family | str,
    kind: DocumentKind | str,
    tenant: str,
    body: Mapping[str, Any] | None = None,
    *,
    lifecycle: bool,
) -> dict[str, Any]:
    """``body`` with its query wrapped in the system clauses, and the lifecycle ones if asked.

    A plain query becomes the ``must`` of a ``bool`` whose ``filter`` and ``must_not``
    hold the clauses, so its scoring is kept. In a k-NN body (a top-level ``knn`` query)
    the clauses go inside every ``knn.{field}.filter``, beside any filter the caller
    gave, never in an outer ``bool``: the filter then applies during the k-NN search, so
    pages do not come back short. The caller's body is not modified.

    Raises:
        ContentIndexError: a ``knn`` clause anywhere but the top of the query, where the
            clauses could not reach its filter; a ``knn`` query outside the vectors
            family; or a bad kind, tenant or lifecycle request.
    """
    filters = system_clauses(family, kind, tenant)
    must_not: list[dict] = []
    if lifecycle:
        life_filters, life_must_not = lifecycle_clauses(family, kind)
        filters.extend(life_filters)
        must_not.extend(life_must_not)

    out = deepcopy(dict(body or {}))
    query = out.get("query")
    is_knn = isinstance(query, Mapping) and "knn" in query
    nested = query["knn"] if is_knn else query
    rest = {key: value for key, value in out.items() if key != "query"}
    if (is_knn and len(query) != 1) or _contains_knn(nested) or _contains_knn(rest):
        raise ContentIndexError("A k-NN query must be the whole query, with no nested knn.")
    if is_knn and _family(family) is not Family.VECTORS:
        # Entity embeddings stay in ``entities-vectors-0001`` (design 7.2), so the only
        # k-NN fields in a content index are the vectors family's ``emb_*`` fields.
        raise ContentIndexError(f"A k-NN query belongs to the vectors family, not {family}.")
    if is_knn:
        knn: dict[str, Any] = {}
        for field, spec in query["knn"].items():
            spec = dict(spec)
            caller_filter = spec.get("filter")
            clauses = deepcopy(filters) + ([caller_filter] if caller_filter else [])
            spec["filter"] = _bool(clauses, deepcopy(must_not))
            knn[field] = spec
        out["query"] = {"knn": knn}
    else:
        out["query"] = _bool(filters, must_not, query)
    return out


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def search(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    body: Mapping[str, Any] | None = None,
    lifecycle: bool,
    **params: Any,
) -> dict[str, Any]:
    """Search (or aggregate) one kind through its read alias, with its clauses.

    ``kind`` is a :class:`DocumentKind`, or for vectors the vector field.
    ``lifecycle`` is required, so every caller says whether the read is user-facing.
    """
    scoped = scoped_body(
        family,
        kind,
        tenant,
        body,
        lifecycle=lifecycle,
    )
    return client.search(index=read_alias(family, tenant, kind), body=scoped, **params)


@dataclass(frozen=True)
class MultiSearchTarget:
    """One sub-request of a multi-search: which kind to read, and the body to read with.

    Named rather than passed as a tuple because a caller that transposed ``family`` and
    ``kind`` would get a read that silently matches nothing: the alias would resolve, the
    kind term would be the other kind's, and the response would be an empty page with
    nothing that looks wrong.
    """

    family: Family | str
    kind: DocumentKind | str
    body: Mapping[str, Any] | None = None


def msearch(
    client: Any,
    targets: Sequence[MultiSearchTarget],
    *,
    tenant: str,
    lifecycle: bool,
) -> dict[str, Any]:
    """One ``_msearch`` over several kinds, each body scoped to its own kind.

    The query path's fan-out: a profile declares a channel per kind, and one round
    trip runs them all. Each sub-request gets its OWN header alias and its OWN clauses,
    because a multi-search header is per sub-request and a shared body would be wrong for
    every kind but one.

    **Why this is here rather than composed by the caller.** A caller can build the
    payload itself — alternate ``{"index": read_alias(...)}`` with ``scoped_body(...)`` —
    and the result is correct. What it is not is CHECKABLE: the guard
    over this rule looks for family-named OpenSearch calls outside this module, and a module
    that composes its own payload and calls ``client.msearch`` is indistinguishable, to
    the guard and to a reader, from one that forgot the clauses. The rule is that this
    module is the one path, and a sanctioned shape that lives outside it is an exception
    by another name.

    Returns the raw response. The caller attributes ``responses[i]`` back to
    ``targets[i]``, which is positional and guaranteed: OpenSearch answers a multi-search
    in request order.
    """
    payload: list[Mapping[str, Any]] = []
    for target in targets:
        payload.append({"index": read_alias(target.family, tenant, target.kind)})
        payload.append(
            scoped_body(
                target.family,
                target.kind,
                tenant,
                target.body,
                lifecycle=lifecycle,
            )
        )
    return client.msearch(body=payload)


def open_pit(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    keep_alive: str,
) -> dict[str, Any]:
    """Open a point-in-time view of one kind's read alias, for :func:`search_with_pit`.

    The view covers the alias's index, which every kind of the family shares; the kind
    is validated here and its term is applied by :func:`search_with_pit` on every page.
    """
    _kind_term(_family(family), kind)
    return client.create_pit(index=read_alias(family, tenant, kind), keep_alive=keep_alive)


def search_with_pit(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    pit_id: str,
    keep_alive: str,
    body: Mapping[str, Any] | None = None,
    lifecycle: bool,
) -> dict[str, Any]:
    """A search under a point-in-time view, with the kind's clauses.

    A PIT request carries its own target, so passing ``index`` as well is an error — which
    is the whole reason this exists beside :func:`search` instead of being a parameter of
    it. Without it a caller needing a consistent multi-page scan has to call
    ``scoped_body`` and then ``client.search`` itself, which is correct and
    indistinguishable from forgetting the first half (see :func:`msearch`).

    The one caller is the collections rule evaluator, which reconciles membership
    BIDIRECTIONALLY: a document missed between two pages reads as "no longer matches" and
    removes an asset, so its scan has to come from one view.
    """
    scoped = scoped_body(
        family,
        kind,
        tenant,
        body,
        lifecycle=lifecycle,
    )
    scoped["pit"] = {"id": pit_id, "keep_alive": keep_alive}
    return client.search(body=scoped)


def count(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    query: Mapping[str, Any] | None = None,
    lifecycle: bool,
) -> int:
    """``_count`` of one kind through its read alias, with its clauses."""
    body = {"query": query} if query is not None else None
    scoped = scoped_body(
        family,
        kind,
        tenant,
        body,
        lifecycle=lifecycle,
    )
    response = client.count(index=read_alias(family, tenant, kind), body=scoped)
    return int(response["count"])


def fetch_by_ids(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    ids: Sequence[str],
    lifecycle: bool,
) -> dict[str, dict[str, Any]]:
    """``{_id: _source}`` for the documents among ``ids`` the clauses admit.

    One ``ids`` search on the read alias, never ``mget``, so a cached page cannot render
    a document of another tenant or kind, or a trashed or superseded one. The search is
    issued even when the caller adds no filter of its own. A document that is gone or
    not admitted is omitted, and the caller compares what it asked for with what came
    back.
    """
    unique = list(dict.fromkeys(ids))
    if not unique:
        return {}
    response = search(
        client,
        family,
        kind,
        tenant=tenant,
        body={
            "query": {"ids": {"values": unique}},
            "size": len(unique),
            "track_total_hits": False,
        },
        lifecycle=lifecycle,
    )
    found: dict[str, dict[str, Any]] = {}
    for hit in (response.get("hits") or {}).get("hits") or []:
        source = hit.get("_source")
        if isinstance(source, dict):
            found[str(hit.get("_id"))] = source
    return found


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WriteTarget:
    """Where one kind's documents of one tenant are written.

    Attributes:
        index: The write alias of the kind, or a physical revision while a rebuild runs
            (in-place updates also reach ``r{n}`` by its physical name).
        family: The family.
        tenant: The tenant every document must carry.
        kind: The document kind, or for vectors the vector field.
    """

    index: str
    family: Family
    tenant: str
    kind: str


def resolve_write_target(
    family: Family | str,
    tenant: str,
    kind: DocumentKind | str,
    *,
    revision: int | None = None,
) -> WriteTarget:
    """The write target of one kind: its write alias, or ``revision``'s physical index."""
    family = _family(family)
    _field, value = _kind_term(family, kind)
    index = (
        write_alias(family, tenant, kind)
        if revision is None
        else physical(family, tenant, revision)
    )
    return WriteTarget(index=index, family=family, tenant=assert_tenant(tenant), kind=value)


def assert_document_matches(target: WriteTarget, document: Mapping[str, Any]) -> None:
    """Refuse a document that does not belong to ``target``.

    Its ``document_kind`` (for vectors, its ``vector_field``) must be the target's kind,
    and its ``tenant_id`` the target's tenant.

    Raises:
        DocumentMismatchError: either differs or is missing.
    """
    field = VECTOR_FIELD if target.family is Family.VECTORS else KIND_FIELD
    if document.get(field) != target.kind:
        raise DocumentMismatchError(
            f"{field} {document.get(field)!r} does not belong to {target.index} ({target.kind})."
        )
    if document.get(TENANT_FIELD) != target.tenant:
        raise DocumentMismatchError(
            f"tenant_id {document.get(TENANT_FIELD)!r} does not belong to {target.index}."
        )


def _write_index(
    family: Family | str, tenant: str, kind: DocumentKind | str, revision: int | None
) -> str:
    return resolve_write_target(family, tenant, kind, revision=revision).index


def delete_by_query(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    body: Mapping[str, Any],
    revision: int | None = None,
    **params: Any,
) -> dict[str, Any]:
    """``delete_by_query`` of one kind through its write alias or ``revision``, with its clauses."""
    scoped = scoped_body(family, kind, tenant, body, lifecycle=False)
    index = _write_index(family, tenant, kind, revision)
    return client.delete_by_query(index=index, body=scoped, **params)


def update_by_query(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    body: Mapping[str, Any] | None = None,
    revision: int | None = None,
    **params: Any,
) -> dict[str, Any]:
    """``update_by_query`` of one kind through its write alias or ``revision``, with its clauses."""
    scoped = scoped_body(family, kind, tenant, body, lifecycle=False)
    index = _write_index(family, tenant, kind, revision)
    return client.update_by_query(index=index, body=scoped, **params)


def reindex(
    client: Any,
    family: Family | str,
    kind: DocumentKind | str,
    *,
    tenant: str,
    from_revision: int,
    to_revision: int,
    **params: Any,
) -> dict[str, Any]:
    """``_reindex`` one kind from ``r{from}`` into ``r{to}``.

    ``op_type: create`` with ``conflicts: proceed``: after the write alias moved, only
    the indexers write ``r{to}``, so a document already there is newer than its copy.
    """
    scoped = scoped_body(family, kind, tenant, None, lifecycle=False)
    body = {
        "source": {"index": physical(family, tenant, from_revision), "query": scoped["query"]},
        "dest": {"index": physical(family, tenant, to_revision), "op_type": "create"},
        "conflicts": "proceed",
    }
    return client.reindex(body=body, **params)


# ---------------------------------------------------------------------------
# Admin helpers
# ---------------------------------------------------------------------------


def _target(family: Family | str, tenant: str, revision: int | None) -> str:
    return write_alias(family, tenant) if revision is None else physical(family, tenant, revision)


def _one_index(response: Mapping[str, Any], what: str) -> Mapping[str, Any]:
    if len(response) != 1:
        raise ContentIndexError(f"{what} answered for {len(response)} indexes, not one.")
    return next(iter(response.values()))


def alias_exists(
    client: Any, family: Family | str, tenant: str, role: AliasRole | str = AliasRole.WRITE
) -> bool:
    """Whether the family alias of ``role`` exists (the reconcile checks the write alias).

    Scoped with ``index=`` to the tenant's own revisions, as ``delete_aliases`` scopes its
    alias operation and for the same reason: an alias name in ``_alias/{name}`` names no
    INDEX, so on this engine the security plugin resolves the request to every index in
    the domain and evaluates ``indices:admin/aliases*`` against ``*`` (the same rule applies to
    ``_cat/shards`` and the capacity guard). A reconcile role
    holds its own family patterns and never ``*``, so the unscoped form is a 403 on the
    FIRST call of step 2 — and a HEAD carries no response body, so it arrives as a bare
    ``AuthorizationException(403, '')`` naming nothing.

    Measured on OpenSearch 3.3 with the deployed ``vectors`` role body: unscoped
    ``HEAD /_alias/{write}`` answers 403 with a zero-byte body whether or not the index
    exists (``*`` keeps resolving to indexes outside the grant), while the scoped form
    answers 404 before the index exists — which is the ``False`` step 2 wants — and 200
    after. So this is not a bootstrap-only refusal; it is every run.
    """
    name = (read_alias if AliasRole(role) is AliasRole.READ else write_alias)(family, tenant)
    return bool(client.indices.exists_alias(index=family_pattern(family, tenant), name=name))


def create_index(
    client: Any,
    family: Family | str,
    tenant: str,
    body: Mapping[str, Any],
    *,
    revision: int = 1,
    with_aliases: bool,
) -> dict[str, Any]:
    """Create ``{family}_{t}_r{rev}`` in one call with the owner's settings and mappings.

    ``with_aliases`` adds every alias of the family (``r001``). A rebuild's
    ``r{n+1}`` is created without them, and its aliases are moved later.

    Raises:
        ContentIndexError: ``body`` names aliases; only this module names them.
    """
    if "aliases" in body:
        raise ContentIndexError("The index body names aliases; content_indexes adds them.")
    request = deepcopy(dict(body))
    if with_aliases:
        request["aliases"] = aliases(family, tenant)
    return client.indices.create(index=physical(family, tenant, revision), body=request)


def delete_index(client: Any, family: Family | str, tenant: str, revision: int) -> dict[str, Any]:
    """Delete one physical revision."""
    return client.indices.delete(index=physical(family, tenant, revision))


def delete_aliases(client: Any, family: Family | str, tenant: str) -> dict[str, Any]:
    """Delete every alias of the family from the tenant's physical revisions."""
    names = ",".join(aliases(family, tenant))
    return client.indices.delete_alias(index=family_pattern(family, tenant), name=names)


def get_mapping(
    client: Any, family: Family | str, tenant: str, *, revision: int | None = None
) -> dict[str, Any]:
    """The ``mappings`` of the index the write alias names, or of ``revision``."""
    response = client.indices.get_mapping(index=_target(family, tenant, revision))
    return dict(_one_index(response, "GET _mapping").get("mappings") or {})


def put_mapping(
    client: Any,
    family: Family | str,
    tenant: str,
    body: Mapping[str, Any],
    *,
    revision: int | None = None,
) -> dict[str, Any]:
    """``PUT _mapping`` on the index the write alias names, or on ``revision``."""
    return client.indices.put_mapping(index=_target(family, tenant, revision), body=dict(body))


def get_field_mapping(
    client: Any,
    family: Family | str,
    tenant: str,
    fields: Iterable[str],
    *,
    kind: DocumentKind | str | None = None,
) -> dict[str, dict[str, Any]]:
    """``{field: mapping}`` for the ``fields`` the read alias maps; unmapped ones are absent.

    ``GET {read alias}/_mapping/field/{path}`` is how ``derive_bindings`` tells a
    ``pending`` binding from a mapped one.
    """
    names = list(fields)
    if not names:
        return {}
    response = client.indices.get_field_mapping(
        fields=",".join(names), index=read_alias(family, tenant, kind)
    )
    mappings = _one_index(response, "GET _mapping/field").get("mappings") or {}
    return {
        field: dict(entry["mapping"])
        for field, entry in mappings.items()
        if isinstance(entry, Mapping) and entry.get("mapping")
    }


def put_settings(
    client: Any,
    family: Family | str,
    tenant: str,
    settings: Mapping[str, Any],
    *,
    revision: int | None = None,
) -> dict[str, Any]:
    """Update dynamic index settings, such as ``index.mapping.total_fields.limit``."""
    return client.indices.put_settings(index=_target(family, tenant, revision), body=dict(settings))


def move_aliases(
    client: Any,
    family: Family | str,
    tenant: str,
    *,
    to_revision: int,
    roles: Iterable[AliasRole | str],
) -> dict[str, Any]:
    """Point the family's aliases of ``roles`` at ``r{to}``, atomically, in one ``_aliases`` call.

    Each alias is removed from whichever of the tenant's revisions holds it and added to
    ``r{to}`` with its filter, so a resumed rebuild repeats the call safely (including
    the abandon path).
    """
    names = sorted({name for role in roles for name in alias_names(family, tenant, role)})
    if not names:
        raise ContentIndexError("move_aliases needs at least one alias role.")
    definitions = aliases(family, tenant)
    target = physical(family, tenant, to_revision)
    actions: list[dict[str, Any]] = [
        {"remove": {"index": family_pattern(family, tenant), "aliases": names}}
    ]
    actions.extend({"add": {"index": target, "alias": name, **definitions[name]}} for name in names)
    return client.indices.update_aliases(body={"actions": actions})


def forcemerge(
    client: Any, family: Family | str, tenant: str, *, revision: int | None = None, **params: Any
) -> dict[str, Any]:
    """``_forcemerge`` the index the write alias names, or ``revision`` (field retirement)."""
    return client.indices.forcemerge(index=_target(family, tenant, revision), **params)


def task_status(client: Any, task_id: str) -> dict[str, Any]:
    """``GET _tasks/{id}``: the state of a backfill, ``_reindex`` or by-query task."""
    return client.tasks.get(task_id=task_id)


def list_indexes(client: Any, family: Family | str, tenant: str | None = None) -> list[IndexName]:
    """The physical indexes of a family, or of one tenant's family, sorted by name.

    Only names that parse back to a tenant are returned, so a stray index matching the
    pattern is never mistaken for a tenant's.
    """
    family = _family(family)
    rows = client.cat.indices(
        index=family_pattern(family, tenant), format="json", h="index", expand_wildcards="all"
    )
    found: list[IndexName] = []
    for row in rows or []:
        parsed = parse_name(row.get("index") if isinstance(row, Mapping) else None)
        if parsed is None or parsed.role is not None or parsed.family is not family:
            continue
        if tenant is not None and parsed.tenant != tenant:
            continue
        found.append(parsed)
    return sorted(found, key=lambda parsed: parsed.name)

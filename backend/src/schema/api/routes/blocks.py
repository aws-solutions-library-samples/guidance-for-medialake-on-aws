"""The block routes (second resource family).

Six operations: ``GET``/``POST /v1/schemas/blocks``,
``GET``/``PATCH /v1/schemas/blocks/{blockId}``, and
``GET``/``PATCH /v1/schemas/blocks/{blockId}/config``.

This family is where the two foundations built ahead of the routes actually get used, which
is the point of having built them: ``domain.lifecycle`` drives the block's
``active -> deprecated -> archived`` progression from the frozen contract, and
``preconditions`` enforces ``If-Match`` on the config PATCH. Neither is re-implemented
here, so neither can drift from the contract that gates it.

**Like ``fields``, this family validates no instances.** Nothing here reads or writes the
compiled-artifact path.

**Three immutability boundaries, and they are different in kind:**

* ``namespace`` is immutable because it **is** the identity — the ``_block`` stamp,
  the grant vocabulary, storage keys and mapping paths are all built from it. There is no
  rename operation, so a submitted ``namespace`` is ``SCHEMA-044`` rather than a no-op.
* ``plane`` is immutable because it is **intrinsic**: it decides storage shape, index,
  whether a ``granularityPolicy`` is required, and which ``document_kind`` is emitted. A
  block is asset-plane XOR segment-plane, and changing it is a different block.
* ``status`` is mutable but only along the contract's transitions. It arrives through the
  same ``PATCH`` as the presentation attributes, which is why the handler separates "is this
  attribute editable" from "is this transition legal" — conflating them would let a legal
  attribute carry an illegal value.

**The config is a separate resource for a reason.** ``promotionPolicy``, ``aliasPolicy`` and
``versioningEnabled`` govern **instance metadata** versioning — the ``MetaVersion`` plane —
never the block's own schema lifecycle. Keeping them off the ``Block`` record is what
stops ``major`` (the schema version) and ``MetaVersion`` (the instance value's version) from
both being called "version". Its resolver is **fail-closed**: an authoritative 404 means
ungoverned, and anything else fails closed to ``candidate``.

"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app import app
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from domain.applies_to import (
    EXTENSION_NAMESPACE_PATTERN,
    is_extension,
    validate_applies_to,
)
from domain.errors import (
    BlockAttributeImmutableError,
    LooseBlobOnClosedBlockError,
    NotDeletableError,
    OntologyNamespaceFormatError,
    SchemaNotFoundError,
    SchemaValidationError,
)
from domain.events import (
    BlockArchived,
    BlockDeprecated,
    BlockPresentationUpdated,
    BlockSettingsUpdated,
)
from domain.identifiers import BLOCK_PREFIX, resolve_supplied_id
from domain.indexing import INDEX_FLAGS, merge_indexing
from domain.lifecycle import LIFECYCLE_BLOCK, assert_transition_legal
from domain.live_version import live_major, live_row_of_major, live_version
from domain.namespace import assert_versioning_writemode_consistent
from domain.origin_fence import assert_tenant_may_mutate, owning_tenant_for
from domain.presentation import (
    assert_display_fields_exist,
    assert_field_jobs_allowed,
    assert_field_jobs_resolve,
    assert_presentation_within_budget,
    assert_type_presentation_scope,
    type_presentation_fields_present,
)
from domain.records import (
    Block,
    BlockConfig,
    IndexFlags,
    Presentation,
    PromotionPolicy,
    VariantOf,
)
from domain.vocabulary import (
    GOVERNED_PLANE_SCOPES,
    ONTOLOGY_NAMESPACE_PATTERN,
    ONTOLOGY_SCOPES,
    BlockStatus,
    Origin,
    Plane,
    Scope,
    VersionStatus,
)
from infra.constants import SYSTEM_TENANT_ID, TABLE_NAME_ENV_VAR
from infra.events import publish_recorded
from infra.events import record as record_event
from infra.record_repository import RecordRepository
from paging import (
    decode_offset,
    multi_value_param,
    offset_page,
    page_size_param,
    query_values,
    sort_items,
    sort_param,
)
from preconditions import assert_if_match, compute_etag
from pydantic import ConfigDict, ValidationError

from models import BlockPresentationRequest, granularity_policy_wire
from permissions import has_platform_schema_authority, require_tenant_schema_admin_authority
from shared_utilities import get_current_context
from shared_utilities.api_helpers import (
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import DependencyUnavailableError, MediaLakeError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = RecordRepository(os.environ.get(TABLE_NAME_ENV_VAR, ""))

#: Attributes a ``PATCH`` may never carry. Listed rather than derived as "everything not
#: mutable": a NEW attribute should default to being refused, and deriving the set the other
#: way defaults it to accepted — which is how an immutable attribute becomes editable by
#: being added.
_IMMUTABLE_ATTRIBUTES = frozenset(
    {"namespace", "plane", "blockId", "origin", "ownerTenantId", "isOutputContract"}
)

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 200


class CreateBlockRequest(BaseRequest):
    """``POST /v1/schemas/blocks`` body.

    ``applies_to`` is the block's applies-to setting (see :mod:`domain.applies_to`). On an
    entity block a non-empty list makes the block an **extension** of the named types: it
    defines no type, and that is fixed at create.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    block_id: str | None = None
    namespace: str
    plane: str
    #: Which family this block serves. Defaults to ``asset`` so every existing caller is
    #: unchanged; ``entity``, ``collection`` and ``relationship`` are the three that were
    #: in the vocabulary with no way to ask for them.
    scope: str = "asset"
    display_name: str = ""
    description: str = ""
    is_output_contract: bool = False
    applies_to: list[str] | None = None
    presentation: dict[str, Any] | None = None
    #: ``{"blockId": ..., "method": ...}`` — declares this block a method-variant
    #: (producer lane) of a canonical block on the same plane and scope.
    variant_of: VariantOfRequest | None = None


class VariantOfRequest(BaseRequest):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    block_id: str
    method: str


class CopyBlockRequest(BaseRequest):
    """``POST /v1/schemas/blocks/{blockId}/copy`` body.

    A namespace is identity (storage, grants, mappings) and cannot be renamed; this is
    the sanctioned path: a NEW block at the new namespace, carrying the source's shape
    as a draft major, and the source marked superseded. ``copy_data`` is accepted for
    forward compatibility and must be false until the asset-side copy job exists.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    namespace: str
    display_name: str | None = None
    copy_data: bool = False


class UpdateBlockRequest(BaseRequest):
    """``PATCH /v1/schemas/blocks/{blockId}`` body — mutable attributes only."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    display_name: str | None = None
    description: str | None = None
    presentation: dict[str, Any] | None = None
    status: str | None = None


class UpdateBlockConfigRequest(BaseRequest):
    """``PATCH /v1/schemas/blocks/{blockId}/config`` body.

    Every field optional so a caller can change one policy without restating the rest — but
    ``extra="forbid"`` still applies, because a misspelled policy key would otherwise be a
    200 that changed nothing, and governance silently not applying is the failure mode this
    resource exists to prevent.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    versioning_enabled: bool | None = None
    promotion_policy: dict[str, Any] | None = None
    alias_policy: str | None = None
    applies_to: list[str] | None = None
    #: ``{field name: {searchable|filterable|sortable: true}}``. Merged into the stored map;
    #: turn-on only (``SCHEMA-077`` to ``SCHEMA-079``). Validated by :func:`domain.indexing`.
    indexing: dict[str, dict[str, Any]] | None = None
    #: Index every loose key of an open block as one word-search blob (``SCHEMA-080``).
    loose_blob_index: bool | None = None


def _parse_presentation(payload: dict[str, Any]) -> Presentation:
    """A validated :class:`Presentation` from an authored payload, or a 422.

    Through :class:`BlockPresentationRequest` — closed and bounded — rather than
    ``Presentation(**payload)`` directly, because the record is
    ``extra="ignore"``: the old direct construction silently DROPPED every
    type-default field an author or template supplied, which is the defect that
    starved every imported entity type of its labels, card columns and header
    bindings. A closed model turns that silent loss into an error the author
    sees.
    """
    try:
        parsed = BlockPresentationRequest.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ())) or "presentation"
        raise SchemaValidationError(
            f"presentation.{location}: {first.get('msg', 'validation failed')}",
            field="presentation",
        ) from exc
    return Presentation(**parsed.model_dump())


def _merge_presentation(stored: Presentation, payload: dict[str, Any]) -> Presentation:
    """The stored presentation with ONLY the submitted keys replaced.

    ``exclude_unset`` is the merge semantics: a PATCH sending only ``icon`` must
    not clear ``group``, ``levels`` — or ``titleField`` and ``listColumns``,
    which the old dict-merge preserved only by accident of never having stored
    them at all.
    """
    try:
        parsed = BlockPresentationRequest.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ())) or "presentation"
        raise SchemaValidationError(
            f"presentation.{location}: {first.get('msg', 'validation failed')}",
            field="presentation",
        ) from exc
    merged = stored.model_dump()
    merged.update(parsed.model_dump(exclude_unset=True))
    return Presentation(**merged)


def _presentation_reference_names(tenant_id: str, block: Block) -> set[str] | None:
    """The wire field names a presentation pointer may reference right now.

    The UNION of the latest ACTIVE major's references and the latest DRAFT's, or
    ``None`` when the block has no versions at all — a block with no field set has
    nothing to resolve against, and publish is authoritative regardless (the same
    lifecycle the granularity roles follow).

    ## Why the union, and not either one alone

    Presentation lives on the mutable block, so it has no version axis: one record
    serves the major readers currently resolve AND the major being authored. Both
    single-pool answers are wrong in a way the union is not.

    **Draft only** — what this function did first — rejects a pointer that is valid
    for every live reader. An author whose draft drops a field can no longer correct
    the label on the page that is actually being served, which is a live edit blocked
    by an unpublished change.

    **Active only** deadlocks a field rename across majors: the new pointer cannot be
    set before the major that declares it is published, and publish then refuses the
    OLD pointer because it no longer resolves — so neither order completes.

    The union accepts a pointer that resolves in either, which leaves exactly one
    transient window: a pointer valid only in the draft is projected to readers before
    that draft publishes. That window degrades rather than breaks, and it degrades
    along a path this codebase already relies on — ``headerBindings`` falls
    ``titleField`` → ``entity.name`` → the type label, and a missed ``listColumns``
    entry renders its slot empty rather than failing the card. Publish then re-checks
    the pointers against the published snapshot, so the window cannot outlive the
    draft it came from.
    """
    pools = _presentation_reference_pools(tenant_id, block)
    if pools is None:
        return None
    return {name for pool in pools for name in pool}


def _presentation_reference_pools(
    tenant_id: str, block: Block, *, with_types: bool = False
) -> list[dict[str, str | None]] | None:
    """The block's live major and its latest draft as ``{field name: declared type}`` maps.

    ``None`` when the block has no versions at all (see :func:`_presentation_reference_names`).
    The types are read only when ``with_types`` is set, which is when a submitted list holds a
    job, so an edit that holds none costs no field read: a published major carries its types on
    the ``field_snapshot`` already on the row, and a draft's references are resolved with one
    read per field. A name whose field cannot be read has the type ``None`` and passes the type
    check, which publish re-runs against the frozen snapshot.
    """
    versions = _repository.list_block_versions(tenant_id, block.block_id)
    live = live_version(versions)
    draft = _repository.get_draft(tenant_id, block.block_id)
    pool = [row for row in (live, draft) if row is not None]
    if not pool:
        return None
    pools: list[dict[str, str | None]] = []
    for version in pool:
        known = {f.field_id: str(f.type) for f in version.field_snapshot} if with_types else {}
        entry: dict[str, str | None] = {}
        for reference in version.fields:
            declared = known.get(reference.field_id)
            if with_types and declared is None:
                field = _repository.get_field(tenant_id, reference.field_id)
                declared = str(field.type) if field is not None else None
            entry[reference.name] = declared
        pools.append(entry)
    return pools


def _serialize(block: Block) -> dict[str, Any]:
    """A ``Block`` in the contract's wire shape.

    Key-by-key rather than a blanket dump, for the same reason the field routes do it: the
    response cannot then grow an attribute the contract does not declare, which would be a
    contract break nobody authored.
    """
    return {
        "blockId": block.block_id,
        "namespace": block.namespace,
        "displayName": block.display_name,
        "description": block.description,
        "plane": str(block.plane),
        "scope": str(block.scope),
        "origin": str(block.origin),
        "ownerTenantId": block.owner_tenant_id,
        "status": str(block.status),
        "isOutputContract": block.is_output_contract,
        "latestMajor": block.latest_major,
        # The whole presentation record, not just icon/color: `group`, `order` and
        # `levels` are consumed by the marker-bar and tree renderers, and a
        # response that dropped them would make the UI look mis-configured.
        "presentation": block.presentation.model_dump(by_alias=True, exclude_none=False),
        "nameRevision": block.name_revision,
        "previousDisplayNames": list(block.previous_display_names),
        "variantOf": (
            {"blockId": block.variant_of.block_id, "method": block.variant_of.method}
            if block.variant_of
            else None
        ),
        "supersedes": block.supersedes,
        "supersededBy": block.superseded_by,
        "createdAt": block.created_at,
        "updatedAt": block.updated_at,
    }


def _serialize_config(config: BlockConfig) -> dict[str, Any]:
    return {
        "versioningEnabled": config.versioning_enabled,
        "promotionPolicy": {
            "writeMode": config.promotion_policy.write_mode,
            "confidenceThreshold": config.promotion_policy.confidence_threshold,
            "requireCompliant": config.promotion_policy.require_compliant,
            "requireDistinctPromoter": config.promotion_policy.require_distinct_promoter,
        },
        "aliasPolicy": config.alias_policy,
        "appliesTo": list(config.applies_to),
        "indexing": {
            name: {flag: bool(getattr(flags, flag)) for flag in INDEX_FLAGS}
            for name, flags in sorted(config.indexing.items())
        },
        "looseBlobIndex": config.loose_blob_index,
    }


def _next_index_settings(
    block: Block,
    current: BlockConfig,
    body: UpdateBlockConfigRequest,
    write_tenant: str,
) -> tuple[dict[str, IndexFlags], bool]:
    """The ``indexing`` map and ``loose_blob_index`` a config PATCH leaves in place.

    Both are checked against the block's LIVE version: ``indexing`` may only name its fields and
    only what their type allows, and never turns a flag off; the loose-blob switch is refused
    (``SCHEMA-080``) on a block whose live version is not open. Turning the switch OFF is always
    allowed: the ``_loose`` path stays in the mapping, so nothing is lost.
    """
    if body.indexing is None and body.loose_blob_index is None:
        return dict(current.indexing), current.loose_blob_index
    live = live_version(_repository.list_block_versions(write_tenant, block.block_id))
    indexing = dict(current.indexing)
    if body.indexing is not None:
        indexing = merge_indexing(
            current=current.indexing,
            submitted=body.indexing,
            references=live.fields if live else [],
            snapshot=live.field_snapshot if live else [],
        )
    loose = current.loose_blob_index
    if body.loose_blob_index is not None:
        if body.loose_blob_index and not (live is not None and live.open):
            raise LooseBlobOnClosedBlockError(
                f"{block.namespace!r} is not an open block with a live version, so it holds no "
                "loose keys to index. Open the block in a new version first (SCHEMA-080)."
            )
        loose = body.loose_blob_index
    return indexing, loose


def _index_affecting_changes(before: BlockConfig, after: BlockConfig) -> list[str]:
    """Which settings that reach an index or a reader moved: ``applies_to``, ``indexing``,
    ``loose_blob_index``. Governance (write mode, promotion policy, alias policy) and display
    text are not among them, so changing only those announces nothing."""
    changed = []
    if after.indexing != before.indexing:
        changed.append("indexing")
    if after.loose_blob_index != before.loose_blob_index:
        changed.append("loose_blob_index")
    if after.applies_to != before.applies_to:
        changed.append("applies_to")
    return changed


def _next_applies_to(block: Block, current: BlockConfig, submitted: list[str] | None) -> list[str]:
    """The ``applies_to`` a config PATCH leaves in place, validated by the block's scope.

    Changed in place and never blocking a write. The one refusal beyond validation: whether an
    entity block **defines a type or extends one** is fixed at create, so its list may not move
    between empty and non-empty (SCHEMA-044). Moving it would turn a type into an extension (its
    type row would have no owner) or an extension into a type (its fields would leave every
    type they extended).
    """
    if submitted is None:
        return list(current.applies_to)
    cleaned = validate_applies_to(block.scope, submitted)
    if str(block.scope) == str(Scope.ENTITY) and bool(cleaned) != bool(current.applies_to):
        raise BlockAttributeImmutableError(
            "Whether an entity block defines a type or extends one is fixed when it is created: "
            "appliesTo cannot move between empty and non-empty. Create a new block instead "
            "(SCHEMA-044)."
        )
    return cleaned


def _page_size() -> int:
    """``pageSize``: default 50, clamped to 200; 0, negative or non-integer is a 422."""
    return page_size_param(
        app.current_event.get_query_string_value("pageSize"),
        default=_DEFAULT_PAGE_SIZE,
        maximum=_MAX_PAGE_SIZE,
    )


#: ``GET /schemas/blocks?sort=`` keys. ``blockId`` is the tie-break.
_BLOCK_SORT_KEYS = {
    "namespace": lambda b: b.namespace,
    "displayName": lambda b: b.display_name or "",
    "status": lambda b: str(b.status),
    "latestMajor": lambda b: b.latest_major,
}


def _resolvable_major(majors: list[tuple[int, str]]) -> int | None:
    """The newest live major: the highest ``active`` one, else the highest ``deprecated`` one.

    One rule for every reader, kept in :func:`domain.live_version.live_major`; this is the
    list route's name for it over ``(major, status)`` pairs a list read already holds.
    """
    return live_major(majors)


def _block_etag(block: Block) -> str:
    """The ETag ``GET`` returns and an optional ``If-Match`` on ``PATCH`` is checked against.

    Over the stored record's serialization only. ``resolvableMajor`` is derived from the
    block's majors, not stored on the block, so it is left out: a publish moves
    ``latestMajor`` (and the stored revision), which already changes this value.
    """
    return compute_etag(_serialize(block))


def _write_tenant(record: object, caller_tenant_id: str) -> str:
    """The partition an edit of ``record`` must land in.

    A platform admin editing the seeded catalog writes to the SYSTEM partition, not to its own
    tenant. Writing to its own creates a shadow only that tenant sees, so one tenant silently
    gets a different definition of a shared record. See
    :func:`domain.origin_fence.owning_tenant_for`.
    """
    return owning_tenant_for(
        record, caller_tenant_id=caller_tenant_id, system_tenant_id=SYSTEM_TENANT_ID
    )


def _assert_ontology_namespace(scope: str, namespace: str) -> None:
    """Refuse an entity/relationship namespace that is not ``{scope}.{kebab-name}`` (SCHEMA-069).

    Asset and collection namespaces are storage shapes and stay free-form. An ontology
    block's namespace becomes a type id in the Entity Service, which drops the qualifier,
    so the qualifier must be the block's own scope and the rest one kebab-case token.
    """
    if scope not in ONTOLOGY_SCOPES:
        return
    if not namespace.startswith(f"{scope}.") or not ONTOLOGY_NAMESPACE_PATTERN.fullmatch(namespace):
        raise OntologyNamespaceFormatError(
            f"a {scope}-scope block's namespace must be '{scope}.' followed by one kebab-case "
            f"name, such as '{scope}.part-of' (got '{namespace}'). The Entity Service derives "
            "the type id by dropping the qualifier."
        )


def _assert_namespace_for_kind(scope: str, namespace: str, *, extension: bool) -> None:
    """The namespace rule for a block that defines a type, or the one for an extension.

    The ontology rule (SCHEMA-069) applies only to an entity or relationship block that
    **defines a type**: the Entity Service derives the type id from the namespace. An
    extension defines no type, so it takes a free-form two-part name instead, which may not
    start with an ontology qualifier.
    """
    if extension:
        if not EXTENSION_NAMESPACE_PATTERN.fullmatch(namespace):
            raise SchemaValidationError(
                f"an extension block's namespace must be two lower-case names joined by a dot, "
                f"such as 'acme.credits' (got '{namespace}'), and may not start with 'entity.' "
                "or 'relationship.'.",
                field="namespace",
            )
        return
    _assert_ontology_namespace(scope, namespace)


def _load_block(tenant_id: str, block_id: str) -> Block:
    block = _repository.get_block(tenant_id, block_id)
    if block is None:
        raise SchemaNotFoundError(f"No block {block_id!r} in this tenant.")
    return block


def _load_block_for_mutation(context: Any, block_id: str) -> Block:
    """Load a block a caller is about to CHANGE, refusing a tenant edit of a system one.

    The fourteen catalog blocks are system-owned and shared by every tenant. Reading them is
    the point; editing one would land a tenant-partition row that shadows the platform record
    for that tenant alone, and the platform would lose the guarantee that a system block means
    the same thing everywhere — which is what makes platform field additions unconditionally
    safe. See :func:`domain.origin_fence.assert_tenant_may_mutate`.
    """
    block = _load_block(context.tenant_id, block_id)
    assert_tenant_may_mutate(
        block,
        record_kind="block",
        record_id=block_id,
        has_platform_authority=has_platform_schema_authority(context),
    )
    return block


@app.get("/schemas/blocks")
def list_blocks():
    """List blocks. ``200`` / ``422``. Auth: ``schemas:read``.

    Filters ``status``, ``origin``, ``plane`` and ``scope`` each take one value or several
    comma-separated (OR within a parameter, AND across parameters); an unknown value is a
    422 naming the allowed ones. ``search`` is a case-insensitive substring of the namespace
    or the display name. ``sort`` is ``namespace``, ``displayName``, ``status`` or
    ``latestMajor``, optionally ``-``-prefixed; absent, the order is the repository's
    (tenant blocks, then unshadowed system blocks).

    Every item carries ``resolvableMajor``. The majors come from two paged GSI reads for
    the whole listing (tenant and system), not one query per block.
    """
    context = get_current_context()
    page_size = _page_size()
    event = app.current_event
    sort = sort_param(event.get_query_string_value("sort"), _BLOCK_SORT_KEYS)
    statuses = multi_value_param(
        "status", query_values(event, "status"), [str(s) for s in BlockStatus]
    )
    planes = multi_value_param("plane", query_values(event, "plane"), [str(p) for p in Plane])
    scopes = multi_value_param("scope", query_values(event, "scope"), [str(s) for s in Scope])
    origins = multi_value_param("origin", query_values(event, "origin"), [str(o) for o in Origin])

    # One status is still pushed into the repository as a GSI1SK prefix; several are
    # filtered after one unfiltered read.
    single_status = next(iter(statuses)) if statuses and len(statuses) == 1 else None
    blocks = _repository.list_blocks(context.tenant_id, status=single_status)
    if statuses:
        blocks = [b for b in blocks if str(b.status) in statuses]
    if planes:
        blocks = [b for b in blocks if str(b.plane) in planes]
    if scopes:
        blocks = [b for b in blocks if str(b.scope) in scopes]
    if origins:
        blocks = [b for b in blocks if str(b.origin) in origins]

    search = (event.get_query_string_value("search") or "").strip().lower()
    if search:
        # Namespace AND display name: the namespace is what a query is written against, so
        # searching only the label would hide the thing most callers are looking for.
        blocks = [
            b
            for b in blocks
            if search in b.namespace.lower() or search in (b.display_name or "").lower()
        ]

    blocks = sort_items(blocks, sort, _BLOCK_SORT_KEYS, tiebreak=lambda b: b.block_id)

    page, next_cursor, has_more = offset_page(
        blocks,
        offset=decode_offset(event.get_query_string_value("cursor")),
        page_size=page_size,
    )
    majors = _repository.list_block_version_statuses(context.tenant_id) if page else {}
    return paginated_response(
        [
            {**_serialize(b), "resolvableMajor": _resolvable_major(majors.get(b.block_id, []))}
            for b in page
        ],
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        app=app,
        convert_case=False,
    )


@app.post("/schemas/blocks")
def create_block():
    """Create a block. ``201`` / ``409``.

    Auth: ``schemas:create``; a supplied id in the system partition additionally needs
    platform authority.

    **The namespace claim, the block and an extension's first config row are one transaction.**
    The claim row's primary key *is* the uniqueness constraint — DynamoDB has no unique
    secondary key — so a claim that loses the race cancels the whole write and leaves no
    orphan block, and a failure on the config leaves no claim and no block.
    """
    context = get_current_context()
    body = parse_request_body(app, CreateBlockRequest)

    try:
        plane = Plane(body.plane)
    except ValueError:
        raise SchemaValidationError(
            f"plane {body.plane!r} is not one of {[str(p) for p in Plane]}. `whole` and "
            "`representation` are not planes.",
            field="plane",
        ) from None

    try:
        scope = Scope(body.scope)
    except ValueError:
        raise SchemaValidationError(
            f"scope {body.scope!r} is not one of {[str(s) for s in Scope]}.",
            field="scope",
        ) from None

    # The pair, not the two values independently. `GOVERNED_PLANE_SCOPES` has sat declared
    # and unenforced since the original design, which is why an entity-scoped block could be created
    # on the SEGMENT plane — a shape with no meaning, since the segment plane is defined by
    # a platform-injected timerange and a granularity policy that only assets have.
    if (scope, plane) not in GOVERNED_PLANE_SCOPES:
        allowed = sorted(f"{sc}+{pl}" for sc, pl in GOVERNED_PLANE_SCOPES)
        raise SchemaValidationError(
            f"scope {body.scope!r} cannot sit on plane {body.plane!r}. Valid pairs: {allowed}. "
            "Only the asset scope has a segment plane — a relationship observed at several "
            "times says so with an array-of-timecode field, not by becoming a span.",
            field="scope",
        )

    namespace = body.namespace.strip()
    if not namespace:
        raise SchemaValidationError("namespace must be non-empty.", field="namespace")

    # An ONTOLOGY block's namespace must carry its family qualifier: `entity.person`,
    # `relationship.mentions`. Asset and collection namespaces stay free-form
    # (`descriptive.base`, `analysis.sports-review`) — this is not a general naming rule.
    #
    # It exists because the Entity Service's type catalog is keyed by a BARE id (`person`,
    # `mentions`) and derives it by dropping this qualifier. That vocabulary is not a
    # preference: it is what the previously seeded SYSTEM rows use, what a relationship contract's
    # own `targetTypes` reference, and what shipped pipeline nodes ask for. Without the
    # qualifier being guaranteed, the derivation is neither total nor injective — a block
    # namespaced `people` and one namespaced `entity.people` both yield the id `people` and
    # would silently contend for one catalog row, each overwriting the other's contract.
    # Requiring the prefix makes namespace ↔ id one-to-one within a scope, so the ambiguity
    # cannot arise instead of being probed for afterwards.
    #
    # Every shipped ontology template and every seeded block already complies.
    #
    # The name after the qualifier is one kebab-case token (`relationship.part-of`), so the
    # derived id is a single token too (SCHEMA-069, `_assert_ontology_namespace`).
    applies_to = validate_applies_to(scope, body.applies_to)
    extension = is_extension(scope, applies_to)
    _assert_namespace_for_kind(str(scope), namespace, extension=extension)

    origin = Origin.TENANT
    owner_tenant_id: str | None = context.tenant_id
    if body.block_id and has_platform_schema_authority(context):
        origin = Origin.SYSTEM
        owner_tenant_id = None

    block_id = resolve_supplied_id(
        body.block_id,
        expected_prefix=BLOCK_PREFIX,
        origin=origin,
        has_platform_authority=origin is Origin.SYSTEM,
    )

    # Parsed through the closed request model (bounds + unknown-key refusal),
    # then scope-gated: the type-default fields (pluralDisplayName/listColumns/
    # facetOrder) are entity/collection only (SCHEMA-026), as is a job on a scope or
    # plane that does not use it, while the block-rendering fields stay scope-universal.
    # A job held twice is refused here too (SCHEMA-082): it needs no field to see.
    # Name and type resolution is NOT here: a block is created at `latestMajor: 0`
    # with no fields, so there is nothing to resolve against yet — publish is
    # the authoritative check.
    presentation = _parse_presentation(body.presentation) if body.presentation else Presentation()
    assert_type_presentation_scope(presentation, str(scope))
    assert_field_jobs_allowed(presentation, str(scope), str(plane))
    assert_field_jobs_resolve(presentation, str(scope))
    assert_presentation_within_budget(presentation)
    variant_of = _resolve_variant_of(context.tenant_id, body.variant_of, plane=plane, scope=scope)
    now = utc_iso()
    block = Block(
        block_id=block_id,
        namespace=namespace,
        plane=plane,
        origin=origin,
        owner_tenant_id=owner_tenant_id,
        # A block's INITIAL state comes from the contract, not from a literal here — and it
        # is `active`, not `draft`: a block is a container, not a contract, so there is
        # nothing about it to publish. Its MAJORS are what get published.
        status=BlockStatus.ACTIVE,
        display_name=body.display_name or namespace,
        description=body.description,
        scope=scope,
        is_output_contract=body.is_output_contract,
        latest_major=0,
        presentation=presentation,
        variant_of=variant_of,
        created_at=now,
        created_by=context.user_id or "",
        updated_at=now,
    )

    # One transaction: the namespace claim, the block with revision 1 of its display-name
    # timeline (shared_utilities.name_history) and, for an extension, its first config row. A
    # failure leaves none of them, so an extension block never exists without its applies_to.
    stored = _repository.create_block_with_claim(
        context.tenant_id,
        _write_tenant(block, context.tenant_id),
        block,
        applies_to=applies_to,
    )
    return json_response(
        {**_serialize(stored), "appliesTo": applies_to},
        status_code=201,
        convert_case=False,
        app=app,
    )


def _resolve_variant_of(
    tenant_id: str, request: VariantOfRequest | None, *, plane: Plane, scope: Scope
) -> VariantOf | None:
    """Validate a ``variantOf`` declaration against the canonical block it names.

    The canonical block must exist (tenant or system partition) and sit on the same plane
    and scope: a variant stores the same KIND of thing by a different method, which is what
    lets the UI colour it as a shade of the canonical lane and compare the two row-for-row.
    """
    if request is None:
        return None
    method = request.method.strip()
    if not method:
        raise SchemaValidationError("variantOf.method must be non-empty.", field="variantOf")
    canonical = _repository.get_block(tenant_id, request.block_id)
    if canonical is None:
        raise SchemaValidationError(
            f"variantOf.blockId {request.block_id!r} is not a block in this tenant.",
            field="variantOf",
        )
    if canonical.plane != plane or canonical.scope != scope:
        raise SchemaValidationError(
            f"variantOf.blockId {request.block_id!r} is on plane {canonical.plane!s} / scope "
            f"{canonical.scope!s}; a variant must share its canonical block's plane and scope.",
            field="variantOf",
        )
    if canonical.variant_of is not None:
        raise SchemaValidationError(
            f"variantOf.blockId {request.block_id!r} is itself a variant of "
            f"{canonical.variant_of.block_id!r}; declare the canonical block instead.",
            field="variantOf",
        )
    return VariantOf(block_id=canonical.block_id, method=method)


#: The namespace-level ``grain`` the by-namespace config answers, projected from ``plane``.
#:
#: Consumers ask it one thing: the segment plane checks ``grain == "segment"`` to decide
#: whether a namespace may host timeline spans, and treats any other value as a mismatch. A
#: namespace-level answer therefore needs only two values.
_GRAIN_FOR_PLANE = {Plane.SEGMENT: "segment", Plane.ASSET: "whole"}


def _load_block_by_namespace(tenant_id: str, namespace: str) -> Block:
    """Resolve a namespace to its block, or 404.

    A namespace IS a block's identity here and is unique per tenant, so this is a
    resolution rather than a search — unlike ``GET /schemas/blocks?search=``, which is a
    substring filter over a page.
    """
    block = _repository.get_block_by_namespace(tenant_id, namespace)
    if block is None:
        raise SchemaNotFoundError(f"No block claims namespace {namespace!r} in this tenant.")
    return block


@contextmanager
def _store_read() -> Iterator[None]:
    """Answer ``503`` when a repository read fails, instead of a value that looks like data.

    The metadata write gate reads these routes to learn what a namespace allows. A failed
    read that came back as "no contract" or "no granularity" would let a writer treat the
    outage as a block that has none, so the failure surfaces as a typed, retryable error. Typed
    errors that already carry a status (a 404 from a missing block) pass through unchanged.
    """
    try:
        yield
    except MediaLakeError:
        raise
    except Exception as exc:
        logger.warning("Schema store read failed", extra={"error": str(exc)})
        raise DependencyUnavailableError(
            "schema-store", "The schema store could not be read; retry the request."
        ) from exc


def _contract_majors_for_block(tenant_id: str, block: Block) -> tuple[int | None, int | None]:
    """``(activeMajor, resolvableMajor)`` for this block, each ``None`` when there is none.

    ``activeMajor`` is the highest ACTIVE major. Not ``block.latest_major``: the latest
    major may be a draft, and a draft is neither new-bindable nor resolvable to
    an artifact. A consumer asking "what should I validate this namespace's metadata
    against" must be told the newest major that is actually a contract, or nothing at
    all. It stays ACTIVE-only on purpose: the entity-type authority reads
    ``activeMajor is None`` as "this type has been withdrawn", and folding deprecated
    majors into it would quietly re-admit every deprecated type.

    ``resolvableMajor`` is the highest major a WRITER may still validate against:
    ``active`` and ``deprecated`` are both ``resolvable`` in the lifecycle contract
    (contracts/schema/lifecycle.json) — deprecation withdraws new use, not the
    contract existing writers validate under (existing writers keep resolving and their
    consumers surface a SCHEMA-017 warning). So a namespace whose only majors are
    deprecated still has a shape, and this names it. ``archived`` and ``draft`` are not
    resolvable and are never returned. When an active major exists the two are equal.

    A failed read raises (``503`` through :func:`_store_read`); ``None`` here always means
    "this block has no such major".
    """
    versions = _repository.list_block_versions(tenant_id, block.block_id)
    newest: dict[int, Any] = {}
    for row in versions:
        held = newest.get(row.major)
        if held is None or (row.minor, row.patch) > (held.minor, held.patch):
            newest[row.major] = row
    actives = [m for m, row in newest.items() if row.status is VersionStatus.ACTIVE]
    resolvable = [
        m
        for m, row in newest.items()
        if row.status in (VersionStatus.ACTIVE, VersionStatus.DEPRECATED)
    ]
    return (max(actives) if actives else None), (max(resolvable) if resolvable else None)


def _granularity_for_block(
    tenant_id: str, block: Block, major: int | None
) -> dict[str, Any] | None:
    """The granularity policy on ``major``, or ``None`` when the block has none.

    Rides an immutable ACTIVE major for the same reason the retired model's rode an immutable version:
    granularity decides *which documents exist*, so a change to it must be a version change
    rather than an edit that silently re-chunks already-committed data. Reading it off a draft
    would let an unpublished edit change how committed data is coalesced.

    A failed read raises (``503`` through :func:`_store_read`): ``None`` must mean "no policy",
    never "could not read".
    """
    if major is None:
        return None
    version = _repository.get_block_version(tenant_id, block.block_id, major)
    if version is None or version.granularity_policy is None:
        return None
    return granularity_policy_wire(version.granularity_policy)


@app.get("/schemas/blocks/by-namespace/<namespace>")
def get_block_by_namespace_route(namespace: str):
    """Resolve a namespace to its block. ``200`` / ``404``. Auth: ``schemas:read``.

    **Declared before every ``<block_id>`` route on purpose.** Powertools resolves dynamic
    routes in declaration order, and ``handler.py`` records that this exact class of collision
    has already bitten twice. The literal ``by-namespace`` segment sits where ``<block_id>``
    sits, so registering it later would let a namespace lookup be read as a block id.

    Exists because every consumer that used to call the retired model's namespace routes holds a **namespace
    string**, not an opaque block id — the metadata write gate, the segment plane and both
    validator adapters all address governance by namespace.
    """
    context = get_current_context()
    return json_response(
        _serialize(_load_block_by_namespace(context.tenant_id, namespace)),
        convert_case=False,
        app=app,
    )


@app.get("/schemas/blocks/by-namespace/<namespace>/config")
def get_block_config_by_namespace(namespace: str):
    """Governance for the block at ``namespace``, with an ETag. ``200`` / ``404`` / ``503``.

    Auth: ``schemas:read``.

    **This is the route the metadata write gate calls**, and it replaces the retired model's
    ``GET /schemas/namespaces/{ns}/config``. It returns the same config body as
    ``GET /schemas/blocks/{blockId}/config`` plus the three block-derived facts a caller
    holding only a namespace cannot otherwise obtain: ``blockId``, ``grain`` (projected from
    the block's plane) and ``granularity`` (read off the latest major).

    ``grain`` is load-bearing rather than informational. The segment plane discriminates three
    ways on it — ``segment`` is authoritative, another value is a mismatch, and **absent** is
    read as "ungoverned" — so omitting it here would silently turn every segment metadata
    write into a 404 or a candidate-only write, with nothing raised anywhere.

    ``activeMajor`` is what replaces the retired model's ``schemaBindings``. The retired model asked each namespace to carry
    an explicit list of the schemas its metadata validates against; here a namespace **is** a
    block, so the binding is not a stored list but a derived fact — this block, at its newest
    major that is actually a contract. Returned as the fact rather than pre-shaped into
    the retired model's binding vocabulary, so the old concept does not survive in the new API.

    A block with no stored config row answers **200 with the defaults**, not 404, for the
    reason the by-id route documents: a 404 must mean "no such namespace" and nothing else,
    because the caller's resolver reads an authoritative 404 as ``writeMode: direct``.
    """
    context = get_current_context()
    with _store_read():
        block = _load_block_by_namespace(context.tenant_id, namespace)
        config = _repository.get_block_config(context.tenant_id, block.block_id) or BlockConfig()
        active_major, resolvable_major = _contract_majors_for_block(context.tenant_id, block)
        granularity = _granularity_for_block(context.tenant_id, block, resolvable_major)
    payload = _serialize_config(config)
    payload["blockId"] = block.block_id
    payload["namespace"] = block.namespace
    # The label, so a caller holding only a namespace can render it without a second read.
    # The retired model's `GET /schemas/namespaces/{ns}` returned the display name and the governance
    # together, and the two UI callers that resolve a namespace do so precisely to title it —
    # splitting them would make every label cost two round trips to say one thing.
    payload["displayName"] = block.display_name
    payload["scope"] = str(block.scope)
    payload["grain"] = _GRAIN_FOR_PLANE[block.plane]
    payload["status"] = str(block.status)
    payload["activeMajor"] = active_major
    # The binding target for a WRITER: the newest major that still resolves, which is the
    # active one when there is one and otherwise the newest deprecated one. A segment
    # lane whose block has only deprecated majors used to bind to nothing and write
    # unvalidated — the lifecycle contract says those writes validate against the
    # deprecated major and carry a SCHEMA-017 warning.
    payload["resolvableMajor"] = resolvable_major
    payload["granularity"] = granularity

    etag = compute_etag(payload)
    headers = app.current_event.headers or {}
    if_none_match = headers.get("if-none-match") or headers.get("If-None-Match")
    if if_none_match and if_none_match.strip().strip('"') == etag.strip('"'):
        return Response(status_code=304, content_type=content_types.APPLICATION_JSON, body="")

    response = json_response(payload, convert_case=False, app=app)
    response.headers["ETag"] = etag
    return response


@app.get("/schemas/blocks/<block_id>")
def get_block(block_id: str):
    """Get one block with ``resolvableMajor`` and an ``ETag``. ``200`` / ``404``.

    Auth: ``schemas:read``. The ETag is what an optional ``If-Match`` on ``PATCH`` must match.
    """
    context = get_current_context()
    block = _load_block(context.tenant_id, block_id)
    # A failed read surfaces here rather than reporting "nothing resolvable".
    resolvable = _resolvable_major(
        [
            (v.major, str(v.status))
            for v in _repository.list_block_versions(context.tenant_id, block_id)
        ]
    )
    response = json_response(
        {**_serialize(block), "resolvableMajor": resolvable}, convert_case=False, app=app
    )
    response.headers["ETag"] = _block_etag(block)
    return response


@app.patch("/schemas/blocks/<block_id>")
def update_block(block_id: str):
    """Update mutable attributes, and drive a status transition.

    ``200`` / ``404`` / ``412`` / ``422`` / ``428``. Auth: ``schemas:update``. ``If-Match`` is
    required.

    Two checks, deliberately separate:

    1. **Is the attribute editable at all?** ``namespace``, ``plane`` and ``blockId`` are
       ``SCHEMA-044``. Refused rather than ignored, because a 200 that silently dropped a
       submitted ``namespace`` reads as a successful rename — and the caller would then
       address the block by a name nothing knows.
    2. **Is the transition legal?** ``status`` *is* editable, but only along the contract's
       edges, which come from ``domain.lifecycle`` rather than a table here. Conflating
       the two checks would let an editable attribute carry an illegal value.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)

    # If-Match is REQUIRED (428 when absent, 412 when stale), as on the config
    # routes. It is compared here AND the write below is conditioned on the revision read, so a
    # concurrent edit between the two is a 412, not an overwrite.
    assert_if_match(app.current_event.headers, _block_etag(block))
    expected_revision = block.revision

    raw = app.current_event.json_body or {}
    submitted_immutable = sorted(_IMMUTABLE_ATTRIBUTES & set(raw))
    if submitted_immutable:
        raise BlockAttributeImmutableError(
            f"Cannot change {submitted_immutable} on {block_id!r}. `namespace` IS the "
            "identity — the _block stamp, the grant vocabulary, storage keys and mapping "
            "paths are all built from it, and there is no rename operation. "
            "`plane` is intrinsic: it decides storage shape, index, whether a "
            "granularityPolicy is required and which document_kind is emitted, so a "
            "different plane is a different block. Mutable here: displayName, "
            "description, presentation, status (SCHEMA-044)."
        )

    body = parse_request_body(app, UpdateBlockRequest)

    updates: dict[str, Any] = {"updated_at": utc_iso()}
    if body.display_name is not None:
        updates["display_name"] = body.display_name
    if body.description is not None:
        updates["description"] = body.description
    if body.presentation is not None:
        # MERGED over the stored record rather than replacing it. A PATCH that sent only
        # `icon` would otherwise clear `group`, `order`, `levels` — and now `fieldDisplay`,
        # `listColumns` and the rest of the type-default half — a partial update silently
        # destroying the fields it did not mention.
        merged = _merge_presentation(block.presentation, body.presentation)
        assert_type_presentation_scope(merged, str(block.scope))
        assert_field_jobs_allowed(merged, str(block.scope), str(block.plane))
        assert_field_jobs_resolve(merged, str(block.scope))
        # On the MERGED record, so a PATCH cannot walk past the budget one field at a time.
        assert_presentation_within_budget(merged)
        wants_pointer_check = bool(type_presentation_fields_present(merged)) or any(
            entry.job is not None for entry in merged.field_display
        )
        # Only a list this PATCH submits is checked, so an unrelated edit (an icon) is never
        # refused over a name an earlier write left in the list.
        submitted_display = "field_display" in body.presentation or "fieldDisplay" in (
            body.presentation
        )
        wants_display_check = submitted_display and bool(merged.field_display)
        if wants_pointer_check or wants_display_check:
            # Opportunistic check against the latest draft's and live major's field names.
            # Skipped when no version exists yet — the authoritative check runs at publish,
            # which is the same lifecycle the granularity roles follow. The display list is
            # checked here and pruned (not refused) at publish.
            holds_job = any(entry.job is not None for entry in merged.field_display)
            pools = _presentation_reference_pools(
                context.tenant_id, block, with_types=submitted_display and holds_job
            )
            if pools is not None:
                reference_names = {name for pool in pools for name in pool}
                if wants_display_check:
                    assert_display_fields_exist(merged, reference_names)
                if wants_pointer_check:
                    # Each major is checked on its own, so a name both carry must fit the job
                    # in both: the one record serves the live reader and the draft being
                    # authored, and publish re-checks against the frozen snapshot.
                    for pool in pools:
                        assert_field_jobs_resolve(
                            merged,
                            str(block.scope),
                            reference_names,
                            {name: t for name, t in pool.items() if t},
                        )
        updates["presentation"] = merged

    if body.status is not None and body.status != str(block.status):
        # Raises IllegalTransitionError (SCHEMA-059) naming the legal targets. The table is
        # the frozen contract's, so this route cannot disagree with the 0.8 suite.
        assert_transition_legal(LIFECYCLE_BLOCK, str(block.status), body.status)
        updates["status"] = BlockStatus(body.status)

    # Resolved once and reused by the announcer: the event has to name the partition the
    # write LANDED in, not the caller's. See _presentation_updated_event.
    write_tenant = _write_tenant(block, context.tenant_id)
    new_display_name = updates.pop("display_name", None)
    renamed = new_display_name is not None and new_display_name != block.display_name
    # The events this PATCH announces, recorded in the SAME transaction as the block write
    # . Built from the record as it will be stored, so they cannot describe a write
    # that did not happen.
    after = block.model_copy(
        update={**updates, **({"display_name": new_display_name} if renamed else {})}
    )
    announcements = []
    status_event = _status_transition_event(
        context, after, updates.get("status"), tenant_id=write_tenant
    )
    if status_event is not None:
        announcements.append(record_event(status_event))
    if "presentation" in updates and updates["presentation"] != block.presentation:
        announcements.append(
            record_event(
                _presentation_updated_event(
                    context, after, previous=block.presentation, tenant_id=write_tenant
                )
            )
        )
    if renamed:
        # The rename and its NAMEREV# history row commit together, conditioned on the
        # revision we read; a concurrent rename surfaces as a 409 rather than a lost row.
        stored = _repository.rename_block(
            write_tenant,
            block.model_copy(update=updates),
            new_display_name,
            outbox=announcements,
            changed_by=context.user_id or None,
            expected_revision=expected_revision,
        )
    else:
        stored = _repository.put_block(
            write_tenant,
            block.model_copy(update=updates),
            expected_revision=expected_revision,
            outbox=announcements,
        )
    publish_recorded(announcements)
    response = json_response(_serialize(stored), convert_case=False, app=app)
    response.headers["ETag"] = _block_etag(stored)
    return response


@app.get("/schemas/blocks/<block_id>/name-history")
def get_block_name_history(block_id: str):
    """Every display name the block has had, oldest first.

    Auth: ``schemas:read``. Provenance stamps snapshot a lane's display name at write
    time; this is how a reader correlates an old ``nameAtWrite`` with the lane as it is
    called today. A ``superseded`` revision marks a copy-to-namespace hand-off.
    """
    context = get_current_context()
    block = _load_block(context.tenant_id, block_id)
    revisions = _repository.list_block_name_history(context.tenant_id, block_id)
    data: dict[str, Any] = {
        "blockId": block.block_id,
        "namespace": block.namespace,
        "revisions": revisions,
    }
    if block.superseded_by:
        data["supersededBy"] = block.superseded_by
    if block.supersedes:
        data["supersedes"] = block.supersedes
    return json_response(data, convert_case=False, app=app)


@app.delete("/schemas/blocks/<block_id>")
def delete_block(block_id: str):
    """Delete a block that was never published. ``200`` / ``403`` / ``404`` / ``409``.

    Auth: ``schemas:delete`` (admins only). Removes the block, its draft, its config and its
    namespace claim. A block with any published version (active, deprecated or archived) is
    refused with ``SCHEMA-075``: stored values name it, so it is retired with deprecate and
    archive instead. A system block is platform-owned (``SCHEMA-007`` for a tenant).
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    with _store_read():
        versions = _repository.list_block_versions(context.tenant_id, block_id)
    # `list_block_versions` returns published rows only (the draft is its own row), and
    # `publish_seq` counts every publish, so either one marks the block as published.
    published = [v for v in versions if v.status is not VersionStatus.DRAFT]
    if published or block.publish_seq:
        raise NotDeletableError(
            f"Block {block_id!r} has {max(len(published), 1)} published version(s) and cannot be "
            "deleted. Deprecate and archive it instead (SCHEMA-075)."
        )
    _repository.delete_block(_write_tenant(block, context.tenant_id), block)
    return json_response({"blockId": block_id, "deleted": True}, convert_case=False, app=app)


@app.get("/schemas/blocks/<block_id>/impact")
def get_block_impact(block_id: str):
    """What depends on a block, from schema-owned data only. ``200`` / ``404``.

    Auth: ``schemas:read``. For the block, and optionally one major of it (``?major=``):

    * ``liveVersions``: the versions that still resolve (``active`` or ``deprecated``);
    * ``extensions``: for an entity block, the extension blocks that name its type;
    * ``variantLanes``: producer lanes that name this block as their canonical lane;
    * ``nameHistory``: every display name the block has had.

    The schema service reads no other service's table. A collection type or an entity view
    binds a namespace in its own service, so the caller joins them (the collections list route
    filters by ``namespace``). That is also why archive is guarded by a list plus a typed
    confirmation rather than a lookup here: this service cannot see another service's
    bindings.
    """
    context = get_current_context()
    block = _load_block(context.tenant_id, block_id)
    raw_major = app.current_event.get_query_string_value("major")
    major: int | None = None
    if raw_major not in (None, ""):
        try:
            major = int(raw_major)
        except ValueError:
            raise SchemaValidationError("major must be an integer.", field="major") from None
        if major < 1:
            raise SchemaValidationError("major must be at least 1.", field="major")

    with _store_read():
        versions = _repository.list_block_versions(context.tenant_id, block_id)
        blocks = _repository.list_blocks(context.tenant_id)
        configs = _repository.list_block_configs(context.tenant_id)
        history = _repository.list_block_name_history(context.tenant_id, block_id)

    # One entry per live major: its live row, named the 4b way (`version` is the full
    # MAJOR.MINOR.PATCH). Superseded rows are history and are not listed.
    live = []
    for number in sorted({v.major for v in versions}):
        if major is not None and number != major:
            continue
        row = live_row_of_major(versions, number)
        if row is not None:
            live.append(
                {
                    "major": row.major,
                    "version": f"{row.major}.{row.minor}.{row.patch}",
                    "status": str(row.status),
                }
            )
    extensions: list[dict[str, str]] = []
    if block.scope is Scope.ENTITY:
        type_id = block.namespace.removeprefix("entity.")
        for other in sorted(blocks, key=lambda b: b.block_id):
            applies = configs[other.block_id].applies_to if other.block_id in configs else []
            if (
                other.scope is Scope.ENTITY
                and other.block_id != block.block_id
                and type_id in applies
            ):
                extensions.append({"blockId": other.block_id, "namespace": other.namespace})
    lanes = [
        {"blockId": b.block_id, "namespace": b.namespace, "method": b.variant_of.method}
        for b in sorted(blocks, key=lambda b: b.block_id)
        if b.variant_of is not None and b.variant_of.block_id == block_id
    ]
    return json_response(
        {
            "blockId": block.block_id,
            "namespace": block.namespace,
            "liveVersions": live,
            "extensions": extensions,
            "variantLanes": lanes,
            "nameHistory": history,
        },
        convert_case=False,
        app=app,
    )


@app.post("/schemas/blocks/<block_id>/copy")
def copy_block(block_id: str):
    """Copy a block to a NEW namespace and mark the source superseded. ``201``.

    Auth: ``schemas:create`` (and the source must be mutable by this caller).

    A namespace cannot be renamed — it is the ``_block`` stamp, the grant vocabulary, the
    storage key and the mapping path. This is the sanctioned path to "rename" one:

    1. a new block (new id) at ``namespace``, with the source's plane, scope, display name
       (or the one supplied), description, presentation and variant link;
    2. the source's latest major copied as **draft major 1** of the new block — publish it
       with the normal route, which is where field snapshots and mapping fan-out happen;
    3. the source marked ``supersededBy`` the new block with a ``superseded`` revision on
       its name timeline, and moved ``active → deprecated`` when that transition is legal,
       so existing data keeps resolving while new majors go to the copy.

    Pipelines that write to the old namespace and grants that name it are NOT changed
    here: the Schema Service does not own them. The response lists what to review.
    """
    context = get_current_context()
    # A system block is READ, never loaded for mutation: copying it forks it into the caller's
    # tenant and leaves the shared record untouched. A tenant block must be mutable by the
    # caller, because the copy retires it.
    source = _load_block(context.tenant_id, block_id)
    forking_system_block = source.origin is Origin.SYSTEM
    if not forking_system_block:
        source = _load_block_for_mutation(context, block_id)
    body = parse_request_body(app, CopyBlockRequest)
    if body.copy_data:
        raise SchemaValidationError(
            "copyData is not supported yet. Copy the schema and re-run the producers.",
            field="copyData",
        )
    namespace = body.namespace.strip()
    if not namespace:
        raise SchemaValidationError("namespace must be non-empty.", field="namespace")
    if namespace == source.namespace:
        raise SchemaValidationError(
            "namespace must differ from the source's; to change only the label, PATCH displayName.",
            field="namespace",
        )
    source_config = _repository.get_block_config(context.tenant_id, block_id)
    source_applies_to = list(source_config.applies_to) if source_config else []
    _assert_namespace_for_kind(
        str(source.scope), namespace, extension=is_extension(source.scope, source_applies_to)
    )
    if source.superseded_by:
        raise SchemaValidationError(
            f"{block_id!r} was already copied to {source.superseded_by!r}; copy that one.",
            field="blockId",
        )

    now = utc_iso()
    new_block_id = resolve_supplied_id(
        None, expected_prefix=BLOCK_PREFIX, origin=Origin.TENANT, has_platform_authority=False
    )
    copy = Block(
        block_id=new_block_id,
        namespace=namespace,
        plane=source.plane,
        origin=Origin.TENANT,
        owner_tenant_id=context.tenant_id,
        status=BlockStatus.ACTIVE,
        display_name=body.display_name or source.display_name,
        description=source.description,
        scope=source.scope,
        is_output_contract=source.is_output_contract,
        latest_major=0,
        presentation=source.presentation,
        variant_of=source.variant_of,
        supersedes=None if forking_system_block else source.block_id,
        created_at=now,
        created_by=context.user_id or "",
        updated_at=now,
    )
    stored = _repository.create_block_with_claim(
        context.tenant_id, context.tenant_id, copy, applies_to=source_applies_to
    )

    has_draft = False
    latest = (
        _repository.get_block_version(context.tenant_id, source.block_id, source.latest_major)
        if source.latest_major
        else None
    )
    if latest is not None:
        draft = latest.model_copy(
            update={
                "block_id": new_block_id,
                "major": 0,
                "minor": 0,
                "patch": 0,
                "base_version": None,
                "status": VersionStatus.DRAFT,
                "field_snapshot": [],
                "content_hash": "",
                "published_at": None,
                "revision": 0,
                "created_at": now,
                "created_by": context.user_id or "",
            }
        )
        _repository.put_draft(context.tenant_id, draft, expect_new=True)
        stored = _load_block(context.tenant_id, new_block_id)
        has_draft = True

    if forking_system_block:
        # The shared record is untouched: no `supersededBy`, no deprecation, no event. No
        # data moves, and the copy's namespace (and so its type id) is its own.
        return json_response(
            {
                "block": _serialize(stored),
                "hasDraft": has_draft,
                "superseded": None,
                "review": {
                    "pipelinesWritingTo": source.namespace,
                    "grantsNaming": source.namespace,
                    "note": (
                        "The system block is unchanged and still serves every tenant. The copy "
                        "is this tenant's own block; point pipelines and grants at it as needed."
                    ),
                },
            },
            status_code=201,
            convert_case=False,
            app=app,
        )

    write_tenant = _write_tenant(source, context.tenant_id)
    retired = _repository.record_block_superseded(
        write_tenant, source, superseded_by=new_block_id, changed_by=context.user_id or None
    )
    if str(retired.status) == str(BlockStatus.ACTIVE):
        retired = retired.model_copy(update={"status": BlockStatus.DEPRECATED, "updated_at": now})
        deprecated = _status_transition_event(
            context, retired, BlockStatus.DEPRECATED, tenant_id=write_tenant
        )
        announcements = [record_event(deprecated)] if deprecated is not None else []
        _repository.set_block_status(
            write_tenant, retired, str(BlockStatus.DEPRECATED), now, outbox=announcements
        )
        publish_recorded(announcements)

    return json_response(
        {
            "block": _serialize(stored),
            "hasDraft": has_draft,
            "superseded": _serialize(retired),
            "review": {
                "pipelinesWritingTo": source.namespace,
                "grantsNaming": source.namespace,
                "note": (
                    "Update pipelines that write to the old namespace and add grants for "
                    "the new one; neither is changed by this call."
                ),
            },
        },
        status_code=201,
        convert_case=False,
        app=app,
    )


def _status_transition_event(
    context: Any, block: Block, new_status: Any, *, tenant_id: str
) -> BlockDeprecated | BlockArchived | None:
    """The contract's per-transition signal for a block-level status change, if any.

    Recorded in the outbox with the status write. ``BlockArchived`` is more than
    observability: it is the removal signal the Templates lineage consumer keys on. An
    imported schema is a block, and before this event existed a tenant-archived imported
    block stayed badged "imported" forever (the orphaned-schema-imports bug).

    ``tenant_id`` is the partition the write LANDS in (:func:`_write_tenant`), SYSTEM when a
    platform admin edits a seeded block. Carrying the caller's tenant instead pointed
    consumers at a partition that holds no such block.
    """
    if new_status is None:
        return None
    event_cls = {
        BlockStatus.DEPRECATED: BlockDeprecated,
        BlockStatus.ARCHIVED: BlockArchived,
    }.get(new_status)
    if event_cls is None:
        return None
    return event_cls(
        block_id=block.block_id,
        tenant_id=tenant_id,
        namespace=block.namespace,
        performed_by=str(context.user_id or ""),
    )


def _presentation_updated_event(
    context: Any, block: Block, *, previous: Presentation, tenant_id: str
) -> BlockPresentationUpdated:
    """The presentation-change signal, recorded in the outbox with the PATCH.

    Without it a presentation edit is invisible downstream: the Entity Service's type
    catalog and read-plane display bindings refresh on ``BlockVersionPublished`` only, so a
    changed ``titleField`` on a published entity type would update nothing an entity reader
    can see until the next major publish.

    Carries BOTH the new and the previous presentation so the read-plane consumer can diff
    the display roles event-internally — a consumer diffing against its own stored row
    would race the catalog projection worker (two queues, one event) and could read the
    already-updated row: no diff, no sweep, silently stale entity displays.

    ``tenant_id`` is the partition the write LANDS in (:func:`_write_tenant`), which is not
    always the caller's. A platform admin editing a system-origin block writes to the SYSTEM
    partition, and the consumer uses this field as BOTH the catalog partition key and the
    row's origin classifier (``_origin_for``: SYSTEM id ⇒ ``"system"``, else ``"tenant"``).
    Taken as a parameter rather than recomputed here so it cannot drift from the tenant
    actually written.
    """
    return BlockPresentationUpdated(
        block_id=block.block_id,
        tenant_id=tenant_id,
        namespace=block.namespace,
        scope=str(block.scope),
        display_name=block.display_name,
        status=str(block.status),
        presentation=block.presentation.event_dict(),
        previous_presentation=previous.event_dict(),
        updated_at=block.updated_at,
        performed_by=str(context.user_id or ""),
    )


@app.get("/schemas/blocks/<block_id>/config")
def get_block_config(block_id: str):
    """Instance-metadata governance for a block, with an ETag. ``200`` / ``404`` / ``503``.

    Auth: ``schemas:read``.

    A block with no stored config is **ungoverned**, and that is an answer rather than an
    absence: the resolver treats an authoritative 404 as ``writeMode: direct`` and everything
    else as fail-closed ``candidate``. So a default config is returned with a 200 — returning
    404 for "no row" would make "ungoverned" and "block does not exist" the same response,
    and the fail-closed resolver would then read a missing *block* as ungoverned.
    """
    context = get_current_context()
    with _store_read():
        _load_block(context.tenant_id, block_id)  # 404 for a block that does not exist
        config = _repository.get_block_config(context.tenant_id, block_id) or BlockConfig()
    payload = _serialize_config(config)
    etag = compute_etag(payload)

    if_none_match = (app.current_event.headers or {}).get("if-none-match") or (
        app.current_event.headers or {}
    ).get("If-None-Match")
    if if_none_match and if_none_match.strip().strip('"') == etag.strip('"'):
        return Response(status_code=304, content_type=content_types.APPLICATION_JSON, body="")

    response = json_response(payload, convert_case=False, app=app)
    response.headers["ETag"] = etag
    return response


@app.patch("/schemas/blocks/<block_id>/config")
def update_block_config(block_id: str):
    """Update governance under optimistic concurrency. ``200`` / ``403`` / ``412`` / ``428``.

    Auth: ``schemas:update``, **except** that transitioning ``versioningEnabled`` or
    ``promotionPolicy.writeMode`` additionally requires the tenant-plane ``schemas:admin``
    authority. Those two shape a namespace's governance — flipping ``review``
    to ``direct`` disables the metadata approval gate — so they are not routine schema
    editing. The other config attributes in the same PATCH stay on ``schemas:update``.

    ``If-Match`` is **required** — the namespace config keeps the ETag concurrency the namespace config
    API already has rather than reinventing it. The precondition is enforced by
    ``preconditions``, so the 428-vs-412 distinction is made in one place: a missing
    header means read-then-retry, a stale one means someone else changed the policy and the
    edit may no longer be the one you want.

    The ETag is computed over the **serialised config**, not the stored record, so it covers
    exactly the bytes the caller was shown. Hashing the record instead would move the ETag
    on an internal attribute the caller never saw and cannot have changed.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)

    # Strongly consistent, because the write below is conditioned on the revision read here:
    # the compare alone was check-then-write, and two editors holding one ETag both won.
    stored_config = _repository.get_block_config(context.tenant_id, block_id, consistent=True)
    current = stored_config or BlockConfig()
    assert_if_match(app.current_event.headers, compute_etag(_serialize_config(current)))

    body = parse_request_body(app, UpdateBlockConfigRequest)

    promotion = current.promotion_policy
    if body.promotion_policy is not None:
        supplied = body.promotion_policy
        promotion = PromotionPolicy(
            write_mode=supplied.get("writeMode", promotion.write_mode),
            confidence_threshold=supplied.get(
                "confidenceThreshold", promotion.confidence_threshold
            ),
            require_compliant=supplied.get("requireCompliant", promotion.require_compliant),
            require_distinct_promoter=supplied.get(
                "requireDistinctPromoter", promotion.require_distinct_promoter
            ),
        )

    indexing, loose_blob_index = _next_index_settings(
        block, current, body, _write_tenant(block, context.tenant_id)
    )
    updated = BlockConfig(
        versioning_enabled=(
            body.versioning_enabled
            if body.versioning_enabled is not None
            else current.versioning_enabled
        ),
        promotion_policy=promotion,
        alias_policy=(body.alias_policy if body.alias_policy is not None else current.alias_policy),
        applies_to=_next_applies_to(block, current, body.applies_to),
        indexing=indexing,
        loose_blob_index=loose_blob_index,
    )

    # *transitioning* versioningEnabled or writeMode is a tenant-admin action
    # (bare ``schemas:update`` is insufficient), while the routine config edits that can
    # arrive in the same PATCH -- aliasPolicy, confidenceThreshold, requireCompliant,
    # requireDistinctPromoter -- are not. The effective values are diffed against the stored
    # ones so a no-op restatement of the current policy stays on ``schemas:update``: gating
    # the *presence* of the field instead of its *change* would make a caller that PATCHes
    # the whole config object need admin authority to edit anything in it.
    if (
        updated.versioning_enabled != current.versioning_enabled
        or updated.promotion_policy.write_mode != current.promotion_policy.write_mode
    ):
        require_tenant_schema_admin_authority(context)

    # Reject the contradictory versioningEnabled=false + writeMode=review.
    # Checked on the merged result, not the submitted body, because either half can arrive
    # in a partial PATCH and contradict a value that was already stored.
    assert_versioning_writemode_consistent(
        updated.versioning_enabled, updated.promotion_policy.write_mode
    )

    write_tenant = _write_tenant(block, context.tenant_id)
    changed = _index_affecting_changes(current, updated)
    if changed:
        # An index-affecting change raises the block's publish_seq in the same conditional
        # write and announces itself, so the index reconcile and the readers see it.
        announcement = record_event(
            BlockSettingsUpdated(
                block_id=block.block_id,
                tenant_id=write_tenant,
                namespace=block.namespace,
                scope=str(block.scope),
                publish_seq=block.publish_seq + 1,
                changed=changed,
                loose_blob_index=updated.loose_blob_index,
                performed_by=str(context.user_id or ""),
            )
        )
        stored, _seq = _repository.put_block_config_and_bump_publish_seq(
            write_tenant,
            block,
            updated,
            expected_revision=current.revision,
            outbox=[announcement],
        )
        publish_recorded([announcement])
    else:
        stored = _repository.put_block_config(
            write_tenant,
            block_id,
            updated,
            # 0 for "no row yet" and for a row that predates the attribute; both read as 0.
            expected_revision=current.revision,
        )
    payload = _serialize_config(stored)
    response = json_response(payload, convert_case=False, app=app)
    response.headers["ETag"] = compute_etag(payload)
    return response


__all__ = [
    "CreateBlockRequest",
    "UpdateBlockConfigRequest",
    "UpdateBlockRequest",
    "create_block",
    "delete_block",
    "get_block",
    "get_block_by_namespace_route",
    "get_block_config",
    "get_block_config_by_namespace",
    "get_block_impact",
    "list_blocks",
    "update_block",
    "update_block_config",
]

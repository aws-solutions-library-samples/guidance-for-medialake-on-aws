"""The block-version routes (third resource family).

Six operations: ``GET``/``POST /v1/schemas/blocks/{blockId}/versions``,
``GET .../versions/{major}``, and the three lifecycle endpoints —
``POST .../publish``, ``POST .../deprecate``, ``POST .../archive``.

**A major is the unit consumers pin, so this is where the invariants concentrate.** Three of
them are worth stating up front because each one is a rule that fails *silently* if it is
missing:

* **The immutability point is ``draft -> active``**. At that moment the field
  references freeze, the resolved ``field_snapshot`` is written, the ``content_hash`` is
  computed and every referenced ``Field`` becomes semantically immutable. Those are four
  writes that are one fact — a partial application leaves a major claiming to be published
  with nothing pinned, which is worse than a failed publish because it reads as success.
* **Publish is one transaction and returns 200**. The search mapping is generated
  before the write (an unmappable major is a 422 and never becomes active); the active
  version row and its ``BlockVersionPublished`` outbox entry commit together; the relay
  publishes what the route could not. The indexes service maps the major into every
  tenant's content index; its ``ContentIndexReconciled`` reports when that is done.

**The lifecycle table is the frozen contract's, not this module's.** Every transition goes
through ``domain.lifecycle``, which reads ``contracts/schema/lifecycle.json``. This
module contributes the *preconditions the contract states in prose* — field existence, name
uniqueness, the plane/policy pairing — because those need a repository and
the contract deliberately hands them back as labels rather than pretending to evaluate them.

**The origin fence runs here**. Publish is the point where references become
resolved ``Field`` records, and therefore the only point at which "does this system block
include a tenant-origin field" is answerable at all: a ``BlockFieldReference`` carries an id
and a name and nothing else.

"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from app import app, metrics
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.metrics import MetricUnit
from domain.block_compiler import (
    compile_block_major,
    compute_artifact_hash,
    describe_block_fields,
    resolve_block_major,
)
from domain.bump_classifier import Bump, Change, classify_changes, next_version
from domain.capability import validate_default_key_policy
from domain.catalog import REFRAME_CROP_FIELD_NAMES, field_by_name
from domain.content_mappings import document_kind, mapping_item
from domain.errors import (
    BaseVersionNotLiveError,
    BlockAcceptsNoNewVersionsError,
    FieldBudgetExceededError,
    LastLiveMajorError,
    MajorNotDeprecatedError,
    MissingGranularityPolicyError,
    NoChangeError,
    PathTypeChangedError,
    SchemaNotFoundError,
    SchemaValidationError,
    UnexpectedGranularityPolicyError,
    UnmappableBlockError,
    ZeroResolvedFieldsError,
)
from domain.events import (
    BlockPresentationUpdated,
    BlockVersionArchived,
    BlockVersionDeprecated,
    BlockVersionPublished,
)
from domain.field_budget import check_budget
from domain.field_summary import summarise_major
from domain.granularity_policy import (
    GranularityPolicy,
    GranularityPolicyInvalid,
    validate_granularity_policy,
)
from domain.identifiers import BLOCK_PREFIX, resolve_supplied_id
from domain.lifecycle import LIFECYCLE_BLOCK_VERSION, assert_transition_legal
from domain.live_version import live_row_of_major, live_version, parse_version_path
from domain.mapping_generator import array_item_type, mapping_for_block_major
from domain.member_tightenings import validate_member_tightenings
from domain.origin_fence import (
    assert_block_fields_respect_origin,
    assert_tenant_may_mutate,
    owning_tenant_for,
)
from domain.presentation import (
    Presentation,
    assert_field_jobs_allowed,
    assert_field_jobs_resolve,
    prune_display_fields,
)
from domain.records import (
    Block,
    BlockConfig,
    BlockFieldReference,
    BlockVersion,
    Field,
    RelationshipSpec,
)
from domain.reframe_crop import crop_lane_namespace, normalize_ratio_key
from domain.relationship import validate_relationship_spec
from domain.source_tag import validate_source_tag
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus
from infra.constants import SYSTEM_TENANT_ID, TABLE_NAME_ENV_VAR
from infra.events import publish_recorded
from infra.events import record as record_event
from infra.record_repository import RecordRepository
from paging import decode_offset, offset_page, page_size_param
from preconditions import assert_if_match, compute_etag
from pydantic import ConfigDict

from models import (
    GRANULARITY_ROLE_ATTRS,
    GranularityRequest,
    RelationshipSpecRequest,
    granularity_policy_wire,
)
from permissions import has_platform_schema_authority
from shared_utilities import get_current_context
from shared_utilities.api_helpers import (
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = RecordRepository(os.environ.get(TABLE_NAME_ENV_VAR, ""))

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 200


class BlockFieldReferenceRequest(BaseRequest):
    """One field included by reference.

    There is **no** ``major`` here, and its absence is a design statement rather than an
    omission: no ``FieldVersion`` record exists, so there is no version to pin. The
    ``name`` lives on the reference rather than on the field because one field may
    appear under different names in different blocks — it is the JSON property, the mapping
    path and the query key, all of which are per-block facts.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    field_id: str
    name: str
    required: bool = False
    tightenings: dict[str, Any] | None = None
    #: Raw tag path that fills this field on a per-file block. Changing it is a patch.
    source_tag: str | None = None


class DraftContentRequest(BaseRequest):
    """The content of a draft: ``PUT .../draft`` replaces it with this."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    fields: list[BlockFieldReferenceRequest]
    #: Typed rather than ``dict[str, Any]``, and that is the whole point of the annotation.
    #: ``GranularityPolicy`` is an ``InternalModel`` — snake_case with ``extra="ignore"`` —
    #: so a raw dict of the platform's own camelCase wire keys reached it and every one of
    #: them was DROPPED. The lane stored ``enabled: true`` (the one key spelled identically
    #: in both conventions) with a zero window, was published, and coalesced nothing: a
    #: policy that reports itself as configured while doing nothing. ``GranularityRequest``
    #: carries the camelCase aliases and ``extra="forbid"``, so a mistyped key is a 400.
    granularity_policy: GranularityRequest | None = None
    #: The typed-edge contract, for a ``scope=relationship`` block only. Typed rather than
    #: ``dict[str, Any]`` for the reason the granularity field documents: ``RelationshipSpec``
    #: is an ``InternalModel`` (snake_case, ``extra="ignore"``), so a raw dict of the
    #: platform's own camelCase wire keys would have every key silently DROPPED — a
    #: relationship type that reports itself as configured while accepting any endpoint.
    relationship: RelationshipSpecRequest | None = None
    #: Ordered fallback keys. ``None`` and ``[]`` mean the same thing here — resolved by id
    #: only — so this is not a three-state field.
    key_policy: list[str] | None = None
    #: Whether the block accepts keys it does not name. Opening a closed block is a minor;
    #: closing an open one is a major.
    open: bool = False


class CreateDraftRequest(BaseRequest):
    """``POST .../draft`` body: where the draft starts, and optionally its first content.

    With ``fields`` the body is the draft's whole content and replaces the copy of the base;
    without them the draft is a copy of the base.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    #: The major whose live row the draft copies. Default: the newest live major. A block
    #: with no live version starts empty.
    base_major: int | None = None
    fields: list[BlockFieldReferenceRequest] | None = None
    granularity_policy: GranularityRequest | None = None
    relationship: RelationshipSpecRequest | None = None
    key_policy: list[str] | None = None
    open: bool = False

    def content(self) -> DraftContentRequest | None:
        if self.fields is None:
            return None
        return DraftContentRequest.model_validate(
            self.model_dump(exclude={"base_major"}, exclude_none=True)
        )


def _serialize_reference(reference: BlockFieldReference) -> dict[str, Any]:
    wire = {
        "fieldId": reference.field_id,
        "name": reference.name,
        "required": reference.required,
        "tightenings": dict(reference.tightenings or {}),
    }
    if reference.source_tag is not None:
        wire["sourceTag"] = reference.source_tag
    return wire


def _serialize_field(field: Any) -> dict[str, Any]:
    """A snapshot field. Imported lazily from the field routes' serializer shape.

    Duplicated deliberately rather than imported from ``routes.fields``: a route module
    importing another route module makes registration order load-bearing in a second place,
    and the ordering constraint has already bitten twice. The two are held equal by a test
    rather than by a shared import.
    """
    return {
        "fieldId": field.field_id,
        "type": field.type,
        "origin": str(field.origin),
        "ownerTenantId": field.owner_tenant_id,
        "displayName": field.display_name,
        "displayNames": dict(field.display_names or {}),
        "valueNames": {k: dict(v) for k, v in (field.value_names or {}).items()},
        "itemLabel": list(field.item_label or []),
        "description": field.description,
        "unit": field.unit,
        "constraints": dict(field.constraints or {}),
        "capabilityFloor": {
            "editable": field.capability_floor.editable,
            "searchable": field.capability_floor.searchable,
            "filterable": field.capability_floor.filterable,
            "sortable": field.capability_floor.sortable,
            "matchStrategies": list(field.capability_floor.match_strategies or []),
        },
        "immutable": field.immutable,
        "referencedByPublishedMajors": list(field.referenced_by_published_majors or []),
    }


def _relationship_wire(spec: RelationshipSpec | None) -> dict[str, Any] | None:
    """The typed-edge contract in wire shape.

    Key-by-key rather than ``model_dump(by_alias=True)``: ``RelationshipSpec`` is a DOMAIN
    ``InternalModel`` and carries no camelCase aliases, so ``by_alias`` returns snake_case
    and every consumer reading ``sourceTypes`` finds nothing. The aliases live on
    ``RelationshipSpecRequest``, which is the inbound half.
    """
    if spec is None:
        return None
    return {
        "sourceTypes": list(spec.source_types),
        "targetTypes": list(spec.target_types),
        "cardinality": spec.cardinality,
        "reverseLabel": spec.reverse_label,
        "allowCircular": spec.allow_circular,
        "hierarchy": spec.hierarchy,
        "endpointConstraints": {
            endpoint: {"fields": {k: list(v) for k, v in constraint.fields.items()}}
            for endpoint, constraint in (spec.endpoint_constraints or {}).items()
        },
        "endpointPairs": [
            {"source": pair.source, "target": pair.target, "edgeValues": dict(pair.edge_values)}
            for pair in (spec.endpoint_pairs or [])
        ],
    }


def _serialize(version: BlockVersion) -> dict[str, Any]:
    return {
        "blockId": version.block_id,
        "version": version.version,
        "major": version.major,
        "minor": version.minor,
        "patch": version.patch,
        "baseVersion": version.base_version,
        "status": str(version.status),
        "open": version.open,
        "fields": [_serialize_reference(r) for r in version.fields],
        "fieldSnapshot": [_serialize_field(f) for f in version.field_snapshot],
        "granularityPolicy": (
            granularity_policy_wire(version.granularity_policy)
            if version.granularity_policy is not None
            else None
        ),
        "relationship": _relationship_wire(version.relationship),
        "keyPolicy": list(version.key_policy),
        "contentHash": version.content_hash,
        "publishedAt": version.published_at,
    }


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


def _load_block(tenant_id: str, block_id: str) -> Block:
    block = _repository.get_block(tenant_id, block_id)
    if block is None:
        raise SchemaNotFoundError(f"No block {block_id!r} in this tenant.")
    return block


def _load_block_for_mutation(context: Any, block_id: str) -> Block:
    """Load a block whose VERSIONS a caller is about to change, fencing system blocks.

    Authoring a version, publishing, deprecating or archiving one all change what a block MEANS,
    and the fourteen catalog blocks mean the same thing in every tenant. A tenant publishing a
    major on a system block would write a version row into its own partition, and the repository
    merge would then serve that tenant a different block than the platform authored — silently,
    and only for that tenant. See :func:`domain.origin_fence.assert_tenant_may_mutate`.
    """
    block = _load_block(context.tenant_id, block_id)
    assert_tenant_may_mutate(
        block,
        record_kind="block",
        record_id=block_id,
        has_platform_authority=has_platform_schema_authority(context),
    )
    return block


def _load_version(
    tenant_id: str, block_id: str, major: int, minor: int | None = None, patch: int | None = None
) -> BlockVersion:
    version = _repository.get_block_version(tenant_id, block_id, major, minor, patch)
    if version is None:
        label = f"{major}" if minor is None else f"{major}.{minor}.{patch}"
        raise SchemaNotFoundError(f"No version {label} on block {block_id!r}.")
    return version


def _version_from_path(raw: str) -> tuple[int, int | None, int | None]:
    """The path's ``{version}``: a major (its live row) or a full ``MAJOR.MINOR.PATCH``.

    Refused rather than coerced: ``01`` and ``1`` would be two URLs for one record, and
    ``1.2`` names no row.
    """
    plain = raw.isdigit() and not (len(raw) > 1 and raw.startswith("0"))
    parts = raw.split(".")
    full = len(parts) == 3 and all(
        part.isdigit() and not (len(part) > 1 and part.startswith("0")) for part in parts
    )
    if not plain and not full:
        raise SchemaValidationError(
            f"version {raw!r} is neither a major (`2`) nor a full version (`2.1.0`) written "
            "without leading zeros.",
            field="version",
        )
    try:
        major, minor, patch = parse_version_path(raw)
    except ValueError as exc:
        raise SchemaValidationError("major must be >= 1.", field="version") from exc
    return major, minor, patch


def _major_from_path(raw: str) -> int:
    """The path's ``{major}`` for the lifecycle routes, which act on a whole major."""
    major, minor, _patch = _version_from_path(raw)
    if minor is not None:
        raise SchemaValidationError(
            f"{raw!r} names one row; deprecate and archive act on a major, so send `{major}`.",
            field="major",
        )
    return major


def _assert_plane_policy_pairing(block: Block, policy: GranularityPolicy | None) -> None:
    """A segment-plane major carries a policy; an asset-plane major must not.

    Two error codes rather than one, because the two mistakes have opposite remedies:
    ``SCHEMA-046`` means "declare one" and ``SCHEMA-047`` means "remove it". A shared code
    would make the message the only way to tell, and a client branching on the code would
    branch wrong half the time.
    """
    if block.plane is Plane.SEGMENT and policy is None:
        raise MissingGranularityPolicyError(
            f"Block {block.namespace!r} is segment-plane and this major declares no "
            "granularityPolicy. The policy decides WHICH DOCUMENTS EXIST, so a lane without "
            "one has its retrieval grain left to inference (SCHEMA-046)."
        )
    if block.plane is Plane.ASSET and policy is not None:
        raise UnexpectedGranularityPolicyError(
            f"Block {block.namespace!r} is asset-plane and cannot carry a granularityPolicy: "
            "coalescing is a segment-plane concept, and an asset has no source facts to turn "
            "into units, so the policy would be configuration nothing reads (SCHEMA-047)."
        )


#: Scopes for which a key policy means something: a thing resolved by VALUE. An asset already
#: has an id and a relationship is identified by its endpoints, so a key policy on either would
#: be configuration nothing reads — the same argument the granularity and relationship pairings
#: make, applied to the third scope-specific contract.
_KEYED_SCOPES = frozenset({Scope.ENTITY, Scope.COLLECTION})


def _assert_key_policy(block: Block, key_policy: list[str], field_names: set[str]) -> None:
    """A key policy names fields that exist, on a scope that resolves by value.

    The name check is the guarantee that used to live in
    ``test_shipped_schema_bodies_are_creatable``: four Episodic entity types once shipped
    ``defaultKeyPolicy: ["slug", "name"]`` with no ``slug`` field, which would have failed
    every import while the templates gate stayed green. Enforcing it in the ROUTE means the
    refusal happens wherever the body comes from, not only for bodies a test happens to read.
    """
    if not key_policy:
        return
    if block.scope not in _KEYED_SCOPES:
        raise SchemaValidationError(
            f"Block {block.namespace!r} is {block.scope}-scoped and cannot carry a "
            "`keyPolicy`: an asset already has an id and a relationship is identified by its "
            f"endpoints. Keyed scopes: {sorted(str(s) for s in _KEYED_SCOPES)}.",
            field="keyPolicy",
        )
    # Reuses the existing validator rather than re-implementing it: it already allows the
    # intrinsic `id` alongside declared field names, and a second copy would drift.
    validate_default_key_policy(key_policy, field_names)


def _assert_scope_relationship_pairing(block: Block, spec: RelationshipSpec | None) -> None:
    """A relationship-scoped major carries a topology; any other scope must not.

    The mirror of :func:`_assert_plane_policy_pairing`, and it exists for the same reason:
    the Entity Service enforces this contract at link time, so a relationship type with no
    topology accepts **any** endpoint pair — SCHEMA-023 has nothing to compare against and
    the check silently passes everything. The opposite mistake matters too: a topology on an
    asset-scoped block is configuration nothing reads.
    """
    if block.scope is Scope.RELATIONSHIP and spec is None:
        raise SchemaValidationError(
            f"Block {block.namespace!r} is relationship-scoped and this major declares no "
            "`relationship`. The Entity Service enforces endpoint compatibility "
            "(SCHEMA-023) and cardinality (SCHEMA-024) from this contract, so a major "
            "without one accepts any pair of entity types.",
            field="relationship",
        )
    if block.scope is not Scope.RELATIONSHIP and spec is not None:
        raise SchemaValidationError(
            f"Block {block.namespace!r} is {block.scope}-scoped and cannot carry a "
            "`relationship`: a typed-edge contract only means something for a relationship, "
            "so here it would be configuration nothing reads.",
            field="relationship",
        )


@app.get("/schemas/blocks/<block_id>/versions")
def list_block_versions(block_id: str):
    """List a block's majors. ``200``. Auth: ``schemas:read``."""
    context = get_current_context()
    _load_block(context.tenant_id, block_id)

    # Same rule as every catalog list: default 50, clamp to 200, refuse below 1.
    page_size = page_size_param(
        app.current_event.get_query_string_value("pageSize"),
        default=_DEFAULT_PAGE_SIZE,
        maximum=_MAX_PAGE_SIZE,
    )

    versions = _repository.list_block_versions(context.tenant_id, block_id)
    page, next_cursor, has_more = offset_page(
        versions,
        offset=decode_offset(app.current_event.get_query_string_value("cursor")),
        page_size=page_size,
    )
    return paginated_response(
        [_serialize(v) for v in page],
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        app=app,
        convert_case=False,
    )


def _policy_from_request(
    body: DraftContentRequest,
) -> GranularityPolicy | None:
    """The validated policy for a draft, or None when none was authored.

    Two things happen here that did not happen before, and each closed a way for a policy
    to be accepted and then do nothing:

    1. **The body rules run.** The route used to construct ``GranularityPolicy(**raw)``
       directly, which skips :func:`validate_granularity_policy` entirely — so a window
       that cannot emit its own target, an unimplemented boundary strategy, a field
       claiming two roles, and padding wider than a unit were all accepted on the path
       while the retired path refused every one of them.
    2. **Role names are checked against the major's own field names.** A role naming a
       field this major does not declare is inert: ``textFields: ["transcript"]`` on a
       major whose field is named ``text`` concatenates nothing, and the unit is
       searchably empty with no error anywhere. The names are available here because the
       references are parsed before the record is built, so there is no reason to accept
       them on a guess.

    ``timerange`` is allowed in any role without being declared. It is platform-owned and
    present on every segment unit; majors do not carry it as a reference (only the retired model's
    ``inject_segment_timerange`` does), so requiring a declaration would refuse the one
    correct way to route it to ``_source``.
    """
    if body.granularity_policy is None:
        return None

    try:
        policy = validate_granularity_policy(body.granularity_policy.model_dump())
    except GranularityPolicyInvalid as exc:
        raise SchemaValidationError(str(exc), field="granularityPolicy") from exc

    declared = {reference.name for reference in body.fields} | {"timerange"}
    for wire_key, attribute in GRANULARITY_ROLE_ATTRS:
        unknown = sorted(name for name in getattr(policy, attribute) if name not in declared)
        if unknown:
            available = ", ".join(sorted(declared)) or "(none)"
            raise SchemaValidationError(
                f"granularityPolicy.{wire_key} names {unknown}, which this major does not "
                f"declare. Available: {available}. A role on an undeclared field is inert — "
                "the builder finds nothing under that name and the unit is silently missing "
                "the text, correlation or reduction the policy claims to give it.",
                field=f"granularityPolicy.{wire_key}",
            )
    return policy


def _draft_etag(draft: BlockVersion) -> str:
    """The draft's ETag: its storage revision, which every write raises."""
    return compute_etag({"blockId": draft.block_id, "revision": draft.revision})


def _draft_response(draft: BlockVersion, *, status_code: int = 200) -> Any:
    response = json_response(
        _serialize(draft), status_code=status_code, convert_case=False, app=app
    )
    response.headers["ETag"] = _draft_etag(draft)
    return response


def _load_draft(write_tenant: str, block_id: str) -> BlockVersion:
    draft = _repository.get_draft(write_tenant, block_id)
    if draft is None:
        raise SchemaNotFoundError(f"Block {block_id!r} has no draft.")
    return draft


def _references_from_body(body: DraftContentRequest) -> list[BlockFieldReference]:
    return [
        BlockFieldReference(
            field_id=reference.field_id,
            name=reference.name,
            required=reference.required,
            tightenings=dict(reference.tightenings or {}),
            source_tag=reference.source_tag,
        )
        for reference in body.fields
    ]


def _content_from_body(block: Block, body: DraftContentRequest) -> dict[str, Any]:
    """The validated content of a draft, as ``BlockVersion`` attributes.

    Everything that can be checked without a base: the plane and policy pairing, the
    relationship shape, the key rule. Completeness and the checks that need field records
    wait for preview and publish, so a draft can be filled in over several saves.
    """
    if not body.fields:
        raise SchemaValidationError(
            "A version must reference at least one field. An empty version compiles to a "
            "block that declares nothing, which is indistinguishable from a block nobody "
            "populated.",
            field="fields",
        )
    policy = _policy_from_request(body)
    _assert_plane_policy_pairing(block, policy)

    relationship = (
        RelationshipSpec(**body.relationship.model_dump())
        if body.relationship is not None
        else None
    )
    _assert_scope_relationship_pairing(block, relationship)
    if relationship is not None:
        # The draft half of the contract rules (cardinality, constraint block, pair shape and
        # agreement with the endpoint lists); completeness waits for publish.
        validate_relationship_spec(relationship, require_complete=False)

    for reference in body.fields:
        validate_source_tag(reference.source_tag, scope=block.scope.value)

    key_policy = list(body.key_policy or [])
    _assert_key_policy(block, key_policy, {reference.name for reference in body.fields})
    return {
        "fields": _references_from_body(body),
        "granularity_policy": policy,
        "relationship": relationship,
        "key_policy": key_policy,
        "open": body.open,
    }


def _with_content(draft: BlockVersion, content: dict[str, Any]) -> BlockVersion:
    """``draft`` with ``content`` in place, re-validated.

    Through ``model_validate`` and not ``model_copy``: a copy skips the record's validators,
    and the one that refuses two fields under one name (SCHEMA-045) lives there.
    """
    return BlockVersion.model_validate({**dict(draft), **content})


def _refuse_closed_block(block: Block) -> None:
    # The block LINEAGE has its own lifecycle (contracts/schema/lifecycle.json):
    # `deprecated` and `archived` both say `acceptsNewVersions: false`.
    if block.status is not BlockStatus.ACTIVE:
        raise BlockAcceptsNoNewVersionsError(
            f"Block {block.block_id!r} is {block.status.value} and accepts no new versions. "
            "Existing majors keep their own lifecycle; a new version needs an active block."
        )


@app.post("/schemas/blocks/<block_id>/draft")
def create_draft(block_id: str):
    """Create the block's one draft. ``201`` / ``404`` / ``409`` / ``422``.

    Auth: ``schemas:create``.

    The draft starts as a copy of the live row of ``baseMajor`` (default: the newest live
    major), or empty for a block with no live version. A body with ``fields`` replaces the
    copy.
    A block has at most one draft: a second create is ``409`` ``SCHEMA-021``, enforced by the
    conditional write and not by a read before it.

    The number is not chosen here. The bump is computed from the draft's difference to its
    base at ``preview`` and ``publish``.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    body = parse_request_body(app, CreateDraftRequest)
    _refuse_closed_block(block)

    write_tenant = _write_tenant(block, context.tenant_id)
    versions = _repository.list_block_versions(write_tenant, block_id)
    if body.base_major is not None:
        base = live_row_of_major(versions, body.base_major)
        if base is None:
            raise SchemaNotFoundError(f"Block {block_id!r} has no live major {body.base_major}.")
    else:
        base = live_version(versions)
    if base is not None and base.status is not VersionStatus.ACTIVE:
        raise BaseVersionNotLiveError(
            f"Major {base.major} of {block.namespace!r} is {base.status.value}. Only an active "
            "major takes a new minor or patch; start from another major or publish a new one."
        )

    now = utc_iso()
    draft = BlockVersion(
        block_id=block_id,
        major=base.major if base else 0,
        status=VersionStatus.DRAFT,
        base_version=f"{base.major}.{base.minor}.{base.patch}" if base else None,
        **(
            {
                "fields": [r.model_copy() for r in base.fields],
                "granularity_policy": base.granularity_policy,
                "relationship": base.relationship,
                "key_policy": list(base.key_policy),
                "open": base.open,
            }
            if base
            else {}
        ),
        created_at=now,
        created_by=context.user_id or "",
    )
    content = body.content()
    if content is not None:
        draft = _with_content(draft, _content_from_body(block, content))
    stored = _repository.put_draft(write_tenant, draft, expect_new=True)
    return _draft_response(stored, status_code=201)


@app.get("/schemas/blocks/<block_id>/draft")
def get_draft(block_id: str):
    """Read the block's draft with its ETag. ``200`` / ``404``. Auth: ``schemas:read``."""
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    return _draft_response(_load_draft(_write_tenant(block, context.tenant_id), block_id))


@app.put("/schemas/blocks/<block_id>/draft")
def replace_draft(block_id: str):
    """Replace the draft's content. ``200`` / ``404`` / ``412`` / ``422`` / ``428``.

    Auth: ``schemas:update``. ``If-Match`` is required: a lost update on a draft is silent,
    because the second editor's save discards the first's fields.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    write_tenant = _write_tenant(block, context.tenant_id)
    current = _load_draft(write_tenant, block_id)
    assert_if_match(app.current_event.headers, _draft_etag(current))
    body = parse_request_body(app, DraftContentRequest)
    replaced = _with_content(current, _content_from_body(block, body))
    stored = _repository.put_draft(write_tenant, replaced, expected_revision=current.revision)
    return _draft_response(stored)


@app.delete("/schemas/blocks/<block_id>/draft")
def delete_draft(block_id: str):
    """Drop the draft. ``204`` / ``404``. Auth: ``schemas:update``."""
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    if not _repository.delete_draft(_write_tenant(block, context.tenant_id), block_id):
        raise SchemaNotFoundError(f"Block {block_id!r} has no draft.")
    return Response(status_code=204, content_type=content_types.APPLICATION_JSON, body="")


@app.get("/schemas/blocks/<block_id>/versions/<version>")
def get_block_version(block_id: str, version: str):
    """Get one version, including its field snapshot. ``200`` / ``404``.

    Auth: ``schemas:read``. ``{version}`` is a major (its live row) or a full
    ``MAJOR.MINOR.PATCH`` (that exact row, whatever its status).
    """
    context = get_current_context()
    major, minor, patch = _version_from_path(version)
    return json_response(
        _serialize(_load_version(context.tenant_id, block_id, major, minor, patch)),
        convert_case=False,
        app=app,
    )


@app.get("/schemas/blocks/<block_id>/versions/<version>/artifact")
def get_block_version_artifact(block_id: str, version: str):
    """The compiled standalone artifact for one version. ``200`` / ``404`` / ``422``.

    Auth: ``schemas:read``.

    **This is the route a metadata validator calls.** A validator writing one namespace's
    metadata asks "what does this block major declare", and before this route existed there
    was no answer to it, which is why both ``schema_validator_adapter`` modules, the entity
    field-set resolver and the prompts output-contract gateway all stayed on the retired model's
    ``/schemas/{typedSchema}/{id}/resolve``.

    The response deliberately mirrors that retired-model shape key-for-key —
    ``compiledSchema``/``contentHash``/``resolvedVersion``/``schemaStatus`` — because four
    consumers already read exactly those four, and inventing new names would turn a path
    change into four coordinated shape changes for no gain.

    ``resolvedVersion`` and ``version`` are the full ``MAJOR.MINOR.PATCH`` of the row served;
    ``contentHash`` changes with every published row, so a cache keyed by it refreshes by
    itself. A draft has no artifact: it is not a contract.
    """
    context = get_current_context()
    block = _load_block(context.tenant_id, block_id)
    major, minor, patch = _version_from_path(version)
    version = _load_version(context.tenant_id, block_id, major, minor, patch)

    try:
        artifact = compile_block_major(block, version)
        resolved_fields = resolve_block_major(block, version)
    except ZeroResolvedFieldsError as exc:
        # 422 rather than an empty 200: a constraint-free document validates anything, so
        # handing one to a validator would silently disable validation for this namespace.
        raise SchemaValidationError(str(exc), field="major") from exc

    return json_response(
        {
            "blockId": block.block_id,
            "namespace": block.namespace,
            "version": f"{version.major}.{version.minor}.{version.patch}",
            "major": version.major,
            "compiledSchema": artifact,
            "contentHash": version.content_hash,
            "resolvedVersion": f"{version.major}.{version.minor}.{version.patch}",
            "schemaStatus": str(version.status),
            # What each field MEANS — display name, description, vocabulary in declared
            # order — for a consumer authoring against the block (a Pegasus segment
            # definition built from the lane it writes). Additive: the four keys above
            # are unchanged for the validators that read them.
            "fields": describe_block_fields(resolved_fields),
        },
        convert_case=False,
        app=app,
    )


def _mapping_for_publish(
    block: Block,  # noqa: ARG001 - kept so both publishers share one call shape
    references: list[BlockFieldReference],
    resolved: list[Any],
    config: BlockConfig | None = None,
    open_: bool = False,
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """The physical ``metadata.{namespace}`` sub-mapping this major requires.

    Thin wrapper over :func:`domain.mapping_generator.mapping_for_block_major`, which is where the
    derivation lives because there are TWO publishers of a major: this route, for a tenant-authored
    one, and the catalog seeder, for the platform's fourteen. Two copies of one derivation is the
    Bug-1 shape — the seeder excludes ``api/**`` from its package, so before the extraction the only
    way to give it a mapping was to write the rule a second time.

    Derived at publish time rather than by the consumer because the derivation needs the *field
    records*, which only Schema has, and because deriving it here freezes it against the same
    snapshot the content hash was computed over. A consumer that read the block back later could
    apply a mapping for a different set of fields than the one that was published, and nothing in
    either service would say so.
    """
    config = config or BlockConfig()
    return mapping_for_block_major(
        references=references,
        resolved_fields=resolved,
        indexing=config.indexing,
        loose_blob_index=config.loose_blob_index,
        open=open_,
    )


def _path_signature(field: Field) -> str:
    """A path's type as the search mapping sees it: the type, and an array's item type."""
    if field.type == "array":
        return f"array<{array_item_type(field.constraints) or '?'}>"
    return field.type


def _path_signatures(
    references: list[BlockFieldReference], snapshot: list[Field]
) -> dict[str, str]:
    by_id = {field.field_id: field for field in snapshot}
    return {
        reference.name: _path_signature(by_id[reference.field_id])
        for reference in references
        if reference.field_id in by_id
    }


def _assert_path_types_stable(
    block: Block,
    number: tuple[int, int, int],
    references: list[BlockFieldReference],
    snapshot: list[Field],
    earlier_rows: list[BlockVersion],
) -> None:
    """Refuse a version that changes the type of a path any earlier row published (SCHEMA-065).

    A tenant's search mapping only grows, so a path published as ``string`` stays ``string``
    in that index for good; a version that re-types it could never be mapped. Compared against
    EVERY earlier row of the block, superseded and archived ones included and the rows of the
    same major too, because their documents are still in the index under the old type and a
    minor must not re-type a path in place.
    """
    incoming = _path_signatures(references, snapshot)
    label = f"{number[0]}.{number[1]}.{number[2]}"
    for earlier in earlier_rows:
        if earlier.status is VersionStatus.DRAFT:
            continue
        published = _path_signatures(earlier.fields, earlier.field_snapshot)
        for path, signature in sorted(incoming.items()):
            previous = published.get(path)
            if previous is not None and previous != signature:
                raise PathTypeChangedError(
                    f"{block.namespace}@{label} declares {path!r} as {signature}, but "
                    f"{block.namespace}@{earlier.major}.{earlier.minor}.{earlier.patch} "
                    f"published it as {previous}. A published path keeps its type; use a new "
                    "field name for the new type (SCHEMA-065)."
                )


def _mapping_or_refuse(
    block: Block,
    references: list[BlockFieldReference],
    resolved: list[Any],
    config: BlockConfig | None = None,
    open_: bool = False,
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """The mapping for this major, or a 422 that stops the publish.

    Called BEFORE the major is written ``active``. It used to run after, inside the event
    emitter, which caught the ``ValueError`` and logged it: the major was then active and
    pinnable while its fields could never become queryable, and nothing told the author.
    """
    try:
        return _mapping_for_publish(block, references, resolved, config, open_)
    except ValueError as exc:
        raise UnmappableBlockError(
            f"{block.namespace!r} cannot be published because its fields cannot be mapped "
            f"for search: {exc}. Fix the field definition (for example a missing array "
            "`items` type or an unsupported type) and publish again (SCHEMA-068)."
        ) from exc


def _assert_field_budget(write_tenant: str, block: Block, published: BlockVersion) -> None:
    """Refuse a publish that takes the partition past its content-index budget (SCHEMA-067).

    Charged on the partition the major is written to: a tenant's own blocks against the
    tenant budget, the seeded catalog against the system reserve. The namespace's earlier
    majors are part of its merged mapping, because an index only grows.
    """
    kind = document_kind(block)
    if kind is None:
        return
    system = write_tenant == SYSTEM_TENANT_ID
    origin = Origin.SYSTEM if system else Origin.TENANT
    versions = [
        version
        for version in _repository.list_block_versions(write_tenant, block.block_id)
        if (version.major, version.minor, version.patch)
        != (published.major, published.minor, published.patch)
    ]
    configs = _repository.list_block_configs(write_tenant)
    own = mapping_item(block, kind, [*versions, published], configs.get(block.block_id))
    if own is None:  # pragma: no cover - ``published`` is non-draft
        return
    existing = []
    for other in _repository.list_blocks(write_tenant):
        other_kind = document_kind(other)
        if other.block_id == block.block_id or other.origin is not origin or other_kind is None:
            continue
        item = mapping_item(
            other,
            other_kind,
            _repository.list_block_versions(write_tenant, other.block_id),
            configs.get(other.block_id),
        )
        if item is not None:
            existing.append((item["namespace"], other_kind, item["mapping"]))
    check = check_budget(
        namespace=block.namespace,
        kind=kind,
        mapping=own["mapping"],
        existing=existing,
        system=system,
    )
    if check.exceeded:
        raise FieldBudgetExceededError(
            f"Publishing {block.namespace}@{published.major} would map {check.used} fields "
            f"into this tenant's {check.family} index, over its budget of {check.budget}. "
            "Remove fields from a block or archive blocks that are no longer used "
            "(SCHEMA-067)."
        )


def _published_event(
    tenant_id: str,
    block: Block,
    version: BlockVersion,
    mapping: tuple[dict[str, Any], list[str], dict[str, str]],
    publish_seq: int,
    applies_to: list[str] | None = None,
    loose_blob_index: bool = False,
) -> BlockVersionPublished:
    """The mapping-propagation signal for a major about to be written ``active``.

    Built BEFORE the write and recorded in the outbox in the same transaction as the
    version row, so a published major always has its announcement and an
    announcement never names a major that failed to persist. The relay publishes what the
    route could not, so a bus outage delays the consumers instead of silencing them.

    ``mapping`` was generated by :func:`_mapping_or_refuse` before the write, so an
    unmappable block never reaches this point. ``tenant_id`` is the partition the major is
    WRITTEN to, SYSTEM for a platform admin publishing a seeded block.

    ``applies_to`` is the block's setting at publish time. On an entity block a non-empty list
    marks an extension, which the Entity Service must not turn into a type.
    """
    mapping_body, queryable, _field_ids = mapping
    return BlockVersionPublished(
        block_id=block.block_id,
        tenant_id=tenant_id,
        namespace=block.namespace,
        version=f"{version.major}.{version.minor}.{version.patch}",
        major=version.major,
        minor=version.minor,
        patch=version.patch,
        publish_seq=publish_seq,
        plane=str(block.plane),
        field_types=_path_signatures(version.fields, version.field_snapshot),
        open=version.open,
        loose_blob_index=loose_blob_index,
        mapping=mapping_body,
        queryable_fields=sorted(queryable),
        # The ontology half. `model_dump(mode="json")` on the domain RelationshipSpec
        # gives snake_case, which is what an event detail uses — the camelCase
        # `_relationship_wire` above is the HTTP shape and would leave every consumer
        # reading `source_types` empty-handed.
        scope=str(block.scope),
        display_name=block.display_name,
        applies_to=list(applies_to or []),
        presentation=block.presentation.event_dict(),
        relationship=(version.relationship.model_dump(mode="json") if version.relationship else {}),
        fields=summarise_major(block, version),
        # The ordering fact for the type-catalog upsert. The version's OWN
        # `published_at`, not a fresh clock read at emission, and the difference
        # decides two races:
        #
        # * A REDELIVERY (or the relay's republish) carries the same stamp for the same
        #   snapshot, so it cannot overwrite a presentation PATCH that landed after it.
        # * A PATCH that commits AFTER this publish read its block carries a later
        #   `updated_at` than `published_at`, so the newer presentation wins.
        #
        # Falls back to emission time only if the version carries none, which no
        # published version does.
        updated_at=version.published_at or utc_iso(),
    )


@dataclass
class _PublishPlan:
    """Everything a publish decided, computed without writing."""

    base: BlockVersion | None
    bump: Bump
    changes: list[Change]
    number: tuple[int, int, int]
    resolved: list[Field]
    mapping: tuple[dict[str, Any], list[str], dict[str, str]]


def _plan_publish(context: Any, block: Block, draft: BlockVersion) -> _PublishPlan:
    """Validate ``draft`` in full and compute its bump and number. Writes nothing.

    The checks run in the order that fails cheapest first: the base, the classifier, every
    referenced field exists, the origin fence, member tightenings, the plane and scope
    pairings, the presentation pointers, path types against every earlier row, and the
    search mapping. ``preview`` and ``publish`` both come through here, so what preview
    promised is what publish does.
    """
    block_id = block.block_id
    write_tenant = _write_tenant(block, context.tenant_id)
    versions = _repository.list_block_versions(write_tenant, block_id)

    base: BlockVersion | None = None
    if draft.base_version is not None:
        base_major = int(draft.base_version.split(".")[0])
        # The live row of the base major, which may be newer than the row the draft was
        # copied from: a minor published in the meantime is part of the base now.
        base = live_row_of_major(versions, base_major)
        if base is None or base.status is not VersionStatus.ACTIVE:
            raise BaseVersionNotLiveError(
                f"Major {base_major} of {block.namespace!r} is no longer active, so the draft "
                "cannot build on it. Drop the draft and start from a live major."
            )

    changes = classify_changes(base, draft)
    if not changes:
        raise NoChangeError(
            "The draft is the same as its base version. Change something before publishing."
        )
    bump = max(change.bump for change in changes)
    number = next_version(bump, base, block.latest_major)

    resolved: list[Field] = []
    missing: list[str] = []
    for reference in draft.fields:
        field = _repository.get_field(context.tenant_id, reference.field_id)
        if field is None:
            missing.append(reference.field_id)
        else:
            resolved.append(field)
    if missing:
        raise SchemaValidationError(
            f"The draft of {block_id} references field(s) that do not exist in this "
            f"tenant: {sorted(missing)}. Publishing would snapshot nothing for them and "
            "produce a version that resolves to fewer fields than it declares.",
            field="fields",
        )

    # The field-origin fence. Publish is where references become resolved records, so it is
    # the only point the origin question can be asked at all.
    assert_block_fields_respect_origin(block, resolved)
    # Member tightenings become part of the contract here, against the field records this
    # publish snapshots — the only point where "does this narrow?" is answerable.
    validate_member_tightenings(draft.fields, resolved)

    _assert_plane_policy_pairing(block, draft.granularity_policy)
    _assert_scope_relationship_pairing(block, draft.relationship)
    # A draft may hold a contract filled in incrementally; the published one must name its
    # endpoints and reverse label (SCHEMA-023), because the Entity Service enforces links
    # from exactly what this version announces.
    if block.scope is Scope.RELATIONSHIP and draft.relationship is not None:
        validate_relationship_spec(draft.relationship, require_complete=True)

    # The AUTHORITATIVE presentation pointer check: publish is where the field set becomes a
    # contract, so a field job, `listColumns` or `facetOrder` entry naming a field this
    # version does not declare, or a job on a type it does not accept, is refused HERE,
    # before the event that projects it and before the display list is pruned.
    field_types_by_id = {field.field_id: str(getattr(field, "type", "")) for field in resolved}
    assert_field_jobs_allowed(block.presentation, str(block.scope), str(block.plane))
    assert_field_jobs_resolve(
        block.presentation,
        str(block.scope),
        {reference.name for reference in draft.fields},
        {
            reference.name: field_types_by_id[reference.field_id]
            for reference in draft.fields
            if field_types_by_id.get(reference.field_id)
        },
    )

    _assert_path_types_stable(block, number, draft.fields, resolved, versions)

    # The search mapping, generated against the exact snapshot about to be frozen and BEFORE
    # the write: an unmappable version is refused here as a 422 instead of becoming active
    # and never queryable.
    mapping = _mapping_or_refuse(
        block,
        draft.fields,
        resolved,
        _repository.get_block_config(write_tenant, block_id),
        draft.open,
    )
    return _PublishPlan(base, bump, changes, number, resolved, mapping)


def _publish_plan(plan: _PublishPlan) -> dict[str, Any]:
    major, minor, patch = plan.number
    return {
        "bump": plan.bump.label,
        "version": f"{major}.{minor}.{patch}",
        "baseVersion": (
            f"{plan.base.major}.{plan.base.minor}.{plan.base.patch}" if plan.base else None
        ),
        "changes": [change.to_wire() for change in plan.changes],
    }


@app.post("/schemas/blocks/<block_id>/draft/preview")
def preview_draft(block_id: str):
    """What publishing the draft would do: the bump, the new version, the changes. ``200``.

    Auth: ``schemas:update``. Writes nothing. Refuses what publish would refuse, so a clean
    preview is a promise: no change (``SCHEMA-072``), a change the bump table does not name
    (``SCHEMA-071``), a re-typed path (``SCHEMA-065``), an unmappable field (``SCHEMA-068``).
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    draft = _load_draft(_write_tenant(block, context.tenant_id), block_id)
    plan = _plan_publish(context, block, draft)
    return json_response(_publish_plan(plan), convert_case=False, app=app)


def _publish(
    context: Any, block: Block, draft: BlockVersion, plan: _PublishPlan
) -> tuple[BlockVersion, int]:
    """Write ``plan`` in one transaction and announce it. Returns the row and ``publish_seq``."""
    major, minor, patch = plan.number
    now = utc_iso()
    published = draft.model_copy(
        update={
            "major": major,
            "minor": minor,
            "patch": patch,
            "status": VersionStatus.ACTIVE,
            # THE immutability point: the snapshot, the hash and the field freeze are one
            # fact, written in one transaction. The version is in the hash, so every row
            # has its own and a cache keyed by hash refreshes by itself.
            "field_snapshot": plan.resolved,
            "content_hash": compute_artifact_hash(
                {
                    "blockId": block.block_id,
                    "version": f"{major}.{minor}.{patch}",
                    "major": major,
                    "fields": [_serialize_reference(r) for r in draft.fields],
                    "fieldSnapshot": [_serialize_field(f) for f in plan.resolved],
                }
            ),
            "published_at": now,
            "revision": 0,
        }
    )
    write_tenant = _write_tenant(block, context.tenant_id)
    _assert_field_budget(write_tenant, block, published)
    publish_seq = block.publish_seq + 1
    # An entry the new version does not carry is removed from the display list, in this
    # transaction, so a rename or a dropped field leaves nothing stale behind. Never a refusal:
    # a display setting cannot block a publish.
    previous_presentation = block.presentation
    pruned = prune_display_fields(
        previous_presentation, {reference.name for reference in draft.fields}
    )
    presentation_pruned = pruned is not previous_presentation
    if presentation_pruned:
        block = block.model_copy(update={"presentation": pruned, "updated_at": now})
    # The announcement is recorded in the same transaction as the row and carries the WRITE
    # tenant: the consumers key the projection on it.
    config = _repository.get_block_config(write_tenant, block.block_id)
    announcement = record_event(
        _published_event(
            write_tenant,
            block,
            published,
            plan.mapping,
            publish_seq,
            applies_to=list(config.applies_to) if config else [],
            loose_blob_index=bool(config and config.loose_blob_index),
        )
    )
    announcements = [announcement]
    if presentation_pruned:
        # The same transaction announces the pruned settings to the display consumers.
        announcements.append(
            record_event(
                BlockPresentationUpdated(
                    block_id=block.block_id,
                    tenant_id=write_tenant,
                    namespace=block.namespace,
                    scope=str(block.scope),
                    display_name=block.display_name,
                    status=str(block.status),
                    presentation=block.presentation.event_dict(),
                    previous_presentation=previous_presentation.event_dict(),
                    updated_at=now,
                    performed_by=str(context.user_id or ""),
                )
            )
        )
    stored = _repository.publish_version(
        write_tenant,
        block,
        published,
        supersedes=plan.base if plan.bump is not Bump.MAJOR else None,
        publish_seq=publish_seq,
        outbox=announcements,
        pruned_presentation=pruned if presentation_pruned else None,
    )
    # Committed with the version above; what the bus refuses stays for the relay.
    publish_recorded(announcements)
    return stored, publish_seq


@app.post("/schemas/blocks/<block_id>/draft/publish")
def publish_draft(block_id: str):
    """Publish the draft. ``200`` / ``404`` / ``409`` / ``422``.

    Auth: ``schemas:publish``.

    The server picks the bump (``domain.bump_classifier``): a major starts a new line at
    ``latest_major + 1``; a minor or patch is the next number of the base major, and the
    previous live row of that major becomes ``superseded`` in the same transaction,
    conditional on its hash and status. Two publishes of one major race on that condition and
    the loser gets ``409`` ``SCHEMA-063``.

    One ``TransactWriteItems`` writes the new row, supersedes the old one, deletes the draft,
    moves ``latest_major`` and ``publish_seq`` and records the ``BlockVersionPublished`` outbox
    entry. The search mapping is generated before the write, so an unmappable version is a
    ``422`` (``SCHEMA-068``) and never becomes active.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    _refuse_closed_block(block)
    draft = _load_draft(_write_tenant(block, context.tenant_id), block_id)
    assert_transition_legal(LIFECYCLE_BLOCK_VERSION, str(draft.status), str(VersionStatus.ACTIVE))
    plan = _plan_publish(context, block, draft)
    stored, _seq = _publish(context, block, draft, plan)
    return json_response(
        {**_publish_plan(plan), "version": _serialize(stored)},
        status_code=200,
        convert_case=False,
        app=app,
    )


@app.post("/schemas/blocks/<block_id>/versions/<major>/deprecate")
def deprecate_block_version(block_id: str, major: str):
    """Deprecate a published major. ``200`` / ``409``.

    Auth: ``schemas:deprecate``.

    Deprecation does **not** break records already written against the major — that is the
    whole difference between deprecate and archive. A deprecated major stays *resolvable* and
    stops being *pinnable*,
    which are two distinct flags in the contract precisely so this state can exist.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    major_number = _major_from_path(major)
    version = _load_version(context.tenant_id, block_id, major_number)

    assert_transition_legal(
        LIFECYCLE_BLOCK_VERSION, str(version.status), str(VersionStatus.DEPRECATED)
    )
    write_tenant = _write_tenant(block, context.tenant_id)
    # The contract's signal for this transition (lifecycle.json: every transition
    # emits), recorded with the status write so neither lands without the other.
    announcement = record_event(
        BlockVersionDeprecated(
            block_id=block.block_id,
            tenant_id=write_tenant,
            namespace=block.namespace,
            version=f"{version.major}.{version.minor}.{version.patch}",
            major=major_number,
            performed_by=str(context.user_id or ""),
        )
    )
    stored = _repository.put_block_version(
        write_tenant,
        version.model_copy(update={"status": VersionStatus.DEPRECATED}),
        expected_status=str(version.status),
        expected_hash=version.content_hash,
        outbox=[announcement],
    )
    publish_recorded([announcement])
    return json_response(_serialize(stored), convert_case=False, app=app)


class ArchiveRequest(BaseRequest):
    """``POST .../archive`` body. Optional; ``confirm`` is only read for the last live major."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    confirm: bool = False


@app.post("/schemas/blocks/<block_id>/versions/<major>/archive")
def archive_block_version(block_id: str, major: str):
    """Archive the live row of a deprecated major. ``200`` / ``409`` / ``422``.

    Auth: ``schemas:archive``.

    There is no guard on what still uses the major: other services hold bindings the schema
    service never reads, so a guard here could only ever see part of the picture. The impact
    route lists what the schema service knows, and the caller joins the rest.

    The one refusal is the block's **last live major** (``SCHEMA-073``): with nothing live,
    the block can no longer validate a write, so the caller must send ``confirm: true``.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    major_number = _major_from_path(major)
    body = parse_request_body(app, ArchiveRequest)
    version = _load_version(context.tenant_id, block_id, major_number)

    if version.status is not VersionStatus.DEPRECATED:
        raise MajorNotDeprecatedError(
            f"{block_id}@{major_number} is {version.status.value}. A major is archived from "
            "`deprecated` only — the intermediate state is what gives consumers a window to "
            "move off it (SCHEMA-050)."
        )

    assert_transition_legal(
        LIFECYCLE_BLOCK_VERSION, str(version.status), str(VersionStatus.ARCHIVED)
    )
    rows = _repository.list_block_versions(context.tenant_id, block_id)
    still_live = [
        other
        for other in {row.major for row in rows}
        if other != major_number and live_row_of_major(rows, other) is not None
    ]
    if not still_live and not body.confirm:
        raise LastLiveMajorError(
            f"{block.namespace}@{major_number} is the last live major of this block. Once it is "
            "archived nothing resolves, and writes to the namespace are refused. Read the "
            "impact list, then repeat the request with `confirm: true` (SCHEMA-073)."
        )
    write_tenant = _write_tenant(block, context.tenant_id)
    # Same shape as deprecate: the contract's per-transition signal, recorded with the
    # write. NOT a removal signal for the block: archiving a major after a newer one
    # published is housekeeping. "The block is gone" is `BlockArchived` (blocks.py), which is
    # what the Templates lineage consumes.
    announcement = record_event(
        BlockVersionArchived(
            block_id=block.block_id,
            tenant_id=write_tenant,
            namespace=block.namespace,
            version=f"{version.major}.{version.minor}.{version.patch}",
            major=major_number,
            performed_by=str(context.user_id or ""),
        )
    )
    stored = _repository.put_block_version(
        write_tenant,
        version.model_copy(update={"status": VersionStatus.ARCHIVED}),
        expected_status=str(version.status),
        expected_hash=version.content_hash,
        outbox=[announcement],
    )
    publish_recorded([announcement])
    return json_response(_serialize(stored), convert_case=False, app=app)


__all__ = [
    "BlockFieldReferenceRequest",
    "CreateDraftRequest",
    "DraftContentRequest",
    "ArchiveRequest",
    "archive_block_version",
    "create_draft",
    "delete_draft",
    "get_draft",
    "preview_draft",
    "publish_draft",
    "replace_draft",
    "deprecate_block_version",
    "get_block_version",
    "get_block_version_artifact",
    "list_block_versions",
]

# ---------------------------------------------------------------------------
# Reframe crop lanes (social reframe)
# ---------------------------------------------------------------------------
#
# ``POST /v1/schemas/reframe-crop-lanes`` — make sure a ratio has a crop lane.
#
# The Reframe editor and the ``smart-crop-analyze`` node save a crop plan to
# ``reframe.crop.<ratio>``. The seven preset ratios are seeded system lanes; a custom ratio
# (``5x7``) gets a TENANT lane here the first time it is needed, with exactly the fields of
# the seeded ones, published at major 1 so the first save validates against it.
#
# Why a route of its own instead of ``POST /schemas/blocks`` plus a version plus a publish:
#
# * **Who may call it.** Saving a crop plan is an asset edit (``assets:update``). Making the
#   saver also hold ``schemas:create`` and ``schemas:publish`` would turn every editor into a
#   schema author, able to mint arbitrary namespaces. This route can only ever create the one
#   fixed shape, under ``reframe.crop.``, so the edit permission is enough to call it.
# * **Idempotency in one call.** Two people opening the same custom ratio at once must end up
#   with one lane. The namespace claim is the uniqueness constraint; losing the race is read
#   back as "already exists", never as an error, and never leaves a half-created lane: the
#   block is created, its major written and published before the response returns.
#
# ``200`` with ``created: false`` when the lane exists (seeded or tenant), ``201`` with
# ``created: true`` when this call made it, ``422`` for a ratio that is not a valid W:H.

#: Same policy as the seeded crop lanes: a render instruction, not a retrieval unit.
_POLICY = GranularityPolicy(enabled=False, policy_version=1)


class EnsureCropLaneRequest(BaseRequest):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    aspect_ratio: str
    #: Free text; empty or absent is the ratio's default plan (``reframe.crop.<ratio>``).
    plan_name: str | None = None


def _lane_response(block: Block, ratio_key: str, *, created: bool, plan_name: str = "") -> Any:
    return json_response(
        {
            "namespace": block.namespace,
            "aspectRatio": ratio_key,
            "planName": plan_name,
            "created": created,
            "blockId": block.block_id,
            "origin": str(block.origin),
            "displayName": block.display_name,
            "latestMajor": block.latest_major,
        },
        status_code=201 if created else 200,
        convert_case=False,
        app=app,
    )


@app.post("/schemas/reframe-crop-lanes")
def ensure_reframe_crop_lane():
    """Return the crop lane for a ratio and optional plan name, creating a tenant lane for a custom ratio or a named plan."""
    context = get_current_context()
    body = parse_request_body(app, EnsureCropLaneRequest)
    ratio_key = normalize_ratio_key(body.aspect_ratio)
    plan_name = (body.plan_name or "").strip()
    namespace = crop_lane_namespace(ratio_key, plan_name)

    existing = _repository.get_block_by_namespace(context.tenant_id, namespace)
    if existing is not None:
        return _lane_response(existing, ratio_key, created=False, plan_name=plan_name)

    references = [
        BlockFieldReference(field_id=field_by_name(name).field_id, name=name, required=False)
        for name in REFRAME_CROP_FIELD_NAMES
    ]
    resolved = []
    for reference in references:
        record = _repository.get_field(context.tenant_id, reference.field_id)
        if record is None:
            # The seeded catalog is missing a crop field: the catalog seeder has not run
            # on this deployment yet. Refuse rather than mint a lane with fewer fields.
            raise SchemaValidationError(
                f"crop field {reference.name!r} is not seeded in this deployment yet; "
                "deploy the schema catalog before creating custom crop lanes",
                field="aspectRatio",
            )
        resolved.append(record)

    now = utc_iso()
    w, h = ratio_key.split("x")
    block = Block(
        block_id=resolve_supplied_id(None, expected_prefix=BLOCK_PREFIX),
        namespace=namespace,
        plane=Plane.SEGMENT,
        origin=Origin.TENANT,
        owner_tenant_id=context.tenant_id,
        status=BlockStatus.ACTIVE,
        # The lane shows as "<ratio> · <name>" in the Segments tab and on the player.
        display_name=f"{w.replace('_', '.')}:{h} · {plan_name}"
        if plan_name
        else f"Reframe crop {w}:{h}",
        description=(
            f"Crop plan {plan_name!r} for {w.replace('_', '.')}:{h}: one box per span, in source pixels."
            if plan_name
            else f"Crop plan for the custom {w}:{h} ratio: one box per span, in source pixels."
        ),
        scope=Scope.ASSET,
        is_output_contract=False,
        latest_major=0,
        presentation=Presentation(group="Reframe"),
        created_at=now,
        created_by=context.user_id or "",
        updated_at=now,
    )
    # Before anything is written: a crop lane that cannot be mapped must not be created.
    _mapping_or_refuse(block, references, resolved)
    try:
        _repository.claim_namespace(context.tenant_id, namespace, block.block_id)
    except Exception:  # noqa: BLE001 - a lost race is answered with the winner's lane
        winner = _repository.get_block_by_namespace(context.tenant_id, namespace)
        if winner is not None:
            return _lane_response(winner, ratio_key, created=False, plan_name=plan_name)
        raise
    stored_block = _repository.create_block(context.tenant_id, block)

    # The lane goes through the same draft and publish code as any author's block, so a lane
    # and a hand-made block cannot drift apart. It is created in the caller's own partition
    # (it is a tenant lane), so the caller's tenant IS the write tenant here.
    draft = BlockVersion(
        block_id=stored_block.block_id,
        major=0,
        status=VersionStatus.DRAFT,
        fields=references,
        granularity_policy=_POLICY,
        created_at=now,
        created_by=context.user_id or "",
    )
    _repository.put_draft(context.tenant_id, draft, expect_new=True)
    plan = _plan_publish(context, stored_block, draft)
    _published_row, publish_seq = _publish(context, stored_block, draft, plan)
    stored_block = stored_block.model_copy(
        update={"latest_major": plan.number[0], "publish_seq": publish_seq}
    )
    metrics.add_metric(name="ReframeCropLaneCreated", unit=MetricUnit.Count, value=1)
    logger.info(
        "Created a reframe crop lane",
        extra={"namespace": namespace, "block_id": stored_block.block_id, "plan_name": plan_name},
    )
    return _lane_response(stored_block, ratio_key, created=True, plan_name=plan_name)

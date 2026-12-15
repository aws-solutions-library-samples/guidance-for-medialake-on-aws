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
* **Archive is refused while any mount pins the major** (``SCHEMA-049``), and the refusal
  names the mounts. Archiving out from under a live mount leaves instances validating against
  a major that can no longer be resolved — which is why the contract makes this a hard
  precondition rather than a warning.

**The lifecycle table is the frozen contract's, not this module's.** Every transition goes
through ``domain.lifecycle``, which reads ``contracts/schema/lifecycle.json``. This
module contributes the *preconditions the contract states in prose* — field existence, name
uniqueness, the plane/policy pairing, the mount check — because those need a repository and
the contract deliberately hands them back as labels rather than pretending to evaluate them.

**The origin fence runs here**. Publish is the point where references become
resolved ``Field`` records, and therefore the only point at which "does this system block
include a tenant-origin field" is answerable at all: a ``BlockFieldReference`` carries an id
and a name and nothing else.

"""

from __future__ import annotations

import os
from typing import Any

from app import app, metrics
from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit
from domain.block_compiler import (
    compile_block_major,
    compute_artifact_hash,
    describe_block_fields,
    resolve_block_major,
)
from domain.capability import validate_default_key_policy
from domain.catalog import REFRAME_CROP_FIELD_NAMES, field_by_name
from domain.content_mappings import document_kind, mapping_item
from domain.dependents import mounts_pinning
from domain.errors import (
    BlockAcceptsNoNewVersionsError,
    FieldBudgetExceededError,
    MajorNotDeprecatedError,
    MajorNotDraftError,
    MissingGranularityPolicyError,
    MountsStillPinMajorError,
    PathTypeChangedError,
    SchemaNotFoundError,
    SchemaValidationError,
    UnexpectedGranularityPolicyError,
    UnmappableBlockError,
    ZeroResolvedFieldsError,
)
from domain.events import (
    BlockVersionArchived,
    BlockVersionDeprecated,
    BlockVersionPublished,
)
from domain.field_budget import check_budget
from domain.field_summary import SUMMARISED_SCOPES, summarise_resolved
from domain.granularity_policy import (
    GranularityPolicy,
    GranularityPolicyInvalid,
    validate_granularity_policy,
)
from domain.identifiers import BLOCK_PREFIX, resolve_supplied_id
from domain.lifecycle import LIFECYCLE_BLOCK_VERSION, assert_transition_legal
from domain.mapping_generator import array_item_type, mapping_for_block_major
from domain.member_tightenings import validate_member_tightenings
from domain.origin_fence import (
    assert_block_fields_respect_origin,
    assert_tenant_may_mutate,
    owning_tenant_for,
)
from domain.presentation import Presentation, assert_type_presentation_pointers
from domain.records import Block, BlockFieldReference, BlockVersion, Field, RelationshipSpec
from domain.reframe_crop import crop_lane_namespace, normalize_ratio_key
from domain.relationship import validate_relationship_spec
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus
from infra.constants import SYSTEM_TENANT_ID, TABLE_NAME_ENV_VAR
from infra.events import publish_recorded
from infra.events import record as record_event
from infra.record_repository import RecordRepository
from paging import decode_offset, offset_page, page_size_param
from pydantic import ConfigDict

from models import (
    GRANULARITY_ROLE_ATTRS,
    GranularityRequest,
    RelationshipSpecRequest,
    granularity_policy_wire,
)
from permissions import require_platform_schema_authority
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


class CreateBlockVersionRequest(BaseRequest):
    """``POST .../versions`` body — creates a **draft**."""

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


def _serialize_reference(reference: BlockFieldReference) -> dict[str, Any]:
    return {
        "fieldId": reference.field_id,
        "name": reference.name,
        "required": reference.required,
        "tightenings": dict(reference.tightenings or {}),
    }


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
        "major": version.major,
        "status": str(version.status),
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


def _has_platform_authority(context: Any) -> bool:
    """Whether this caller may act on the platform's behalf.

    ``require_platform_schema_authority`` signals by raising; the origin fence needs a boolean.
    Catching broadly is deliberate — any failure to establish authority means the caller does
    not have it, and a fence that let an unexpected exception through would fail OPEN.
    """
    try:
        require_platform_schema_authority(context)
    except Exception:
        return False
    return True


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
        has_platform_authority=_has_platform_authority(context),
    )
    return block


def _load_version(tenant_id: str, block_id: str, major: int) -> BlockVersion:
    version = _repository.get_block_version(tenant_id, block_id, major)
    if version is None:
        raise SchemaNotFoundError(f"No major {major} on block {block_id!r}.")
    return version


def _major_from_path(raw: str) -> int:
    """The path's ``{major}`` as an int.

    Refused rather than coerced: ``int("1.0")`` raises and ``int("01")`` is 1, so a caller
    addressing ``versions/01`` and one addressing ``versions/1`` would hit the same record
    through two URLs. A major is an integer identity, not a formatted number.
    """
    if not raw.isdigit() or (len(raw) > 1 and raw.startswith("0")):
        raise SchemaValidationError(
            f"major {raw!r} is not a plain positive integer. A major is an integer identity, "
            "so `01` and `1` must not be two URLs for one record.",
            field="major",
        )
    value = int(raw)
    if value < 1:
        raise SchemaValidationError("major must be >= 1.", field="major")
    return value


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
    body: CreateBlockVersionRequest,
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


@app.post("/schemas/blocks/<block_id>/versions")
def create_block_version(block_id: str):
    """Create a **draft** major. ``201`` / ``422``.

    Auth: ``schemas:create``.

    The major number is **derived**, never supplied: it is ``latest_major + 1``. A
    caller-chosen major would let two drafts claim one number, and the major is what a mount
    pins — so the collision would surface as a mount resolving to the wrong field set.

    Name uniqueness is ``(blockId, major, name)`` and is enforced **inside the single
    ``BlockVersion`` item write** by the record's own validator, not against a GSI. A GSI is
    neither unique nor strongly consistent, so a check-then-write against one admits two
    field ids under one name on concurrent creates.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    body = parse_request_body(app, CreateBlockVersionRequest)

    # The block LINEAGE has its own lifecycle (contracts/schema/lifecycle.json):
    # `deprecated` and `archived` both say `acceptsNewVersions: false`. Only the
    # per-major lifecycle was read here, so a deprecated block — "this concept is
    # going away" — still took a fresh major, and the governance signal that
    # PATCH recorded changed nothing.
    if block.status is not BlockStatus.ACTIVE:
        raise BlockAcceptsNoNewVersionsError(
            f"Block {block_id!r} is {block.status.value} and accepts no new majors. Existing "
            "majors keep their own lifecycle; a new contract line needs an active block."
        )

    if not body.fields:
        raise SchemaValidationError(
            "A major must reference at least one field. An empty major compiles to a block "
            "that declares nothing, which is indistinguishable from a block nobody "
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
        # agreement with the endpoint lists); completeness waits for publish, so a contract
        # can still be filled in over several saves.
        validate_relationship_spec(relationship, require_complete=False)

    key_policy = list(body.key_policy or [])
    _assert_key_policy(block, key_policy, {reference.name for reference in body.fields})

    next_major = block.latest_major + 1

    # Defence in depth against a stale `latest_major`. The counter is the only input to the
    # derived major, so a counter that failed to advance silently aims the write at a major
    # that already exists — and `put_block_version` is an unconditional put. That is exactly
    # how a published major got overwritten with an empty draft. Deriving the number is still
    # right (a caller-chosen major would let two drafts claim one), so the fix is to refuse
    # rather than to trust the counter: an immutable record must not be destroyable by an
    # arithmetic slip somewhere else.
    #
    # A DRAFT at that number is a different case and is replaced, not refused. `latest_major`
    # advances only when a major is published, so a draft that was created and never
    # published (a publish that failed after the create, an abandoned edit) holds the next
    # number; refusing it blocked every later version of the block for good, because no
    # route edits or deletes a draft. A draft is mutable, unpinnable and unresolvable by
    # contract, so the newer one replacing it changes nothing anything depends on.
    existing = _repository.get_block_version(context.tenant_id, block_id, next_major)
    replaces_draft = existing is not None and existing.status is VersionStatus.DRAFT
    if existing is not None and not replaces_draft:
        raise SchemaValidationError(
            f"{block_id}@{next_major} already exists with status {existing.status.value!r}, so the "
            "derived next major collides with it. A published major is immutable — this is a "
            "stale `latestMajor` on the block, not a caller error (SCHEMA-048).",
            field="major",
        )

    now = utc_iso()
    version = BlockVersion(
        block_id=block_id,
        major=next_major,
        # From the contract's `initial` for this lifecycle. A new major is a DRAFT: not
        # pinnable, not resolvable, accepting no instance writes.
        status=VersionStatus.DRAFT,
        fields=[
            BlockFieldReference(
                field_id=reference.field_id,
                name=reference.name,
                required=reference.required,
                tightenings=dict(reference.tightenings or {}),
            )
            for reference in body.fields
        ],
        # Empty by construction in draft — the record validator refuses a draft carrying a
        # snapshot, because a snapshot before publication pins values still being edited.
        field_snapshot=[],
        granularity_policy=policy,
        relationship=relationship,
        key_policy=key_policy,
        created_at=now,
        created_by=context.user_id or "",
    )

    # Conditional create: two concurrent creates that both derived the same
    # next major cannot both land — the second gets SCHEMA-063 instead of
    # silently replacing the first draft. The pre-read above stays as the
    # friendlier diagnosis for a stale counter; this is the guarantee.
    # Conditional either way: a create must not land on a major that appeared
    # meanwhile (SCHEMA-063), and a replace must not land on a draft that was published
    # meanwhile — the condition on its status is what keeps that publish immutable.
    stored = _repository.put_block_version(
        _write_tenant(block, context.tenant_id),
        version,
        **(
            {"expected_status": str(VersionStatus.DRAFT)}
            if replaces_draft
            else {"expect_new": True}
        ),
    )
    return json_response(_serialize(stored), status_code=201, convert_case=False, app=app)


@app.get("/schemas/blocks/<block_id>/versions/<major>")
def get_block_version(block_id: str, major: str):
    """Get one major, including its field snapshot. ``200`` / ``404``.

    Auth: ``schemas:read``.
    """
    context = get_current_context()
    return json_response(
        _serialize(_load_version(context.tenant_id, block_id, _major_from_path(major))),
        convert_case=False,
        app=app,
    )


@app.get("/schemas/blocks/<block_id>/versions/<major>/artifact")
def get_block_version_artifact(block_id: str, major: str):
    """The compiled standalone artifact for one major. ``200`` / ``404`` / ``422``.

    Auth: ``schemas:read``.

    **This is the route a metadata validator calls.** A composition
    (``POST /schemas/compositions/resolve``) answers "what shape is this instance", which is
    the join of a profile set. A validator writing one namespace's metadata asks the narrower
    question — "what does this block major declare" — and before this route existed there was
    no answer to it, which is why both ``schema_validator_adapter`` modules, the entity
    field-set resolver and the prompts output-contract gateway all stayed on the retired model's
    ``/schemas/{typedSchema}/{id}/resolve``.

    The response deliberately mirrors that retired-model shape key-for-key —
    ``compiledSchema``/``contentHash``/``resolvedVersion``/``schemaStatus`` — because four
    consumers already read exactly those four, and inventing new names would turn a path
    change into four coordinated shape changes for no gain.

    ``resolvedVersion`` is the major as a string. The retired model carried a full semver because its
    versions were semver; a major IS the version, so there is nothing else honest to put
    here, and the field is kept rather than dropped so a consumer's memo key
    ``(schemaId, major, resolvedVersion, contentHash)`` keeps its arity.

    A **draft is refused** (422). It carries no field snapshot, it is not a contract, and no
    mount can pin it — so there is nothing for a validator to enforce against yet.
    """
    context = get_current_context()
    block = _load_block(context.tenant_id, block_id)
    version = _load_version(context.tenant_id, block_id, _major_from_path(major))

    if version.status is VersionStatus.DRAFT:
        # A draft is refused rather than compiled, and that is a contract statement rather
        # than a limitation of the resolver. Every consumer of this route validates instance
        # data against a major a mount pins, and a mount can only pin an `active` one. Serving
        # a draft would let a validator enforce a shape that is still moving, so a payload
        # accepted today could be refused tomorrow with no version change to point at — which
        # is the "published is not queryable" confusion in its worse form.
        raise SchemaValidationError(
            f"Major {version.major} of {block.namespace!r} is a draft and has no artifact. "
            "A draft carries no field snapshot and is not a contract — publish it first.",
            field="major",
        )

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
            "major": version.major,
            "compiledSchema": artifact,
            "contentHash": version.content_hash,
            "resolvedVersion": str(version.major),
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
    block: Block, references: list[BlockFieldReference], resolved: list[Any]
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
    return mapping_for_block_major(
        namespace_extension_slot=block.extension_slot,
        references=references,
        resolved_fields=resolved,
    )


def _field_summaries_for_publish(
    block: Block, version: BlockVersion
) -> list[dict[str, Any]] | None:
    """The type-catalog field summary for an entity or relationship major.

    Resolved from the SAME snapshot the content hash covers, through the resolver the
    artifact route uses, so the summary describes exactly the fields a validator of this
    major would see, tightened vocabularies and mount-level ``required`` included. ``None``
    for a scope no type catalog projects, and for a summary past its byte budget (logged):
    consumers read ``None`` as unknown. A major that resolves to no fields cannot have been
    published (SCHEMA-015), so that failure is logged rather than raised: emission must never
    fail a publish that has already committed.
    """
    scope = str(block.scope)
    try:
        resolved = resolve_block_major(block, version)
    except ZeroResolvedFieldsError:
        logger.exception(
            "Cannot summarise the fields of %s@%s for the type catalog",
            block.block_id,
            version.major,
        )
        return None
    summary = summarise_resolved(scope, resolved)
    if summary is None and scope in SUMMARISED_SCOPES:
        logger.warning(
            "Field summary of %s@%s exceeds its event budget; the type catalog will treat "
            "the type's fields as unknown",
            block.block_id,
            version.major,
        )
    return summary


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
    tenant_id: str,
    block: Block,
    major: int,
    references: list[BlockFieldReference],
    snapshot: list[Field],
) -> None:
    """Refuse a major that changes the type of a path an earlier major published (SCHEMA-065).

    A tenant's search mapping only grows, so a path published as ``string`` stays ``string``
    in that index for good; a major that re-types it could never be mapped. Compared against
    every non-draft major, including archived ones, because their documents are still in the
    index under the old type.
    """
    incoming = _path_signatures(references, snapshot)
    for earlier in _repository.list_block_versions(tenant_id, block.block_id):
        if earlier.major == major or earlier.status is VersionStatus.DRAFT:
            continue
        published = _path_signatures(earlier.fields, earlier.field_snapshot)
        for path, signature in sorted(incoming.items()):
            previous = published.get(path)
            if previous is not None and previous != signature:
                raise PathTypeChangedError(
                    f"{block.namespace}@{major} declares {path!r} as {signature}, but "
                    f"{block.namespace}@{earlier.major} published it as {previous}. A "
                    "published path keeps its type; use a new field name for the new type "
                    "(SCHEMA-065)."
                )


def _mapping_or_refuse(
    block: Block, references: list[BlockFieldReference], resolved: list[Any]
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """The mapping for this major, or a 422 that stops the publish.

    Called BEFORE the major is written ``active``. It used to run after, inside the event
    emitter, which caught the ``ValueError`` and logged it: the major was then active and
    pinnable while its fields could never become queryable, and nothing told the author.
    """
    try:
        return _mapping_for_publish(block, references, resolved)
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
        if version.major != published.major
    ]
    own = mapping_item(block, kind, [*versions, published])
    if own is None:  # pragma: no cover - ``published`` is non-draft
        return
    existing = []
    for other in _repository.list_blocks(write_tenant):
        other_kind = document_kind(other)
        if other.block_id == block.block_id or other.origin is not origin or other_kind is None:
            continue
        item = mapping_item(
            other, other_kind, _repository.list_block_versions(write_tenant, other.block_id)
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
) -> BlockVersionPublished:
    """The mapping-propagation signal for a major about to be written ``active``.

    Built BEFORE the write and recorded in the outbox in the same transaction as the
    version row, so a published major always has its announcement and an
    announcement never names a major that failed to persist. The relay publishes what the
    route could not, so a bus outage delays the consumers instead of silencing them.

    ``mapping`` was generated by :func:`_mapping_or_refuse` before the write, so an
    unmappable block never reaches this point. ``tenant_id`` is the partition the major is
    WRITTEN to, SYSTEM for a platform admin publishing a seeded block.
    """
    mapping_body, queryable, field_ids = mapping
    return BlockVersionPublished(
        block_id=block.block_id,
        tenant_id=tenant_id,
        namespace=block.namespace,
        major=version.major,
        plane=str(block.plane),
        mapping=mapping_body,
        queryable_fields=sorted(queryable),
        field_ids=field_ids,
        # The ontology half. `model_dump(mode="json")` on the domain RelationshipSpec
        # gives snake_case, which is what an event detail uses — the camelCase
        # `_relationship_wire` above is the HTTP shape and would leave every consumer
        # reading `source_types` empty-handed.
        scope=str(block.scope),
        display_name=block.display_name,
        presentation=block.presentation.model_dump(mode="json"),
        relationship=(version.relationship.model_dump(mode="json") if version.relationship else {}),
        key_policy=list(version.key_policy),
        fields=_field_summaries_for_publish(block, version),
        content_hash=version.content_hash,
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


@app.post("/schemas/blocks/<block_id>/versions/<major>/publish")
def publish_block_version(block_id: str, major: str):
    """Publish a draft major. ``200`` / ``404`` / ``409`` / ``422``.

    Auth: ``schemas:publish``.

    ``200`` with the now-active major. The version row and its
    ``BlockVersionPublished`` outbox entry commit in ONE ``TransactWriteItems``; the route
    then publishes the entry, and the schema outbox relay publishes it if the bus refused.
    The search mapping is generated before the write, so an unmappable major is a ``422``
    (``SCHEMA-068``) and never becomes active. The indexes service applies the mapping to
    each tenant's content index and reports it in ``ContentIndexReconciled``.

    The contract's preconditions are satisfied here in the order that fails cheapest first:

    1. the transition is legal (``draft -> active``);
    2. every referenced field **exists and is readable in this tenant** — a dangling
       reference would snapshot nothing and produce a major that resolves to fewer fields
       than it declares;
    3. the **origin fence** — a system block may not include a tenant-origin
       field, and this is the only point the question is answerable because it needs the
       resolved records;
    4. the plane/policy pairing, re-checked because the block's plane is immutable but this
       major was created separately and a policy could have been added or dropped since.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    major_number = _major_from_path(major)
    version = _load_version(context.tenant_id, block_id, major_number)

    if version.status is not VersionStatus.DRAFT:
        # Its own code rather than the generic illegal-transition one: "not a draft" is the
        # single most likely publish failure and its remedy — open a new major — differs from
        # every other transition refusal.
        raise MajorNotDraftError(
            f"{block_id}@{major_number} is {version.status.value}, not draft, so there is "
            "nothing to publish. A published major is immutable; a change is a new major "
            "(SCHEMA-048)."
        )

    assert_transition_legal(LIFECYCLE_BLOCK_VERSION, str(version.status), str(VersionStatus.ACTIVE))

    resolved = []
    missing: list[str] = []
    for reference in version.fields:
        field = _repository.get_field(context.tenant_id, reference.field_id)
        if field is None:
            missing.append(reference.field_id)
        else:
            resolved.append(field)
    if missing:
        raise SchemaValidationError(
            f"{block_id}@{major_number} references field(s) that do not exist in this "
            f"tenant: {sorted(missing)}. Publishing would snapshot nothing for them and "
            "produce a major that resolves to fewer fields than it declares.",
            field="fields",
        )

    # The field-origin fence. Publish is where references become resolved records, so it is the
    # only point the origin question can be asked at all.
    assert_block_fields_respect_origin(block, resolved)
    # Member tightenings become part of the contract here, against the field records this
    # publish snapshots — the only point where "does this narrow?" is answerable.
    validate_member_tightenings(version.fields, resolved)

    _assert_plane_policy_pairing(block, version.granularity_policy)
    _assert_scope_relationship_pairing(block, version.relationship)
    # A draft may hold a contract filled in incrementally; the published one must name its
    # endpoints and reverse label (SCHEMA-023), because the Entity Service enforces links
    # from exactly what this major announces.
    if block.scope is Scope.RELATIONSHIP and version.relationship is not None:
        validate_relationship_spec(version.relationship, require_complete=True)

    # The AUTHORITATIVE presentation pointer check. Create and PATCH
    # validate opportunistically (a block starts with no fields), but publish is
    # where the field set becomes a contract — so a `titleField`/`listColumns`/
    # `facetOrder` entry naming a field this major does not declare is refused
    # HERE, before the event that projects it into the entity type catalog. An
    # unchecked pointer is inert: the card slot renders blank, the header falls
    # back, and nothing anywhere says why.
    field_types_by_id = {field.field_id: str(getattr(field, "type", "")) for field in resolved}
    assert_type_presentation_pointers(
        block.presentation,
        str(block.scope),
        {reference.name for reference in version.fields},
        # Publish resolved every field record above, so the geo role can be checked
        # for its TYPE here rather than only for its existence.
        {
            reference.name: field_types_by_id[reference.field_id]
            for reference in version.fields
            if field_types_by_id.get(reference.field_id)
        },
    )

    _assert_path_types_stable(context.tenant_id, block, major_number, version.fields, resolved)

    # The search mapping, generated against the exact snapshot about to be frozen and BEFORE
    # the status flips: an unmappable major is refused here as a 422 instead of becoming
    # active and never queryable.
    mapping = _mapping_or_refuse(block, version.fields, resolved)

    now = utc_iso()
    published = version.model_copy(
        update={
            "status": VersionStatus.ACTIVE,
            # THE immutability point: the snapshot, the hash and the field freeze
            # are one fact. `put_block_version` writes them together.
            "field_snapshot": resolved,
            "content_hash": compute_artifact_hash(
                {
                    "blockId": block_id,
                    "major": major_number,
                    "fields": [_serialize_reference(r) for r in version.fields],
                    "fieldSnapshot": [_serialize_field(f) for f in resolved],
                }
            ),
            "published_at": now,
        }
    )
    # Conditioned on the major still being the draft we read: a second
    # publish, or an in-place draft edit racing this one, loses with SCHEMA-063
    # instead of one write silently replacing the other.
    write_tenant = _write_tenant(block, context.tenant_id)
    _assert_field_budget(write_tenant, block, published)
    # The announcement is recorded in the same transaction as the version row and carries
    # the WRITE tenant: the consumers key the projection on it.
    announcement = record_event(_published_event(write_tenant, block, published, mapping))
    stored = _repository.put_block_version(
        write_tenant,
        published,
        expected_status=str(VersionStatus.DRAFT),
        outbox=[announcement],
    )

    # Advance the block's `latest_major` to the major just published.
    #
    # **Without this, the next `POST /versions` OVERWRITES this one.** The major number is
    # derived as `latest_major + 1`, `latest_major` starts at 0, and publishing used to leave
    # it there — so a second draft was minted as major 1 again and `put_block_version` wrote
    # straight over the published record, destroying the field snapshot and content hash that
    # This is "THE immutability point". Any mount pinned to `@1` then resolved a draft
    # with no snapshot. Found by publishing a major and then asking for another one.
    #
    # Written AFTER the version, so a failure here leaves a published major with a stale
    # counter — recoverable, and the create route now refuses to overwrite it regardless —
    # rather than advancing the counter past a major that failed to persist.
    if block.latest_major < published.major:
        # Monotonic, conditional: a concurrent publish of a HIGHER major cannot be
        # regressed by this one.
        _repository.advance_latest_major(write_tenant, block_id, published.major)

    # Committed with the version above; what the bus refuses stays for the relay.
    publish_recorded([announcement])

    # No `mountVerdicts`: per-mount advance/hold verdicts were never computed and the
    # promise was dropped. A new major is a new contract
    # line; mounts move to it by an explicit mount edit.
    return json_response(
        {
            "version": _serialize(stored),
            "breakingChanges": [],
        },
        status_code=200,
        convert_case=False,
        app=app,
    )


@app.post("/schemas/blocks/<block_id>/versions/<major>/deprecate")
def deprecate_block_version(block_id: str, major: str):
    """Deprecate a published major. ``200`` / ``409``.

    Auth: ``schemas:deprecate``.

    Deprecation does **not** break existing mounts — that is the whole difference between
    deprecate and archive. A deprecated major stays *resolvable* and stops being *pinnable*,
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
            major=major_number,
            performed_by=str(context.user_id or ""),
        )
    )
    stored = _repository.put_block_version(
        write_tenant,
        version.model_copy(update={"status": VersionStatus.DEPRECATED}),
        expected_status=str(version.status),
        outbox=[announcement],
    )
    publish_recorded([announcement])
    return json_response(_serialize(stored), convert_case=False, app=app)


@app.post("/schemas/blocks/<block_id>/versions/<major>/archive")
def archive_block_version(block_id: str, major: str):
    """Archive a deprecated major. ``200`` / ``409``.

    Auth: ``schemas:archive``.

    **Refused while any mount still pins this major** (``SCHEMA-049``), with the mounts
    named. This is a hard precondition rather than a warning because archiving out from under
    a live mount leaves instances validating against a major that can no longer be resolved —
    and the symptom is a validation failure on data that was correct when it was written.

    Checked *before* the transition so the more specific refusal wins. A caller archiving an
    ``active`` major with live mounts has two problems, and being told about the state first
    would hide the one that survives fixing the state.
    """
    context = get_current_context()
    block = _load_block_for_mutation(context, block_id)
    major_number = _major_from_path(major)
    version = _load_version(context.tenant_id, block_id, major_number)

    # The mounts themselves, over every profile this caller can see (its tenant plus the
    # SYSTEM catalog). This read used to be a `BLOCKMAJOR#` dependency index that nothing
    # wrote, so the guard never fired and a mounted major was archived with a 200.
    pinning = mounts_pinning(_repository.list_profiles(context.tenant_id), block_id, major_number)
    if pinning:
        profiles = sorted(
            {
                (p.profile.display_name or p.profile.profile_id, p.profile.profile_id)
                for p in pinning
            }
        )
        named = ", ".join(f"{name!r} ({profile_id})" for name, profile_id in profiles)
        raise MountsStillPinMajorError(
            f"{block.namespace}@{major_number} is still mounted by {len(pinning)} mount(s) in "
            f"profile(s) {named}. Archiving would leave their instances validating against a "
            "major that can no longer be resolved. Move those mounts to another major or "
            "remove them, then archive (SCHEMA-049)."
        )

    if version.status is not VersionStatus.DEPRECATED:
        raise MajorNotDeprecatedError(
            f"{block_id}@{major_number} is {version.status.value}. A major is archived from "
            "`deprecated` only — the intermediate state is what gives consumers a window to "
            "move off it (SCHEMA-050)."
        )

    assert_transition_legal(
        LIFECYCLE_BLOCK_VERSION, str(version.status), str(VersionStatus.ARCHIVED)
    )
    write_tenant = _write_tenant(block, context.tenant_id)
    # Same shape as deprecate: the contract's per-transition signal, recorded with the
    # write. NOT a removal signal for the block — after an update mints major 2, archiving
    # major 1 is housekeeping. "The block is gone" is `BlockArchived` (blocks.py), which is
    # what the Templates lineage consumes.
    announcement = record_event(
        BlockVersionArchived(
            block_id=block.block_id,
            tenant_id=write_tenant,
            namespace=block.namespace,
            major=major_number,
            performed_by=str(context.user_id or ""),
        )
    )
    stored = _repository.put_block_version(
        write_tenant,
        version.model_copy(update={"status": VersionStatus.ARCHIVED}),
        expected_status=str(version.status),
        outbox=[announcement],
    )
    publish_recorded([announcement])
    return json_response(_serialize(stored), convert_case=False, app=app)


__all__ = [
    "BlockFieldReferenceRequest",
    "CreateBlockVersionRequest",
    "archive_block_version",
    "create_block_version",
    "deprecate_block_version",
    "get_block_version",
    "get_block_version_artifact",
    "list_block_versions",
    "publish_block_version",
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
        extension_slot=None,
        latest_major=0,
        presentation=Presentation(group="Reframe"),
        created_at=now,
        created_by=context.user_id or "",
        updated_at=now,
    )
    # Before anything is written: a crop lane that cannot be mapped must not be created.
    crop_mapping = _mapping_or_refuse(block, references, resolved)
    try:
        _repository.claim_namespace(context.tenant_id, namespace, block.block_id)
    except Exception:  # noqa: BLE001 - a lost race is answered with the winner's lane
        winner = _repository.get_block_by_namespace(context.tenant_id, namespace)
        if winner is not None:
            return _lane_response(winner, ratio_key, created=False, plan_name=plan_name)
        raise
    stored_block = _repository.create_block(context.tenant_id, block)

    version = BlockVersion(
        block_id=stored_block.block_id,
        major=1,
        status=VersionStatus.ACTIVE,
        fields=references,
        field_snapshot=resolved,
        granularity_policy=_POLICY,
        content_hash=compute_artifact_hash(
            {
                "blockId": stored_block.block_id,
                "major": 1,
                "fields": [_serialize_reference(r) for r in references],
                "fieldSnapshot": [_serialize_field(f) for f in resolved],
            }
        ),
        published_at=now,
        created_at=now,
        created_by=context.user_id or "",
    )
    # The lane is created in the caller's own partition (it is a tenant lane), so the
    # caller's tenant IS the write tenant here. Its announcement commits with the major.
    lane_tenant = context.tenant_id
    announcement = record_event(_published_event(lane_tenant, stored_block, version, crop_mapping))
    _repository.put_block_version(
        context.tenant_id, version, expect_new=True, outbox=[announcement]
    )
    _repository.advance_latest_major(context.tenant_id, stored_block.block_id, 1)
    stored_block = stored_block.model_copy(update={"latest_major": 1})
    publish_recorded([announcement])
    metrics.add_metric(name="ReframeCropLaneCreated", unit=MetricUnit.Count, value=1)
    logger.info(
        "Created a reframe crop lane",
        extra={"namespace": namespace, "block_id": stored_block.block_id, "plan_name": plan_name},
    )
    return _lane_response(stored_block, ratio_key, created=True, plan_name=plan_name)

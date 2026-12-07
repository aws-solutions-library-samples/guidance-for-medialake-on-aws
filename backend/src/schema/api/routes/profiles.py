"""The axis, profile and mount routes (fourth resource family).

Eleven operations: ``GET``/``POST /v1/schemas/axes``, ``GET /v1/schemas/axes/{axisId}``,
``GET``/``POST /v1/schemas/profiles``, ``GET``/``PATCH /v1/schemas/profiles/{profileId}``,
``GET``/``POST /v1/schemas/profiles/{profileId}/mounts`` and
``GET``/``PATCH``/``DELETE /v1/schemas/profiles/{profileId}/mounts/{mountId}``.

**This is the family the ``If-Match`` requirement was built for.** A lost update on a mount
table is not a merge conflict a user notices: two admins editing one profile concurrently both
succeed, the second silently discards the first's mount, and the only symptom is a **compiled
artifact missing a block** — which reads as a schema modelling mistake and gets diagnosed as
one. Every mutating profile and mount operation therefore requires it, enforced through
``preconditions`` so the 428-vs-412 distinction is made in one place.

**``revision`` is why an edit takes effect at all**, and it is bumped on *every*
mutation of the profile or any of its mounts. The original compilation cache key was
``hash(sorted(profileIds) + sorted(blockId@major))``, which a new mount, a moved path, a
narrowed enum, a new ``required`` and a changed cardinality **all leave completely unchanged**
— so a correct edit would pass every check and still compile to the pre-edit artifact. The
revision is part of the key, so bumping it is not bookkeeping: it is the mechanism.

**Two validation layers, deliberately separate.** ``validate_mount_authoring`` checks one
mount against the block it targets (shape declared, tightenings narrow-only and naming real
fields, no capability tightening, plane compatibility). ``validate_profile_set`` checks the
*set* for the conflict taxonomy — two blocks at one path, one block at two majors, an empty
constraint meet, one block twice on one asset, two profiles from one exclusive axis. A single
mount can be individually valid and still make the set incoherent, which is why adding one
re-validates the whole profile rather than just the addition.

Like the three families before it, nothing here touches the compiled-artifact path.

"""

from __future__ import annotations

import os
from typing import Any

from app import app
from aws_lambda_powertools import Logger
from domain.co_occurrence import (
    ProfileSelector,
    ProposedMount,
    assert_edit_accepted,
    assignable_sets,
    check_profile_edit,
)
from domain.conflicts import (
    MountAuthoringContext,
    assert_scope_compatible,
    validate_mount_authoring,
    validate_profile_set,
)
from domain.errors import SchemaNotFoundError, SchemaValidationError
from domain.events import PathRemovalRequested
from domain.identifiers import AXIS_PREFIX, MOUNT_PREFIX, PROFILE_PREFIX, resolve_supplied_id
from domain.mount_table import effective_mount_table
from domain.origin_fence import assert_tenant_may_mutate, owning_tenant_for
from domain.path_removal import PathRemovalPlan, plan_path_removal, reindex_required
from domain.records import Axis, Block, Mount, SchemaProfile
from domain.vocabulary import Assignment, Cardinality, MountKind, Origin, Plane
from infra.constants import SYSTEM_TENANT_ID, TABLE_NAME_ENV_VAR
from infra.events import publish_recorded
from infra.events import record as record_event
from infra.record_repository import RecordRepository
from paging import decode_offset, offset_page, page_size_param, sort_items, sort_param
from preconditions import assert_if_match, compute_etag
from pydantic import ConfigDict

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


class CreateAxisRequest(BaseRequest):
    """``POST /v1/schemas/axes`` body.

    ``exclusive`` is **required with no default**, which is the one thing about this request
    worth arguing over. An exclusive axis must resolve for *every* instance — failing to
    resolve blocks ingestion — which is why ``mediaType`` carries ``other`` and
    ``mediaFormat`` carries ``unknown``. Defaulting the flag either way silently commits an
    author to a resolution guarantee they did not make, or drops one they assumed.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    axis_id: str | None = None
    display_name: str = ""
    exclusive: bool
    assignment: str = "asserted"


class CreateSchemaProfileRequest(BaseRequest):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    profile_id: str | None = None
    display_name: str = ""
    axis_id: str = ""
    axis_value: str = ""
    assignment: str = "asserted"


class UpdateSchemaProfileRequest(BaseRequest):
    """Presentation and assignment only.

    ``axisId`` and ``axisValue`` are absent on purpose: a profile's axis binding is what
    selects it, so changing it re-points every instance that resolved through it — a different
    binding is a different profile.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    display_name: str | None = None
    assignment: str | None = None


class CreateMountRequest(BaseRequest):
    """``POST .../mounts`` body.

    Neither ``cardinality`` nor ``required`` has a default here even though the record does,
    because a mount declaring neither has **not made the shape decision** (``SCHEMA-057``) and
    defaulting it would pick one silently. A block cannot declare its own cardinality — the
    wrapper differs per mount — so there is nowhere else for the decision to come from.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    mount_id: str | None = None
    kind: str = "path"
    block_id: str
    major: int
    path: str = ""
    parent_block_id: str | None = None
    slot_name: str | None = None
    cardinality: str | None = None
    #: Which renditions a representation-scope block applies to (``["proxy"]``); empty means
    #: every representation. Refused on any other scope by ``Mount.validate_against_block``.
    #: ``position`` is gone: a representation block says by its scope that it describes a
    #: rendition, so ``extra="forbid"`` answers 422 to a body that still sends it.
    purposes: list[str] | None = None
    required: bool | None = None
    tightenings: dict[str, Any] | None = None


class UpdateMountRequest(BaseRequest):
    """Mutable mount attributes.

    ``path``, ``kind``, ``blockId``, ``parentBlockId`` and ``slotName`` are **not** here: they
    are the mount's identity and its address. Moving a block to a different path is a new
    mount plus a removal, not an edit — an in-place move would leave every instance's stored
    data at the old path with nothing recording that it moved.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    major: int | None = None
    cardinality: str | None = None
    purposes: list[str] | None = None
    required: bool | None = None
    tightenings: dict[str, Any] | None = None


def _serialize_axis(axis: Axis) -> dict[str, Any]:
    return {
        "axisId": axis.axis_id,
        "displayName": axis.display_name,
        "exclusive": axis.exclusive,
        "origin": str(axis.origin),
        "ownerTenantId": axis.owner_tenant_id,
        "assignment": str(axis.assignment),
    }


def _serialize_mount(mount: Mount) -> dict[str, Any]:
    return {
        "mountId": mount.mount_id,
        "kind": str(mount.kind),
        "blockId": mount.block_id,
        "major": mount.major,
        "path": mount.path,
        "parentBlockId": mount.parent_block_id,
        "slotName": mount.slot_name,
        "cardinality": str(mount.cardinality),
        "purposes": list(mount.purposes),
        "required": mount.required,
        "tightenings": dict(mount.tightenings or {}),
        "revision": mount.revision,
    }


def _serialize_profile(profile: SchemaProfile, mounts: list[Mount]) -> dict[str, Any]:
    return {
        "profileId": profile.profile_id,
        "displayName": profile.display_name,
        "axisId": profile.axis_id,
        "axisValue": profile.axis_value,
        "assignment": str(profile.assignment),
        "origin": str(profile.origin),
        "ownerTenantId": profile.owner_tenant_id,
        "revision": profile.revision,
        "mounts": [_serialize_mount(m) for m in mounts],
    }


#: ``GET /schemas/profiles?sort=`` keys. ``profileId`` is also the tie-break.
_PROFILE_SORT_KEYS = {
    "displayName": lambda p: p.display_name or "",
    "profileId": lambda p: p.profile_id,
}


def _page_size() -> int:
    """``pageSize``: default 50, clamped to 200; 0, negative or non-integer is a 422."""
    return page_size_param(
        app.current_event.get_query_string_value("pageSize"),
        default=_DEFAULT_PAGE_SIZE,
        maximum=_MAX_PAGE_SIZE,
    )


def _origin_for_supplied_id(context: Any, supplied: str | None) -> tuple[Origin, str | None]:
    """Resolve origin for a create that may supply an id.

    Same rule as the field and block routes: supplying an id is permitted, landing it in the
    **system** partition needs platform authority, and a caller without it gets a tenant
    record rather than a 403 — it asked for an id, not for system ownership.
    """
    if not supplied:
        return Origin.TENANT, context.tenant_id
    if not _has_platform_authority(context):
        return Origin.TENANT, context.tenant_id
    return Origin.SYSTEM, None


def _has_platform_authority(context: Any) -> bool:
    """Whether this caller may act on the platform's behalf.

    Wrapped because ``require_platform_schema_authority`` signals by raising, and three
    mutation routes need the answer as a boolean to hand to the origin fence. Catching broadly
    is deliberate: any failure to establish authority means the caller does not have it, and a
    fence that lets an unexpected exception through would fail OPEN.
    """
    try:
        require_platform_schema_authority(context)
    except Exception:
        return False
    return True


def _load_profile(tenant_id: str, profile_id: str, *, consistent: bool = False) -> SchemaProfile:
    profile = _repository.get_profile(tenant_id, profile_id, consistent=consistent)
    if profile is None:
        raise SchemaNotFoundError(f"No profile {profile_id!r} in this tenant.")
    return profile


def _load_profile_for_mutation(context: Any, profile_id: str) -> SchemaProfile:
    """Load a profile a caller is about to CHANGE, refusing a tenant edit of a system one.

    Separate from :func:`_load_profile` rather than folded into it, because reading a system
    profile is exactly what every tenant is supposed to do — the shared catalog is nine system
    profiles — and a fence on the read path would hide the catalog instead of protecting it.

    Needed at all because making the catalog readable made it writable: before the repository
    merged ``TENANT#SYSTEM`` into every tenant's view, this load returned ``None`` for a system
    id and every mutation route answered ``404``, so they were fenced by accident. See
    :func:`domain.origin_fence.assert_tenant_may_mutate`.

    Read strongly consistent, profile row first and mounts after it (see
    ``RecordRepository.get_profile``), because the write that follows is conditioned on the
    revision read here and the conflict validation runs against the mounts read here.
    """
    profile = _load_profile(context.tenant_id, profile_id, consistent=True)
    assert_tenant_may_mutate(
        profile,
        record_kind="profile",
        record_id=profile_id,
        has_platform_authority=_has_platform_authority(context),
    )
    return profile


def _write_tenant(record: object, caller_tenant_id: str) -> str:
    """The partition an edit of ``record`` must land in.

    A platform admin editing the seeded catalog writes to the SYSTEM partition, not to its own
    tenant. Writing to its own creates a shadow that only that tenant sees — and because
    ``get_profile`` reads mounts from the partition the profile row came from, that shadow comes
    back with NO mounts, silently reducing a nine-mount profile to one that composes to nothing.
    See :func:`domain.origin_fence.owning_tenant_for`.
    """
    return owning_tenant_for(
        record, caller_tenant_id=caller_tenant_id, system_tenant_id=SYSTEM_TENANT_ID
    )


def _profile_etag(profile: SchemaProfile, mounts: list[Mount]) -> str:
    """The ETag a profile or mount edit must match.

    Computed over the profile's ``revision`` **and** its mounts, not over the revision alone.
    The revision is monotonic and bumped on every edit, so it would be sufficient *if* every
    write went through this service — but hashing the mounts too means a client holding a
    stale mount list is told so even if the revision happened to match, and it costs nothing.
    """
    return compute_etag(
        {"revision": profile.revision, "mounts": [_serialize_mount(m) for m in mounts]}
    )


def _bump(profile: SchemaProfile) -> SchemaProfile:
    """Advance the profile's revision.

    Called on **every** mutation of the profile or any of its mounts. This is not
    bookkeeping: ``revision`` is part of the compilation cache key, and the key it
    replaced could not see a mount edit at all — so without the bump a correct edit passes
    every check and still compiles to the pre-edit artifact.
    """
    return profile.model_copy(update={"revision": profile.revision + 1, "updated_at": utc_iso()})


def _assert_set_is_coherent(tenant_id: str, profile: SchemaProfile, mounts: list[Mount]) -> None:
    """Re-validate the WHOLE profile after a mount change.

    Two layers, and this is the second: ``validate_mount_authoring`` checks one mount against
    the block it targets, and this checks the *set* for the conflict taxonomy — two blocks at
    one path, one block at two majors, an empty constraint meet, one block twice on one
    asset, two profiles from one exclusive axis.

    A mount can be individually valid and still make the set incoherent, so validating only
    the addition would accept every such pair one at a time. The table is composed through
    ``effective_mount_table`` rather than built here, because the meet semantics (idempotent,
    commutative, associative) are what make "the set" a well-defined thing at all.
    """
    candidate = profile.model_copy(update={"mounts": mounts})
    validate_profile_set(
        [candidate],
        effective_mount_table([candidate]),
        blocks=_blocks_for(tenant_id, mounts),
        axes=_axes_for(tenant_id, [candidate]),
    )


def _selector(profile: SchemaProfile) -> ProfileSelector:
    return ProfileSelector(
        profile_id=profile.profile_id,
        axis_id=profile.axis_id or "",
        axis_value=profile.axis_value or "",
    )


def _co_occurring_profiles(
    tenant_id: str, profile: SchemaProfile
) -> tuple[list[SchemaProfile], tuple[frozenset[str], ...]]:
    """Every other visible profile, and the pairs of them that can share an instance.

    Read in full (``list_profiles`` pages to the end and refuses past its cap with
    ``SCHEMA-066``), because a collision in an unread profile is the one this check
    exists to find.
    """
    others = [p for p in _repository.list_profiles(tenant_id) if p.profile_id != profile.profile_id]
    exclusive = frozenset(a.axis_id for a in _repository.list_axes(tenant_id) if a.exclusive)
    sets = assignable_sets(
        _selector(profile), [_selector(p) for p in others], exclusive_axis_ids=exclusive
    )
    return others, sets


def _assert_no_co_occurrence_conflict(
    tenant_id: str, profile: SchemaProfile, mounts: list[Mount]
) -> None:
    """Refuse an edit whose path mounts collide with a co-occurring profile (``SCHEMA-051``).

    ``validate_profile_set`` checks the profile on its own. This checks it against every
    profile it can meet on an instance: each one may be valid alone while the two together
    put two blocks at one path. Slot mounts are skipped for the same reason
    class 4 skips them — their absolute path is derived per parent mount.
    """
    path_mounts = [m for m in mounts if m.kind is MountKind.PATH]
    if not path_mounts:
        return
    others, sets = _co_occurring_profiles(tenant_id, profile)
    mounts_by_profile = {
        other.profile_id: [
            (m.path, m.block_id, m.major) for m in other.mounts if m.kind is MountKind.PATH
        ]
        for other in others
    }
    assert_edit_accepted(
        check_profile_edit(
            ProposedMount(
                profile_id=profile.profile_id,
                path=mount.path,
                block_id=mount.block_id,
                pinned_major=mount.major,
            ),
            mounts_by_profile=mounts_by_profile,
            assigned_sets=sets,
        )
        for mount in path_mounts
    )


def _path_removal_plan(tenant_id: str, profile: SchemaProfile, removed: Mount) -> PathRemovalPlan:
    """Which of the removed mount's paths leave the index.

    Planned against the profiles that can still share an instance with this one, so a path a
    co-occurring profile also mounts is retained rather than withdrawn from under it. A slot
    mount has no authored path and contributes none.
    """
    paths = [removed.path] if removed.kind is MountKind.PATH else []
    others, sets = _co_occurring_profiles(tenant_id, profile)
    co_occurring = {member for pair in sets for member in pair} - {profile.profile_id}
    return plan_path_removal(
        profile.profile_id,
        paths_of_profile=paths,
        paths_of_remaining_profiles={
            other.profile_id: [m.path for m in other.mounts if m.kind is MountKind.PATH]
            for other in others
            if other.profile_id in co_occurring
        },
    )


def _serialize_plan(plan: PathRemovalPlan) -> dict[str, Any]:
    return {
        "profileId": plan.profile_id,
        "paths": [
            {
                "path": p.path,
                "disposition": str(p.disposition),
                "retainedBy": list(p.retained_by),
            }
            for p in plan.paths
        ],
        "storedValuesRetained": plan.stored_values_retained,
        "mappingReclaimed": plan.mapping_reclaimed,
        "reindexRequired": reindex_required(plan),
    }


def _axes_for(tenant_id: str, profiles: list[SchemaProfile]) -> dict[str, Axis]:
    """The axes the profiles bind to, for the class-6 exclusivity check.

    Resolved rather than passed empty: an empty axis map makes the two-profiles-from-one-
    exclusive-axis check unable to fire, so it would pass for the exact reason it exists.
    """
    axes: dict[str, Axis] = {}
    for profile in profiles:
        if not profile.axis_id or profile.axis_id in axes:
            continue
        axis = _repository.get_axis(tenant_id, profile.axis_id)
        if axis is not None:
            axes[profile.axis_id] = axis
    return axes


def _blocks_for(tenant_id: str, mounts: list[Mount]) -> dict[str, Block]:
    blocks: dict[str, Block] = {}
    for mount in mounts:
        if mount.block_id in blocks:
            continue
        block = _repository.get_block(tenant_id, mount.block_id)
        if block is None:
            raise SchemaValidationError(
                f"Mount {mount.mount_id!r} targets block {mount.block_id!r}, which does not "
                "exist in this tenant. A mount pointing at nothing compiles to nothing and "
                "is indistinguishable from a mount nobody added.",
                field="blockId",
            )
        blocks[mount.block_id] = block
    return blocks


def _declared_field_names(tenant_id: str, block_id: str, major: int) -> frozenset[str]:
    version = _repository.get_block_version(tenant_id, block_id, major)
    if version is None:
        raise SchemaValidationError(
            f"Block {block_id!r} has no major {major}. A mount pins a major, so pinning one "
            "that does not exist would resolve to nothing at compile time.",
            field="major",
        )
    return frozenset(reference.name for reference in version.fields)


# ---------------------------------------------------------------------------
# Axes
# ---------------------------------------------------------------------------


@app.get("/schemas/axes")
def list_axes():
    """List axes. ``200``. Auth: ``schemas:read``."""
    context = get_current_context()
    page_size = _page_size()
    axes = _repository.list_axes(context.tenant_id)
    page, next_cursor, has_more = offset_page(
        axes,
        offset=decode_offset(app.current_event.get_query_string_value("cursor")),
        page_size=page_size,
    )
    return paginated_response(
        [_serialize_axis(a) for a in page],
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        app=app,
        convert_case=False,
    )


@app.post("/schemas/axes")
def create_axis():
    """Create an axis. ``201``. Auth: ``schemas:create``.

    ``exclusive`` is a property **of the axis**, which is what lets a tenant define one
    without the platform inventing a resolution rule per axis.
    """
    context = get_current_context()
    body = parse_request_body(app, CreateAxisRequest)

    origin, owner_tenant_id = _origin_for_supplied_id(context, body.axis_id)
    axis_id = resolve_supplied_id(
        body.axis_id,
        expected_prefix=AXIS_PREFIX,
        origin=origin,
        has_platform_authority=origin is Origin.SYSTEM,
    )

    axis = Axis(
        axis_id=axis_id,
        display_name=body.display_name,
        exclusive=body.exclusive,
        origin=origin,
        owner_tenant_id=owner_tenant_id,
        assignment=Assignment(body.assignment),
    )
    stored = _repository.put_axis(context.tenant_id, axis)
    return json_response(_serialize_axis(stored), status_code=201, convert_case=False, app=app)


@app.get("/schemas/axes/<axis_id>")
def get_axis(axis_id: str):
    """Get one axis. ``200`` / ``404``. Auth: ``schemas:read``."""
    context = get_current_context()
    axis = _repository.get_axis(context.tenant_id, axis_id)
    if axis is None:
        raise SchemaNotFoundError(f"No axis {axis_id!r} in this tenant.")
    return json_response(_serialize_axis(axis), convert_case=False, app=app)


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


@app.get("/schemas/profiles")
def list_schema_profiles():
    """List profiles. ``200``. Auth: ``schemas:read``.

    Mounts are included per profile, because a profile without its mounts is not a useful
    answer — every caller listing profiles is deciding which to compile, and that decision is
    made from the mounts.
    """
    context = get_current_context()
    page_size = _page_size()
    # Validated before the read, so a bad parameter costs no DynamoDB call.
    sort = sort_param(app.current_event.get_query_string_value("sort"), _PROFILE_SORT_KEYS)
    profiles = _repository.list_profiles(context.tenant_id)

    axis_id = (app.current_event.get_query_string_value("axisId") or "").strip()
    if axis_id:
        profiles = [p for p in profiles if p.axis_id == axis_id]

    search = (app.current_event.get_query_string_value("search") or "").strip().casefold()
    if search:
        # The three things a profile is recognised by; case-insensitive substring.
        profiles = [
            p
            for p in profiles
            if search in (p.display_name or "").casefold()
            or search in p.profile_id.casefold()
            or search in (p.axis_value or "").casefold()
        ]

    # Absent `sort` keeps the repository order (tenant profiles, then unshadowed system ones).
    profiles = sort_items(profiles, sort, _PROFILE_SORT_KEYS, tiebreak=lambda p: p.profile_id)

    page, next_cursor, has_more = offset_page(
        profiles,
        offset=decode_offset(app.current_event.get_query_string_value("cursor")),
        page_size=page_size,
    )
    return paginated_response(
        # `p.mounts`, never a fresh `list_mounts(context.tenant_id, …)`. A system profile's
        # mounts live in the SYSTEM partition, so re-querying under the request tenant returns
        # none — and this route shipped exactly that, reporting `"mounts": []` for every seeded
        # system profile while the rows sat correctly in SYSTEM. The repository attaches mounts
        # from each profile's own partition; the only correct thing to do here is use them.
        [_serialize_profile(p, list(p.mounts)) for p in page],
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        app=app,
        convert_case=False,
    )


@app.post("/schemas/profiles")
def create_schema_profile():
    """Create a profile. ``201``. Auth: ``schemas:create``.

    A new profile starts at ``revision`` 1 with **no mounts**, and that is a legitimate state
    rather than an incomplete one: mounts are added individually so each addition can be
    validated against the set it joins.

    No ``If-Match`` here — there is nothing to have changed underneath the caller. Requiring
    one on a create would make the precondition a ritual rather than a guard, which is how
    callers learn to send `*`.
    """
    context = get_current_context()
    body = parse_request_body(app, CreateSchemaProfileRequest)

    origin, owner_tenant_id = _origin_for_supplied_id(context, body.profile_id)
    profile_id = resolve_supplied_id(
        body.profile_id,
        expected_prefix=PROFILE_PREFIX,
        origin=origin,
        has_platform_authority=origin is Origin.SYSTEM,
    )

    now = utc_iso()
    profile = SchemaProfile(
        profile_id=profile_id,
        display_name=body.display_name,
        axis_id=body.axis_id,
        axis_value=body.axis_value,
        assignment=Assignment(body.assignment),
        origin=origin,
        owner_tenant_id=owner_tenant_id,
        revision=1,
        created_at=now,
        created_by=context.user_id or "",
        updated_at=now,
    )
    stored = _repository.put_profile(_write_tenant(profile, context.tenant_id), profile)
    return json_response(
        _serialize_profile(stored, []), status_code=201, convert_case=False, app=app
    )


@app.get("/schemas/profiles/<profile_id>")
def get_schema_profile(profile_id: str):
    """Get one profile with its mounts. ``200`` / ``404``. Auth: ``schemas:read``.

    Carries the ``ETag`` a subsequent edit must present, so the read-then-write cycle the
    ``If-Match`` guard depends on is possible without a second call.
    """
    context = get_current_context()
    profile = _load_profile(context.tenant_id, profile_id)
    # `profile.mounts` — attached by the repository from the profile's OWN partition. See
    # `list_schema_profiles` for why re-querying under the request tenant is wrong.
    mounts = list(profile.mounts)
    response = json_response(_serialize_profile(profile, mounts), convert_case=False, app=app)
    response.headers["ETag"] = _profile_etag(profile, mounts)
    return response


@app.patch("/schemas/profiles/<profile_id>")
def update_schema_profile(profile_id: str):
    """Update a profile. ``200`` / ``404`` / ``412`` / ``428``.

    Auth: ``schemas:update``. Requires ``If-Match``.

    ``axisId`` and ``axisValue`` are not editable: the axis binding is what *selects* the
    profile, so changing it re-points every instance that resolved through it. A different
    binding is a different profile, and expressing it as an edit would silently reclassify
    stored data.
    """
    context = get_current_context()
    profile = _load_profile_for_mutation(context, profile_id)
    # From the LOADED profile, so the set is the one in the record's own partition. A fresh
    # `list_mounts(context.tenant_id, …)` returns nothing for a system profile, which both
    # reported empty mounts AND computed the ETag over an empty set — so a client that read
    # the profile (ETag over its real mounts) could never satisfy If-Match on a write.
    mounts = list(profile.mounts)
    assert_if_match(app.current_event.headers, _profile_etag(profile, mounts))

    body = parse_request_body(app, UpdateSchemaProfileRequest)
    updates: dict[str, Any] = {}
    if body.display_name is not None:
        updates["display_name"] = body.display_name
    if body.assignment is not None:
        updates["assignment"] = Assignment(body.assignment)

    _assert_no_co_occurrence_conflict(context.tenant_id, profile, mounts)

    updated = _bump(profile.model_copy(update=updates))
    # Conditioned on the revision If-Match was checked against: the compare above alone is
    # check-then-write, and two writers holding one ETag would both pass it.
    stored = _repository.commit_profile_change(
        _write_tenant(updated, context.tenant_id), updated, expected_revision=profile.revision
    )
    response = json_response(_serialize_profile(stored, mounts), convert_case=False, app=app)
    response.headers["ETag"] = _profile_etag(stored, mounts)
    return response


# ---------------------------------------------------------------------------
# Mounts
# ---------------------------------------------------------------------------


@app.get("/schemas/profiles/<profile_id>/mounts")
def list_mounts(profile_id: str):
    """List a profile's mounts. ``200``. Auth: ``schemas:read``."""
    context = get_current_context()
    # Mounts off the LOADED profile, which carries them from its own partition. Querying under
    # the request tenant returns nothing for a system profile — see `list_schema_profiles`.
    mounts = list(_load_profile(context.tenant_id, profile_id).mounts)
    return paginated_response(
        [_serialize_mount(m) for m in mounts],
        has_more=False,
        page_size=len(mounts) or 1,
        app=app,
        convert_case=False,
    )


@app.post("/schemas/profiles/<profile_id>/mounts")
def create_mount(profile_id: str):
    """Add a mount. ``201`` / ``409`` / ``412`` / ``422`` / ``428``.

    Auth: ``schemas:update``. Requires ``If-Match``.

    **Both validation layers run, and the second is why the first is not enough.**
    ``validate_mount_authoring`` checks this mount against the block it targets;
    ``validate_profile_set`` then re-checks the whole profile, because a mount can be
    individually valid and still make the set incoherent — two blocks at one path, one block
    at two majors, an empty constraint meet. Validating only the addition would accept every
    such pair one at a time.

    The profile's ``revision`` is bumped even though the mount is a separate record: the
    revision is what the compilation cache key reads, and a new mount that left it unchanged
    would compile to the pre-edit artifact.
    """
    context = get_current_context()
    profile = _load_profile_for_mutation(context, profile_id)
    existing = list(profile.mounts)
    assert_if_match(app.current_event.headers, _profile_etag(profile, existing))

    body = parse_request_body(app, CreateMountRequest)

    if body.cardinality is None and body.required is None:
        raise SchemaValidationError(
            "A mount must declare `cardinality` or `required`. A block cannot declare its "
            "own cardinality because the wrapper differs per mount, so a mount declaring "
            "neither has not made the shape decision — and defaulting it would pick one "
            "silently (SCHEMA-057).",
            error_code="SCHEMA-057",
            field="cardinality",
        )

    mount_id = resolve_supplied_id(
        body.mount_id,
        expected_prefix=MOUNT_PREFIX,
        origin=Origin.TENANT,
        has_platform_authority=False,
    )
    mount = Mount(
        mount_id=mount_id,
        block_id=body.block_id,
        major=body.major,
        kind=MountKind(body.kind),
        path=body.path,
        parent_block_id=body.parent_block_id,
        slot_name=body.slot_name,
        cardinality=Cardinality(body.cardinality) if body.cardinality else Cardinality.ONE,
        purposes=list(body.purposes or []),
        required=bool(body.required),
        tightenings=dict(body.tightenings or {}),
        revision=1,
    )

    block = _repository.get_block(context.tenant_id, mount.block_id)
    if block is None:
        raise SchemaValidationError(
            f"Block {mount.block_id!r} does not exist in this tenant.", field="blockId"
        )

    assert_scope_compatible(profile, block)
    validate_mount_authoring(
        MountAuthoringContext(
            mount=mount,
            block=block,
            declared_field_names=_declared_field_names(
                context.tenant_id, mount.block_id, mount.major
            ),
            # For a path mount the target plane is the block's own; a slot mount attaches to
            # its parent, and the class-7 check is exactly the case where the two differ.
            target_plane=Plane.ASSET if mount.kind is MountKind.PATH else block.plane,
        )
    )

    _assert_set_is_coherent(context.tenant_id, profile, [*existing, mount])
    _assert_no_co_occurrence_conflict(context.tenant_id, profile, [mount])

    # One transaction: the mount row and the bumped profile row, conditioned on the revision
    # the set above was validated at. Two writers holding one ETag used to both pass the
    # compare and both write, persisting two mounts of one block at one position.
    bumped = _bump(profile)
    _repository.commit_profile_change(
        _write_tenant(profile, context.tenant_id),
        bumped,
        expected_revision=profile.revision,
        create_mounts=[mount],
    )
    response = json_response(_serialize_mount(mount), status_code=201, convert_case=False, app=app)
    # The PROFILE's new ETag, so the caller's next mount edit needs no re-read.
    response.headers["ETag"] = _profile_etag(bumped, [*existing, mount])
    return response


@app.get("/schemas/profiles/<profile_id>/mounts/<mount_id>")
def get_mount(profile_id: str, mount_id: str):
    """Get one mount. ``200`` / ``404``. Auth: ``schemas:read``."""
    context = get_current_context()
    for mount in _load_profile(context.tenant_id, profile_id).mounts:
        if mount.mount_id == mount_id:
            return json_response(_serialize_mount(mount), convert_case=False, app=app)
    raise SchemaNotFoundError(f"No mount {mount_id!r} on profile {profile_id!r}.")


@app.patch("/schemas/profiles/<profile_id>/mounts/<mount_id>")
def update_mount(profile_id: str, mount_id: str):
    """Update a mount. ``200`` / ``404`` / ``412`` / ``422`` / ``428``.

    Auth: ``schemas:update``. Requires ``If-Match``.

    ``path`` is not editable. Moving a block to a different path is a new mount plus a
    removal, not an edit: an in-place move would leave every instance's stored data at the old
    path with nothing recording that it moved, and the data would simply stop resolving.
    """
    context = get_current_context()
    profile = _load_profile_for_mutation(context, profile_id)
    mounts = list(profile.mounts)
    assert_if_match(app.current_event.headers, _profile_etag(profile, mounts))

    current = next((m for m in mounts if m.mount_id == mount_id), None)
    if current is None:
        raise SchemaNotFoundError(f"No mount {mount_id!r} on profile {profile_id!r}.")

    body = parse_request_body(app, UpdateMountRequest)
    updates: dict[str, Any] = {"revision": current.revision + 1}
    if body.major is not None:
        updates["major"] = body.major
    if body.cardinality is not None:
        updates["cardinality"] = Cardinality(body.cardinality)
    if body.purposes is not None:
        updates["purposes"] = list(body.purposes)
    if body.required is not None:
        updates["required"] = body.required
    if body.tightenings is not None:
        updates["tightenings"] = dict(body.tightenings)

    updated = current.model_copy(update=updates)

    block = _repository.get_block(context.tenant_id, updated.block_id)
    if block is None:
        raise SchemaValidationError(
            f"Block {updated.block_id!r} does not exist in this tenant.", field="blockId"
        )
    validate_mount_authoring(
        MountAuthoringContext(
            mount=updated,
            block=block,
            declared_field_names=_declared_field_names(
                context.tenant_id, updated.block_id, updated.major
            ),
            target_plane=Plane.ASSET if updated.kind is MountKind.PATH else block.plane,
        )
    )

    siblings = [m for m in mounts if m.mount_id != mount_id]
    _assert_set_is_coherent(context.tenant_id, profile, [*siblings, updated])
    _assert_no_co_occurrence_conflict(context.tenant_id, profile, [updated])

    bumped = _bump(profile)
    _repository.commit_profile_change(
        _write_tenant(profile, context.tenant_id),
        bumped,
        expected_revision=profile.revision,
        update_mounts=[updated],
    )
    response = json_response(_serialize_mount(updated), convert_case=False, app=app)
    response.headers["ETag"] = _profile_etag(
        bumped, [updated if m.mount_id == mount_id else m for m in mounts]
    )
    return response


@app.delete("/schemas/profiles/<profile_id>/mounts/<mount_id>")
def delete_mount(profile_id: str, mount_id: str):
    """Remove a mount. ``202`` / ``404`` / ``412`` / ``428``.

    Auth: ``schemas:update``. Requires ``If-Match``.

    ``202`` because the search-plane half is asynchronous: the mount is gone from the profile
    when this returns, and the paths it alone held leave the index later. The body is the
    profile (its **new revision** is what the caller's next edit needs, and a re-read would
    leave a window for someone else's edit) plus ``pathRemoval``, the plan from
    :func:`domain.path_removal.plan_path_removal`. Stored values are retained either way.

    The plan is announced as ``PathRemovalRequested`` and recorded by the
    ``schema/workers/path_removal`` worker. This route deliberately does not edit an index
    inline — a synchronous index edit inside a mount delete would make the delete fail when
    the index is unavailable.
    """
    context = get_current_context()
    profile = _load_profile_for_mutation(context, profile_id)
    mounts = list(profile.mounts)
    assert_if_match(app.current_event.headers, _profile_etag(profile, mounts))

    target = next((m for m in mounts if m.mount_id == mount_id), None)
    if target is None:
        raise SchemaNotFoundError(f"No mount {mount_id!r} on profile {profile_id!r}.")

    # Planned before the write so a read failure refuses the delete instead of removing the
    # mount and announcing nothing.
    plan = _path_removal_plan(context.tenant_id, profile, target)
    write_tenant = _write_tenant(profile, context.tenant_id)
    bumped = _bump(profile)
    # Recorded in the outbox in the SAME transaction as the mount delete: the
    # removal is announced exactly when it commits, and a refused PutEvents leaves the
    # intent for the schema outbox relay instead of losing it.
    announcement = record_event(
        PathRemovalRequested(
            tenant_id=write_tenant,
            profile_id=profile_id,
            mount_id=mount_id,
            block_id=target.block_id,
            major=target.major,
            profile_revision=bumped.revision,
            removed_paths=[{"path": p.path, "disposition": str(p.disposition)} for p in plan.paths],
            reindex_required=reindex_required(plan),
            performed_by=context.user_id or "",
        )
    )
    updated = _repository.commit_profile_change(
        write_tenant,
        bumped,
        expected_revision=profile.revision,
        delete_mounts=[target],
        outbox=[announcement],
    )
    publish_recorded([announcement])
    remaining = [m for m in mounts if m.mount_id != mount_id]
    body = {**_serialize_profile(updated, remaining), "pathRemoval": _serialize_plan(plan)}
    response = json_response(body, status_code=202, convert_case=False, app=app)
    response.headers["ETag"] = _profile_etag(updated, remaining)
    return response


__all__ = [
    "CreateAxisRequest",
    "CreateMountRequest",
    "CreateSchemaProfileRequest",
    "UpdateMountRequest",
    "UpdateSchemaProfileRequest",
    "create_axis",
    "create_mount",
    "create_schema_profile",
    "delete_mount",
    "get_axis",
    "get_mount",
    "get_schema_profile",
    "list_axes",
    "list_mounts",
    "list_schema_profiles",
    "update_mount",
    "update_schema_profile",
]

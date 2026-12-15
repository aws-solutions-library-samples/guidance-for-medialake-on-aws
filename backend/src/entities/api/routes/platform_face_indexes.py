"""Platform management of a TARGET tenant's face indexes.

``GET    /entities/platform/tenants/{tenantId}/face-indexes``
``POST   /entities/platform/tenants/{tenantId}/face-indexes``
``PATCH  /entities/platform/tenants/{tenantId}/face-indexes/{slug}``
``POST   /entities/platform/tenants/{tenantId}/face-indexes/{slug}/erasure``
``GET    /entities/platform/tenants/{tenantId}/face-indexes/{slug}/erasure``

**The tenant comes from the path, not the caller.** These are the only routes in the
Entity Service that operate on a tenant other than ``ctx.tenant_id``, and that is the
whole reason they exist: a platform administrator manages every tenant's biometric
partitioning without joining each tenant. Two things make that safe rather than a
cross-tenant hole:

* the edge maps every route here to a ``platform.faces:*`` capability, which a tenant
  ``*:*`` never satisfies (the platform carve-out), and
* every handler **re-asserts** that capability before touching the path tenant — the
  edge is fail-closed, but a mis-mapped route row must never be the only guard on a
  cross-tenant write.

**Why under ``/entities/`` and not ``/platform/``.** API Gateway mounts each service at
``/{root}/{proxy+}``; ``/platform/*`` is the platform console service's root and a
second integration cannot be attached beneath it. The carve-out keys on the capability
string, so the path prefix carries no authorization meaning.

**Enrollment off** gates CREATE only. Listing and erasure work regardless: turning
storage off must not prevent removing what was stored.

**Erasure is a request, not an action.** The API marks the row ``erasing``, removes
its type routes so nothing new enrolls into it, and publishes
``FaceIndexErasureRequested``; the erasure worker — the only principal with
``DeleteCollection`` — does the destructive part. The job id is the collection id.

Registered before ``get_entity`` in ``handler.py``: the literal ``platform`` segment
must beat the ``<entity_id>`` wildcard, and Powertools matches first-registered.

"""

from __future__ import annotations

from typing import Any

from domain.events import FaceIndexErasureRequested
from domain.face_collection import (
    DEFAULT_INDEX_SLUG,
    MAX_CUSTOM_FACE_INDEXES,
    CollectionIdError,
    sanitize_index_slug,
)
from domain.identity import NARRATIVE_ENTITY_TYPES
from handler import app, logger, tracer
from infra import face_index_provisioner as provisioner
from infra.identity_repository import (
    FaceIndexCapError,
    FaceIndexConflictError,
    IdentityRepository,
)
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository

from models import (
    CreateFaceIndexRequest,
    FaceIndexErasureResponse,
    FaceIndexItem,
    FaceIndexListResponse,
    UpdateFaceIndexRequest,
)
from shared_utilities import (
    ENV_FACES_ENABLED,
    ENV_FACES_ENROLLMENT_ENABLED,
    feature_enabled,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableEntityError,
)

_identity = IdentityRepository()
_entities = EntityRepository()

READ_CAPABILITY = "platform.faces:read"
MANAGE_CAPABILITY = "platform.faces:manage"

#: Entity types that carry ``identityKind`` and therefore may not be routed to a
#: custom index. Kind is MUTABLE (an ``unknown_recurring_identity`` becomes a
#: ``human_person`` on review), and the home index is STICKY, so routing people by
#: type would put the same class of person in different indexes depending on when
#: they were first enrolled. People reach a custom index only through an explicit
#: ``face-resolve`` target.
KIND_BEARING_ENTITY_TYPES = frozenset({"person"})

#: ``identityCount`` is a filtered Query, not a counter; past this many profiles the
#: response says "more than" rather than paging the whole tenant on every list.
_IDENTITY_COUNT_CEILING = 1000
_IDENTITY_COUNT_PAGE = 200

_BASE = "/entities/platform/tenants/<tenant_id>/face-indexes"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get(_BASE)
@tracer.capture_method
def list_face_indexes(tenant_id: str):
    """Every index the tenant has, default first. Works with enrollment off."""
    _require(READ_CAPABILITY)
    _require_known_tenant(tenant_id)
    rows = sorted(
        _identity.list_collections(tenant_id),
        key=lambda r: (not r.get("is_default"), str(r.get("index_slug") or "")),
    )
    routes = _identity.list_type_routes(tenant_id)
    default_row = next((r for r in rows if r.get("is_default")), None)
    return json_response(
        FaceIndexListResponse(
            tenant_id=tenant_id,
            items=[_item(tenant_id, row, routes) for row in rows],
            enrollment_enabled=_enrollment_on(),
            max_custom_indexes=MAX_CUSTOM_FACE_INDEXES,
            custom_index_count=int((default_row or {}).get("custom_index_count") or 0),
        )
    )


@app.post(_BASE)
@tracer.capture_method
def create_face_index(tenant_id: str):
    """Provision a custom index synchronously. 404 when enrollment is off."""
    _require(MANAGE_CAPABILITY)
    _require_known_tenant(tenant_id)
    _require_enrollment_enabled()
    ctx = get_current_context()
    req = parse_request_body(app, CreateFaceIndexRequest)

    try:
        slug = sanitize_index_slug(req.index_slug)
    except CollectionIdError as exc:
        raise UnprocessableEntityError(str(exc)) from exc
    _validate_entity_types(tenant_id, req.associated_entity_types)

    try:
        row = provisioner.ensure_index(
            tenant_id,
            index_slug=slug,
            display_name=req.display_name,
            searchable=req.searchable,
            created_by={
                "principal": ctx.principal_id or ctx.user_id,
                "principal_type": ctx.principal_type,
            },
        )
    except FaceIndexConflictError as exc:
        existing = _identity.get_collection_by_slug(tenant_id, slug) or {}
        raise ConflictError(
            f"a face index with slug {slug!r} already exists "
            f"({existing.get('display_name') or slug}) [FACE_INDEX_SLUG_CONFLICT]"
        ) from exc
    except FaceIndexCapError as exc:
        raise UnprocessableEntityError(f"{exc} [FACE_INDEX_CAP_REACHED]") from exc
    except provisioner.ModelVersionMismatchError as exc:
        raise UnprocessableEntityError(f"{exc} [FACE_INDEX_MODEL_VERSION_MISMATCH]") from exc
    except CollectionIdError as exc:
        raise UnprocessableEntityError(str(exc)) from exc

    if req.associated_entity_types:
        _identity.set_type_routes(tenant_id, str(row["collection_id"]), req.associated_entity_types)

    logger.info(
        "Created a custom face index",
        extra={
            "tenant_id": tenant_id,
            "collection_id": row.get("collection_id"),
            "index_slug": slug,
        },
    )
    routes = _identity.list_type_routes(tenant_id)
    return json_response(_item(tenant_id, row, routes), status_code=201)


@app.patch(f"{_BASE}/<index_slug>")
@tracer.capture_method
def update_face_index(tenant_id: str, index_slug: str):
    """Metadata + routing. Refuses ``isDefault`` (not in the model) and un-searchable default."""
    _require(MANAGE_CAPABILITY)
    _require_known_tenant(tenant_id)
    req = parse_request_body(app, UpdateFaceIndexRequest)
    row = _load_index(tenant_id, index_slug)
    collection_id = str(row["collection_id"])

    if req.searchable is False and row.get("is_default"):
        raise UnprocessableEntityError(
            "the default face index cannot be made non-searchable; it is where every "
            "identity without a more specific home is enrolled and matched "
            "[FACE_INDEX_DEFAULT_IMMUTABLE]"
        )
    if req.associated_entity_types is not None:
        _validate_entity_types(tenant_id, req.associated_entity_types)

    if req.display_name is not None or req.searchable is not None:
        row = _identity.update_collection_metadata(
            tenant_id, collection_id, display_name=req.display_name, searchable=req.searchable
        )

    if req.searchable is False:
        # A non-searchable index accepts no NEW enrollment (Req 5.4): an identity
        # enrolled there could never be matched by a future run. Clearing the routes
        # in the same request is what makes that true rather than documented.
        cleared = _identity.clear_type_routes_for(tenant_id, collection_id)
        if cleared:
            logger.info(
                "Cleared type routes for an index made non-searchable",
                extra={"tenant_id": tenant_id, "collection_id": collection_id, "cleared": cleared},
            )
    elif req.associated_entity_types is not None:
        if req.associated_entity_types and not row.get("searchable", True):
            raise UnprocessableEntityError(
                "a non-searchable face index cannot be a routing destination; make it "
                "searchable first or route the types elsewhere"
            )
        _identity.set_type_routes(tenant_id, collection_id, req.associated_entity_types)

    routes = _identity.list_type_routes(tenant_id)
    return json_response(_item(tenant_id, row, routes))


@app.post(f"{_BASE}/<index_slug>/erasure")
@tracer.capture_method
def request_face_index_erasure(tenant_id: str, index_slug: str):
    """Start erasing a custom index. 202 with the job id. Works with enrollment off."""
    _require(MANAGE_CAPABILITY)
    _require_known_tenant(tenant_id)
    ctx = get_current_context()
    row = _load_index(tenant_id, index_slug)
    collection_id = str(row["collection_id"])

    if row.get("is_default") or index_slug == DEFAULT_INDEX_SLUG:
        raise UnprocessableEntityError(
            "the default face index cannot be erased through this route; erase the "
            "tenant, or erase individual identities [FACE_INDEX_DEFAULT_IMMUTABLE]"
        )

    existing = _identity.get_face_index_erasure_record(tenant_id, collection_id)
    if existing is None:
        _identity.mark_collection_erasing(tenant_id, collection_id)
        _identity.clear_type_routes_for(tenant_id, collection_id)
        requested_by = {
            "principal": ctx.principal_id or ctx.user_id,
            "principal_type": ctx.principal_type,
        }
        publish_event(
            FaceIndexErasureRequested(
                tenant_id=tenant_id, collection_id=collection_id, requested_by=requested_by
            )
        )
        logger.info(
            "Requested face-index erasure",
            extra={"tenant_id": tenant_id, "collection_id": collection_id},
        )
        return json_response(
            FaceIndexErasureResponse(
                erasure_job_id=collection_id, collection_id=collection_id, status="requested"
            ),
            status_code=202,
        )
    # Idempotent: a repeat returns the job as it stands.
    return json_response(_erasure_response(existing, collection_id), status_code=202)


@app.get(f"{_BASE}/<index_slug>/erasure")
@tracer.capture_method
def get_face_index_erasure(tenant_id: str, index_slug: str):
    """The erasure job's checkpoint. 404 until one has been requested."""
    _require(READ_CAPABILITY)
    _require_known_tenant(tenant_id)
    # The index row may already be gone (the job deletes it last), so resolve the
    # slug through the erasure records rather than the registry.
    collection_id = _collection_id_for_slug_or_record(tenant_id, index_slug)
    record = _identity.get_face_index_erasure_record(tenant_id, collection_id)
    if record is None:
        row = _identity.get_collection(tenant_id, collection_id)
        if row is not None and row.get("status") == "erasing":
            return json_response(
                FaceIndexErasureResponse(
                    erasure_job_id=collection_id, collection_id=collection_id, status="requested"
                )
            )
        raise NotFoundError(f"no erasure has been requested for face index '{index_slug}'")
    return json_response(_erasure_response(record, collection_id))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require(capability: str) -> None:
    """Defense in depth behind the edge mapping — see the module docstring."""
    ctx = get_current_context()
    if not ctx.has_permission(capability):
        raise ForbiddenError(f"{capability} is required to manage a tenant's face indexes")


def _require_known_tenant(tenant_id: str) -> None:
    """The path tenant must be one this service has heard of.

    The lifecycle projection is what we have without reading the tenants table. A
    tenant absent from it is either not yet projected (the seed has not run) or does
    not exist; both are a 404 here, and the seed/sweep is how the first case resolves.
    """
    if not tenant_id or "#" in tenant_id:
        raise NotFoundError("tenant not found")
    lifecycle = _identity.get_tenant_lifecycle(tenant_id)
    if lifecycle is None:
        raise NotFoundError(
            f"tenant '{tenant_id}' is not known to the entity service (not in the "
            "lifecycle projection); if it was just created, wait for the provisioning "
            "sweep or re-run the deploy seed"
        )
    if str(lifecycle.get("status") or "") == "deleted":
        raise NotFoundError(f"tenant '{tenant_id}' has been deleted")


def _require_enrollment_enabled() -> None:
    """404 for CREATE when the deployment stores no vectors — same shape as attach."""
    if not (feature_enabled(ENV_FACES_ENABLED) and feature_enabled(ENV_FACES_ENROLLMENT_ENABLED)):
        raise NotFoundError(
            "face index creation is not available in this deployment: "
            "faces.enrollment_enabled is off, so no face vectors are stored and no "
            "index is provisioned. Listing and erasure remain available."
        )


def _enrollment_on() -> bool:
    return feature_enabled(ENV_FACES_ENABLED) and feature_enabled(ENV_FACES_ENROLLMENT_ENABLED)


def _load_index(tenant_id: str, index_slug: str) -> dict[str, Any]:
    row = _identity.get_collection_by_slug(tenant_id, index_slug)
    if row is None:
        raise NotFoundError(f"face index '{index_slug}' not found for tenant '{tenant_id}'")
    return row


def _collection_id_for_slug_or_record(tenant_id: str, index_slug: str) -> str:
    row = _identity.get_collection_by_slug(tenant_id, index_slug)
    if row is not None:
        return str(row["collection_id"])
    try:
        return provisioner.custom_collection_id(tenant_id, index_slug)
    except CollectionIdError as exc:
        raise NotFoundError(f"face index '{index_slug}' not found") from exc


def _validate_entity_types(tenant_id: str, type_ids: list[str]) -> None:
    if not type_ids:
        return
    kind_bearing = sorted(t for t in type_ids if t in KIND_BEARING_ENTITY_TYPES)
    if kind_bearing:
        raise UnprocessableEntityError(
            f"entity type(s) {kind_bearing} carry identityKind and cannot be routed to a "
            "custom face index: kind is mutable and the home index is sticky. People "
            "reach a custom index through an explicit face-resolve target. "
            "[FACE_INDEX_TYPE_NOT_ROUTABLE]"
        )
    # A narrative type carries no faces at all — every face route refuses it — so a
    # route for one is configuration nothing can use, and an admin would read it as a
    # promise that enrolment works.
    narrative = sorted(t for t in type_ids if t in NARRATIVE_ENTITY_TYPES)
    if narrative:
        raise UnprocessableEntityError(
            f"entity type(s) {narrative} are narrative types (a role or a place in a "
            "story) and carry no faces, so there is nothing to route. Faces belong to the "
            "person who plays the role. [FACE_INDEX_TYPE_NOT_ROUTABLE]"
        )
    known = {
        str(item.get("entity_type_id") or "")
        for partition in (SYSTEM_TENANT_ID, tenant_id)
        for item in _entities.list_entity_types(partition)
    }
    unknown = sorted(t for t in type_ids if t not in known)
    if unknown:
        raise UnprocessableEntityError(
            f"unknown entity type(s) for tenant '{tenant_id}': {unknown}"
        )


def _item(tenant_id: str, row: dict[str, Any], routes: dict[str, str]) -> FaceIndexItem:
    collection_id = str(row.get("collection_id") or "")
    count, capped = _identity_count(tenant_id, collection_id)
    return FaceIndexItem(
        collection_id=collection_id,
        index_slug=str(row.get("index_slug") or DEFAULT_INDEX_SLUG),
        display_name=str(row.get("display_name") or row.get("index_slug") or ""),
        is_default=bool(row.get("is_default")),
        searchable=bool(row.get("searchable", True)),
        associated_entity_types=sorted(t for t, cid in routes.items() if cid == collection_id),
        status=str(row.get("status") or ""),
        face_model_version=str(row.get("face_model_version") or ""),
        face_count=int(row.get("face_count") or 0),
        identity_count=count,
        identity_count_capped=capped,
        created_at=str(row.get("created_at") or ""),
        created_by={k: str(v) for k, v in (row.get("created_by") or {}).items()},
    )


def _identity_count(tenant_id: str, collection_id: str) -> tuple[int, bool]:
    count = 0
    start_key: dict[str, Any] | None = None
    while True:
        items, start_key = _identity.page_profiles_by_collection(
            tenant_id, collection_id, start_key=start_key, limit=_IDENTITY_COUNT_PAGE
        )
        count += len(items)
        if count >= _IDENTITY_COUNT_CEILING:
            return _IDENTITY_COUNT_CEILING, True
        if not start_key:
            return count, False


def _erasure_response(record: dict[str, Any], collection_id: str) -> FaceIndexErasureResponse:
    return FaceIndexErasureResponse(
        erasure_job_id=collection_id,
        collection_id=collection_id,
        status=str(record.get("status") or ""),
        step_counts={k: int(v) for k, v in (record.get("step_counts") or {}).items()},
        started_at=str(record.get("started_at") or ""),
        updated_at=str(record.get("updated_at") or ""),
        completed_at=str(record.get("completed_at") or ""),
    )

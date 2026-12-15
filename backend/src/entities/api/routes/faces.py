"""Face attachment — the only ``IndexFaces`` call site in the deployment.

``POST /entities/{id}/faces``   store one face vector against an identity
``GET  /entities/{id}/faces``   list the identity's stored vectors

**Why the route indexes rather than the caller.** No pipeline role holds
``IndexFaces`` on a tenant collection. This route's role does, and it is the only
one, so "a biometric vector exists only because an identity was named" is enforced by
IAM instead of by everybody remembering. The body describes the crop and its
provenance; the service produces the vector.

**One path, two callers.** A reviewer's ``name`` decision and an unattended
``face-resolve`` chunk both POST here. That is deliberate: the provenance record, the
idempotency key and the sweeper's reconciliation all behave identically whichever party
named the person, and
there is no second implementation to drift. What differs between them is only the
``authorization`` block — a ``reviewId`` or a ``policyRef`` plus run id — and that
difference is recorded on the face row, which is what makes a later audit tractable.

**The gate is the deployment flag, checked here.** ``faces.enrollment_enabled`` is
"the one place face-vector storage is decided". With it off this route returns
404: not 403, because the route genuinely does not exist in that deployment, and a
caller that treats "forbidden" as retryable would hammer it. ``face-resolve`` *skips*
the attachment step rather than failing when enrollment is off — the identity
still exists and is still named, it simply has no vector and so will not be matched by
a future run.

**Ordering, and the window it leaves.** ``IndexFaces`` happens before the DynamoDB
transaction, because the transaction is keyed on the face id Rekognition returns
 — that key is what makes a retry converge instead of double-counting. So a
failure between the two leaves a vector with no row. This route does **not** clean that
up: it holds no ``DeleteFaces``, because a request-path role able to delete a
tenant's stored vectors is a blast radius nothing here needs. The design assigns the
reconciliation to the identity sweeper — a collection face with no ``FACE#`` row — and this
route logs the drift so it is visible immediately rather than at the next sweep. The
reverse ordering would be worse: a row naming a face id that does not exist is
invisible to the sweeper's collection-side pass and unerasable by id.

"""

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.face_settings import FACES_PERSISTENT
from domain.identity import require_identity_bearing
from handler import app, logger, tracer
from infra.identity_repository import (
    HomeIndexMismatchError,
    HomeIndexNotActiveError,
    IdentityRepository,
)
from infra.rekognition import (
    NoFaceInCropError,
    RekognitionClient,
    TooManyFacesInCropError,
)
from infra.repositories import EntityRepository
from routes._provenance import activity_context
from routes.face_collection import ensure_collection
from routes.face_settings import require_face_mode

from models import AttachFaceRequest, FaceListResponse, FaceResponse
from shared_utilities import (
    ENV_FACES_ENROLLMENT_ENABLED,
    feature_enabled,
    get_current_context,
    json_response,
    no_content_response,
    parse_request_body,
)
from shared_utilities.exceptions import (
    ForbiddenError,
    MediaLakeError,
    UnprocessableEntityError,
)

_entities = EntityRepository()
_identity = IdentityRepository()
_rekognition = RekognitionClient()

#: Bucket the crop must already live in. The derived bucket, never the execution
#: prefix: a vector whose source image expired with the run cannot be audited or
#: re-derived, and the execution prefix is on a 90-day clock while the vector is not.
_DERIVED_BUCKET_ENV = "DERIVED_BUCKET"


class CropUnusableError(UnprocessableEntityError):
    """422 ``FACE_CROP_UNUSABLE``: the CROP is the problem — no face, or two.

    Its own code because the right response differs from every other 422 here: a caller
    holding several crops of the same person should try the next one, whereas an
    unusable index target, a merged entity or a home-index mismatch would fail the same
    way whatever crop is sent. A subclass, so every existing ``UnprocessableEntityError``
    handler still treats it as the 422 it is.
    """

    def __init__(self, message: str) -> None:
        MediaLakeError.__init__(
            self,
            f"{message} [FACE_CROP_UNUSABLE]",
            error_code="FACE_CROP_UNUSABLE",
            status_code=422,
        )


def _require_enrollment_enabled() -> None:
    """404 when the deployment does not store face vectors.

    404 rather than 403: with ``faces.enrollment_enabled`` off there is no collection
    and no vector storage anywhere in the deployment, so the resource genuinely does
    not exist. A 403 would read as "ask for permission", and a caller treating it as
    retryable would keep asking.
    """
    if not feature_enabled(ENV_FACES_ENROLLMENT_ENABLED):
        raise NotFoundError(
            "face attachment is not available in this deployment: "
            "faces.enrollment_enabled is off, so no face vectors are stored. The "
            "identity can still be named — it simply will not be matched by a future "
            "run."
        )


def _load_entity(tenant_id: str, entity_id: str) -> dict[str, Any]:
    item = _entities.get(tenant_id, entity_id)
    if item is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    return item


@app.post("/entities/<entity_id>/faces")
@tracer.capture_method
def attach_face(entity_id: str):
    """Index one crop into the tenant collection and record the face row.

    Returns the stored face. A repeat of the same crop returns the same face id —
    Rekognition is deterministic per (collection, image) only insofar as the vector
    is, so the convergence guarantee actually comes from the transaction's
    ``attribute_not_exists(SK)`` condition on the returned face id.
    """
    _require_enrollment_enabled()
    ctx = get_current_context()
    # The tenant face switch (person-faces): storing a face needs `persistent`, for a
    # service caller of any provenance and for a reviewer alike.
    require_face_mode(ctx, FACES_PERSISTENT)
    req = parse_request_body(app, AttachFaceRequest)
    item = _load_entity(ctx.tenant_id, entity_id)
    row = index_and_record(ctx, entity_id, item, req)
    return json_response(FaceResponse.from_item(row), status_code=201)


def index_and_record(
    ctx: Any, entity_id: str, item: dict[str, Any], req: AttachFaceRequest
) -> dict[str, Any]:
    """Index ``req``'s crop against *item* and record the face row; returns the row.

    Everything ``POST /entities/{id}/faces`` does after authentication and the
    enrollment gate, so ``POST /entities/faces/resolve`` enrolls a freshly minted
    identity through the SAME home-index rungs, ``IndexFaces`` call, face-row
    transaction and orphan reporting — not a second copy of them.

    Raises:
        UnprocessableEntityError: a merged entity, an unusable index, or a home-index
            mismatch.
        CropUnusableError: a crop with no face / too many faces — refused BEFORE
            anything is stored, except in the backstop case, where the stray vector is
            reported as an orphan.
    """
    # Before anything touches Rekognition: a face vector is biometric data about a REAL
    # person, and enrolled on a role a future `identify` would name the character
    # instead of the actor.
    require_identity_bearing(item)
    if item.get("lifecycle_state") == "merged":
        raise UnprocessableEntityError(
            f"Entity '{entity_id}' is merged into '{item.get('merged_into')}' — "
            "attach the face to the surviving identity instead, or the vector will "
            "point at an identity nothing browses"
        )

    bucket = _derived_bucket()

    profile = _identity.get_face_profile(ctx.tenant_id, entity_id)
    collection = _resolve_home_index(ctx, item, profile, req)
    collection_id = str(collection["collection_id"])

    try:
        indexed = _rekognition.index_face(
            collection_id,
            bucket=bucket,
            key=req.crop_key,
            # The entity id on the Rekognition side is what lets the identity sweeper walk
            # the collection and find rows for its vectors, not only the reverse.
            external_image_id=entity_id,
        )
    except (NoFaceInCropError, TooManyFacesInCropError) as exc:
        stray = getattr(exc, "stray_face_id", "")
        if stray:
            # The backstop fired after IndexFaces stored the vector. It carries this
            # identity's ExternalImageId and would match in every later search.
            _report_orphan(
                collection_id,
                stray,
                entity_id=entity_id,
                tenant_id=ctx.tenant_id,
                reason="ambiguous_crop_backstop",
            )
        raise CropUnusableError(str(exc)) from exc

    attached_by = {
        "principal": ctx.principal_id or ctx.user_id or "",
        "principal_type": ctx.principal_type or "user",
    }
    authorized_by = _authorization_record(req)

    try:
        row = _identity.attach_face(
            ctx.tenant_id,
            entity_id,
            face_id=indexed.face_id,
            collection_id=collection_id,
            face_model_version=indexed.face_model_version
            or str(collection.get("face_model_version") or ""),
            source_asset_id=req.source_asset_id,
            source_representation_id=req.source_representation_id,
            frame_time_ms=req.frame_time_ms,
            bounding_box=req.bounding_box or indexed.bounding_box,
            crop_key=req.crop_key,
            attached_by=attached_by,
            authorized_by=authorized_by,
            ctx=activity_context(ctx),
            provenance=(
                req.provenance.model_dump(by_alias=True, exclude_none=True)
                if req.provenance is not None
                else None
            ),
        )
    except HomeIndexMismatchError as exc:
        _report_orphan(
            collection_id,
            indexed.face_id,
            entity_id=entity_id,
            tenant_id=ctx.tenant_id,
            reason="home_index_mismatch",
        )
        raise UnprocessableEntityError(str(exc)) from exc
    except HomeIndexNotActiveError as exc:
        # The index started erasing between our status read and the commit.
        # The vector is in a collection that is going away; report it so
        # the erasure confirmation can account for it, and tell the caller the
        # home is unavailable rather than leaving a face row behind.
        _report_orphan(
            collection_id,
            indexed.face_id,
            entity_id=entity_id,
            tenant_id=ctx.tenant_id,
            reason="home_index_not_active",
        )
        raise UnprocessableEntityError(f"{exc} [FACE_INDEX_HOME_UNAVAILABLE]") from exc
    except Exception:
        _report_orphan(
            collection_id,
            indexed.face_id,
            entity_id=entity_id,
            tenant_id=ctx.tenant_id,
            reason="row_write_failed",
        )
        raise

    logger.info(
        "Attached a face vector to an identity",
        extra={
            "entity_id": entity_id,
            "face_id": indexed.face_id,
            "collection_id": collection_id,
            "face_model_version": indexed.face_model_version,
            "authorized_by": sorted(authorized_by),
            "tenant_id": ctx.tenant_id,
        },
    )
    return row


@app.get("/entities/<entity_id>/faces")
@tracer.capture_method
def list_faces(entity_id: str):
    """The identity's stored vectors, active only, and the index they live in."""
    ctx = get_current_context()
    _load_entity(ctx.tenant_id, entity_id)
    # A survivor also shows what the entities merged into it carried.
    rows = [
        row
        for owner in (entity_id, *_entities.merged_losers(ctx.tenant_id, entity_id))
        for row in _identity.list_faces(ctx.tenant_id, owner)
    ]
    profile = _identity.get_face_profile(ctx.tenant_id, entity_id)
    home_slug = ""
    home_name = ""
    home_id = str((profile or {}).get("collection_id") or "")
    if home_id:
        home = _identity.get_collection(ctx.tenant_id, home_id)
        if home is not None:
            home_slug = str(home.get("index_slug") or "")
            home_name = str(home.get("display_name") or home_slug)
    return json_response(
        FaceListResponse(
            entity_id=entity_id,
            face_count=int(profile.get("face_count") or 0) if profile else len(rows),
            home_index_slug=home_slug,
            home_index_display_name=home_name,
            items=[FaceResponse.from_item(row) for row in rows],
        )
    )


@app.delete("/entities/<entity_id>/faces/<face_id>")
@tracer.capture_method
def remove_face(entity_id: str, face_id: str):
    """Deactivate one face. 204; 404 if no active face.

    The row stays (deactivated) with Activity; identification stops matching the
    vector at once, and the identity sweeper deletes the vector itself. The identity
    must be active (only link and match-exclusion removal accept a trashed
    endpoint); a trashed identity's faces are removed by restore-then-remove or purge.
    Not gated on enrollment: removing a biometric must work even after enrollment
    is switched off.
    """
    ctx = get_current_context()
    if not _identity.deactivate_face(ctx.tenant_id, entity_id, face_id, ctx=activity_context(ctx)):
        raise NotFoundError(f"no active face {face_id} on entity {entity_id}")
    return no_content_response()


def _resolve_home_index(
    ctx: Any, entity: dict[str, Any], profile: dict[str, Any] | None, req: AttachFaceRequest
) -> dict[str, Any]:
    """Which index this attachment lands in.

    Four rungs, and the ORDER is the design:

    1. **Sticky.** The profile already names a home → that one, whatever the request
       says. Not active → 422, never relocation: a person split across two indexes is
       a person one search misses, and moving vectors is re-indexing, not attaching.
    2. **Explicit target** (``faceIndex``, service principals only). Must exist, be
       active and searchable, or the request FAILS — no fallback. A pipeline
       configured for ``newsroom`` must not silently enroll into the default because
       ``newsroom`` was mistyped; silent fallback would hide exactly that.
    3. **Type route.** The entity type's routing row, if usable. MAY degrade to the
       default with a warning — implicit routing is the platform administrator's
       standing preference, not this caller's explicit instruction.
    4. **Tenant default** — the lazy backstop.
    """
    if profile and profile.get("collection_id"):
        home_id = str(profile["collection_id"])
        home = _identity.get_collection(ctx.tenant_id, home_id)
        if home is not None and home.get("status") == "active":
            return home
        raise UnprocessableEntityError(
            f"identity '{entity.get('entity_id')}' is enrolled in face index "
            f"'{home_id}', which is not active "
            f"({(home or {}).get('status') or 'missing'}); its vectors cannot be relocated "
            "by attaching to a different index [FACE_INDEX_HOME_UNAVAILABLE]"
        )

    if req.face_index:
        if getattr(ctx, "principal_type", "user") != "service":
            raise ForbiddenError(
                "faceIndex is accepted from service principals only; an identity's "
                "enrollment destination is a platform routing decision, not a per-request one"
            )
        target = _identity.get_collection_by_slug(ctx.tenant_id, req.face_index)
        if target is None:
            reason = "missing"
        elif target.get("status") != "active":
            reason = str(target.get("status"))
        elif not target.get("searchable", True):
            reason = "not searchable"
        else:
            return target
        raise UnprocessableEntityError(
            f"face index '{req.face_index}' is not usable for enrollment ({reason}); "
            "an explicit target is not silently replaced by the default "
            "[FACE_INDEX_TARGET_UNUSABLE]"
        )

    routed_id = _identity.find_collection_for_type(
        ctx.tenant_id, str(entity.get("entity_type_id") or "")
    )
    if routed_id:
        routed = _identity.get_collection(ctx.tenant_id, routed_id)
        if (
            routed is not None
            and routed.get("status") == "active"
            and routed.get("searchable", True)
        ):
            return routed
        logger.warning(
            "Type route points at an unusable face index; falling back to the default",
            extra={
                "entity_type_id": entity.get("entity_type_id"),
                "routed_collection_id": routed_id,
                "status": (routed or {}).get("status"),
                "tenant_id": ctx.tenant_id,
            },
        )

    return ensure_collection(ctx.tenant_id)


def _authorization_record(req: AttachFaceRequest) -> dict[str, str]:
    """Flatten the authorization into what the face row stores.

    Only the populated half is stored. A row carrying both keys with one empty would
    make "was this a human decision" a truthiness question rather than a presence
    one, and that is the single question the record exists to answer.
    """
    record: dict[str, str] = {}
    if req.authorization.review_id:
        record["review_id"] = req.authorization.review_id
    if req.authorization.policy_ref:
        record["policy_ref"] = req.authorization.policy_ref
    if req.authorization.run_id:
        record["run_id"] = req.authorization.run_id
    record["authorized_at"] = datetime.now(UTC).isoformat()
    return record


def _derived_bucket() -> str:
    bucket = os.environ.get(_DERIVED_BUCKET_ENV, "")
    if not bucket:
        raise UnprocessableEntityError(
            f"{_DERIVED_BUCKET_ENV} is not configured, so the crop cannot be read. "
            "Indexing from the execution prefix is not an option: the vector would "
            "outlive its source image."
        )
    return bucket


def _report_orphan(
    collection_id: str, face_id: str, *, entity_id: str, tenant_id: str, reason: str
) -> None:
    """Record and log a vector whose row was never written.

    This route deliberately does **not** delete it. The Entity Service API role holds
    no ``DeleteFaces``: a request-path role able to remove a tenant's stored
    vectors is a blast radius nothing in this design needs, and erasure has its own
    Lambda with its own role. The design assigns exactly this reconciliation to the identity
    sweeper — a collection face with no ``FACE#`` row. The ``ORPHANFACE#`` row is what
    makes that reconciliation (and an identity's erasure) find THIS vector without
    walking the collection; the log is what makes the drift visible now.

    Best-effort: the request is already failing for its own reason, and a bookkeeping
    failure must not replace that reason. The sweeper's collection scan is the backstop
    for a record that could not be written.
    """
    logger.warning(
        "IndexFaces succeeded but the face row was not written — the vector is "
        "orphaned until the retention sweeper reconciles it",
        extra={
            "entity_id": entity_id,
            "face_id": face_id,
            "collection_id": collection_id,
            "reason": reason,
        },
    )
    try:
        _identity.record_orphan_face(
            tenant_id,
            collection_id=collection_id,
            face_id=face_id,
            entity_id=entity_id,
            reason=reason,
        )
    except Exception:  # noqa: BLE001 - bookkeeping must not mask the request's own error
        logger.exception(
            "Could not record an orphaned face vector; the sweeper's scan will find it",
            extra={"entity_id": entity_id, "face_id": face_id, "collection_id": collection_id},
        )

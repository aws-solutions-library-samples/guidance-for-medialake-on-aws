"""Evidence bindings — attach and read.

``POST /entities/{id}/evidence``   bind one piece of identifying evidence
``GET  /entities/{id}/evidence``   the identity's evidence view, all modalities

The modality-generic generalization of the face surface, with the same governance
shape: the route is the only writer, every row records who attached it under which
authorization, and the reverse pointer written in the same transaction is what
makes "whose evidence is this" a lookup rather than a scan.

Two refusals are the load-bearing part of this module:

* **``face`` is refused here**, pointing at ``POST /entities/{id}/faces``. That
  route holds the IndexFaces obligations (the cap, the crop provenance, the
  sweeper contract); a generic path accepting face pointers would be a second
  write path for the same modality, which is drift by construction.
* **``voice`` is gated on its own enrollment flag**, default OFF, and refused with
  a named error — never accepted and dropped. The flag is
  ``identity_features.ENV_VOICES_ENROLLMENT_ENABLED`` (``faces.voice_enrollment_enabled``
  at synth; promoted it there, follow-on F2). Past the
  flag, a voice attach also needs the tenant switch ``identity.voiceprints`` to be
  ``persistent``; ``off`` and ``hour_only`` keep nothing, so the attach is refused
  with ``EVIDENCE_VOICE_TENANT_OFF``.

Voice bindings are the stored-voiceprint lifecycle's rows, so this module
also owns two of its rules: an attach beyond 20 voiceprints per person detaches the
oldest (vector deleted), and ``DELETE /entities/{id}/evidence/voice`` ("Remove voice
data") detaches every voice binding of the person, vectors first.

"""

from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.evidence import (
    GENERIC_ATTACH_MODALITIES,
    EvidencePointerError,
    canonical_evidence_key,
    validate_pointer,
)
from domain.identity import require_identity_bearing
from domain.voice_evidence import VOICEPRINTS_PERSISTENT, effective_mode
from handler import app, logger, tracer
from infra import face_lifecycle, voice_lifecycle
from infra.identity_repository import EvidenceConflictError, IdentityRepository
from infra.repositories import EntityRepository
from routes._provenance import activity_context

from models import (
    AttachEvidenceRequest,
    EvidenceListResponse,
    EvidenceResponse,
)
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    parse_request_body,
)
from shared_utilities.exceptions import ConflictError, UnprocessableEntityError
from shared_utilities.identity_features import ENV_VOICES_ENROLLMENT_ENABLED, feature_enabled

_entities = EntityRepository()
_identity = IdentityRepository()


def _load_entity(tenant_id: str, entity_id: str) -> dict[str, Any]:
    item = _entities.get(tenant_id, entity_id)
    if item is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    return item


@app.post("/entities/<entity_id>/evidence")
@tracer.capture_method
def attach_evidence(entity_id: str):
    """Bind one piece of evidence to an identity.

    A repeat of the same pointer by the same identity converges on the existing
    row; the same pointer claimed by a second identity is a 409 naming the
    holder — a review question (probably a merge), never a silent second binding.
    """
    ctx = get_current_context()
    req = parse_request_body(app, AttachEvidenceRequest)
    return json_response(
        EvidenceResponse.from_item(apply_attach_evidence(ctx, entity_id, req)), status_code=201
    )


def apply_attach_evidence(ctx, entity_id: str, req: AttachEvidenceRequest) -> dict:
    """``POST /entities/{id}/evidence`` minus HTTP; the binding row."""

    if req.modality not in GENERIC_ATTACH_MODALITIES:
        if req.modality == "face":
            raise BadRequestError(
                "face evidence is attached through POST /entities/{id}/faces, "
                "which owns the IndexFaces obligations (capacity, crop "
                "provenance, sweeper reconciliation); this route does not "
                "duplicate that write path"
            )
        raise BadRequestError(
            f"unknown evidence modality {req.modality!r}; this route accepts "
            f"{sorted(GENERIC_ATTACH_MODALITIES)}"
        )

    # Absent reads as OFF — the restrictive direction, same as every identity flag.
    if req.modality == "voice" and not feature_enabled(ENV_VOICES_ENROLLMENT_ENABLED):
        # EVIDENCE_VOICE_GATED: refused by name, not accepted-and-dropped, and not
        # a 404 — the route exists and celebrity works in the same deployment.
        raise BadRequestError(
            "voice evidence is not storable in this deployment: voice enrollment "
            "is not enabled. The binding shape is reserved for the native "
            "diarization feature; nothing was stored. [EVIDENCE_VOICE_GATED]"
        )
    if req.modality == "voice":
        # The tenant switch is read on every attach, not trusted from the caller: a
        # run that read ``persistent`` before an admin switched it off must not
        # attach after the purge ran, because the purge fires once, on leaving
        # ``persistent``, and nothing would remove the late binding.
        stored = (_identity.get_voice_settings(ctx.tenant_id) or {}).get("voiceprints")
        mode = effective_mode(
            stored, enrollment_enabled=feature_enabled(ENV_VOICES_ENROLLMENT_ENABLED)
        )
        if mode != VOICEPRINTS_PERSISTENT:
            raise BadRequestError(
                f"voice evidence is not storable for this tenant: its voiceprint "
                f"switch is {mode!r}, and only 'persistent' keeps voiceprints. "
                "Nothing was stored. [EVIDENCE_VOICE_TENANT_OFF]"
            )

    try:
        pointer = validate_pointer(req.modality, req.pointer)
        evidence_key = canonical_evidence_key(req.modality, pointer)
    except EvidencePointerError as exc:
        raise BadRequestError(str(exc)) from exc

    item = _load_entity(ctx.tenant_id, entity_id)
    # A character or a story place has no evidence of its own: what identifies a role
    # is the person who plays it.
    require_identity_bearing(item)
    if item.get("lifecycle_state") == "merged":
        raise UnprocessableEntityError(
            f"Entity '{entity_id}' is merged into '{item.get('merged_into')}' — "
            "attach the evidence to the surviving identity instead, or it will "
            "point at an identity nothing browses"
        )

    attached_by = {
        "principal": ctx.user_id or "",
        "source_service": getattr(ctx, "source_service", "") or "",
    }
    authorized_by: dict[str, str] = {}
    if req.authorization.review_id:
        authorized_by["review_id"] = req.authorization.review_id
    if req.authorization.policy_ref:
        authorized_by["policy_ref"] = req.authorization.policy_ref
    if req.authorization.run_id:
        authorized_by["run_id"] = req.authorization.run_id

    try:
        row = _identity.attach_evidence(
            ctx.tenant_id,
            entity_id,
            modality=req.modality,
            evidence_key=evidence_key,
            pointer=pointer,
            source_asset_id=req.source_asset_id,
            attached_by=attached_by,
            authorized_by=authorized_by,
            ctx=activity_context(ctx),
        )
    except EvidenceConflictError as exc:
        raise ConflictError(str(exc)) from exc

    logger.info(
        "Attached evidence to an identity",
        extra={
            "entity_id": entity_id,
            "modality": req.modality,
            "evidence_key": evidence_key,
            "authorized_by": sorted(authorized_by),
            "tenant_id": ctx.tenant_id,
        },
    )
    if req.modality == "voice":
        # The 20-per-person cap: the oldest binding beyond it is detached
        # and its vector deleted in the same request, so a voice model follows the
        # person's recent recordings. Raised rather than swallowed: the attach is
        # committed and converges on retry, while a cap left unenforced would keep
        # a vector nobody asked to keep.
        voice_lifecycle.enforce_cap(_identity, ctx.tenant_id, entity_id, ctx=activity_context(ctx))
    return row


@app.delete("/entities/<entity_id>/evidence/voice")
@tracer.capture_method
def remove_voice_evidence(entity_id: str):
    """ "Remove voice data": detach every voice binding of a person, vectors first.

    The vectors are deleted from the speaker index and each binding is deactivated,
    so the record of what was bound survives while nothing can match it any more.
    Idempotent: a person with no active voice binding answers ``removed: 0``.
    """
    ctx = get_current_context()
    _load_entity(ctx.tenant_id, entity_id)
    removed = voice_lifecycle.detach_all(
        _identity, ctx.tenant_id, entity_id, ctx=activity_context(ctx)
    )
    logger.info(
        "Removed a person's voice data",
        extra={"entity_id": entity_id, "removed": removed, "tenant_id": ctx.tenant_id},
    )
    return json_response({"entityId": entity_id, "removed": removed})


@app.delete("/entities/<entity_id>/evidence/face")
@tracer.capture_method
def remove_face_evidence(entity_id: str):
    """ "Remove face data" (person-faces): a person's enrolled faces and face clusters.

    Every active enrolled face is deactivated (``identify`` stops returning it at once;
    the sweeper deletes the vector), and every face-cluster registry cluster bound to the
    person is deleted with its vectors and crops. The person stays; a face seen again
    later starts a new unnamed cluster. Idempotent. Works in every face mode, so a tenant
    that switched faces off can still remove data.
    """
    ctx = get_current_context()
    _load_entity(ctx.tenant_id, entity_id)
    counts = face_lifecycle.remove_face_data(
        _identity, ctx.tenant_id, entity_id, ctx=activity_context(ctx)
    )
    logger.info(
        "Removed a person's face data",
        extra={"entity_id": entity_id, "tenant_id": ctx.tenant_id, **counts},
    )
    return json_response(
        {
            "entityId": entity_id,
            "facesRemoved": counts["faces_deactivated"],
            "faceClustersDeleted": counts["face_clusters_deleted"],
        }
    )


@app.get("/entities/<entity_id>/evidence")
@tracer.capture_method
def list_evidence(entity_id: str):
    """The identity's evidence view — generic bindings plus the face summary.

    The face DETAIL stays on ``GET /entities/{id}/faces`` (which owns the capacity
    contract); the summary rides here so "what backs this identity" is one call.
    """
    ctx = get_current_context()
    _load_entity(ctx.tenant_id, entity_id)
    # A survivor also shows what the entities merged into it carried.
    rows = [
        row
        for owner in (entity_id, *_entities.merged_losers(ctx.tenant_id, entity_id))
        for row in _identity.list_evidence(ctx.tenant_id, owner)
    ]
    profile = _identity.get_face_profile(ctx.tenant_id, entity_id)
    return json_response(
        EvidenceListResponse(
            entity_id=entity_id,
            items=[EvidenceResponse.from_item(row) for row in rows],
            face_count=int(profile.get("face_count") or 0) if profile else 0,
            face_collection_id=str(profile.get("collection_id") or "") if profile else "",
        )
    )


@app.delete("/entities/<entity_id>/evidence/<modality>/<evidence_key>")
@tracer.capture_method
def remove_evidence(entity_id: str, modality: str, evidence_key: str):
    """Deactivate one evidence binding. 204; 404 if not active.

    Releases the uniqueness pointer so the evidence can be bound to another
    identity, and keeps the historical row with Activity. Provider data the key
    points at is not touched. The identity must be active.
    """
    apply_remove_evidence(get_current_context(), entity_id, modality, evidence_key)
    return no_content_response()


def apply_remove_evidence(ctx, entity_id: str, modality: str, evidence_key: str) -> None:
    """``DELETE /entities/{id}/evidence/{modality}/{key}`` minus HTTP."""
    removed = _identity.deactivate_evidence(
        ctx.tenant_id, entity_id, modality, evidence_key, ctx=activity_context(ctx)
    )
    if not removed:
        raise NotFoundError(f"no active {modality} evidence {evidence_key} on entity {entity_id}")

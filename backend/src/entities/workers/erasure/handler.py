"""Erasure worker and retention sweeper.

Two entry points sharing one module because they share most of their code, and
kept as **separate triggers** because the distinction matters: the sweeper is cost
and retention on a schedule; erasure is an obligation on request. The erasure trigger exists so
an erasure never waits on a schedule to finish.

Erasure is the direct benefit of bringing face recognition in-house: it is one
worker with one list of things to remove, all of them inside Media Lake, and every
one of them reachable from an entity id through a named key path. Under the
external stack this was not expressible at all.

Invoked with ``{"entityId": ..., "tenantId": ..., "requestedBy": {...}}``. Safe to
re-invoke: the completion record carries the checkpoint, every step is idempotent,
and a finished erasure returns its record unchanged.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

try:  # Lambda runtime: the handler's directory is the import root
    import clients
    import index_erasure
    import purge_jobs
    import steps
except ModuleNotFoundError:  # tests import as a package
    from workers.erasure import clients, index_erasure, purge_jobs, steps

from domain.activity import ActivityContext
from domain.events import (
    EntityDeleted,
    EntityPurged,
    EntityPurging,
    RelationshipDeleted,
    TenantDataErased,
)
from infra import face_lifecycle, identity_keys, proposal_outbox, voice_lifecycle
from infra.display_art_repository import DisplayArtRepository
from infra.identity_proposals_repository import IdentityProposalsRepository
from infra.identity_repository import PURGE_REASON_ERASURE, IdentityRepository
from infra.repositories import EntityRepository

from shared_utilities import background_middleware, tenant_erasure
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_identity = IdentityRepository()
_entities = EntityRepository()
_art = DisplayArtRepository()
_proposals = IdentityProposalsRepository()

#: The non-voice proposal rows tenant erasure closes and deletes (the voice purge handles
#: ``VOICEPROPOSAL#`` with the rest of the voice registry).
_OTHER_PROPOSAL_PREFIXES: tuple[str, ...] = (
    identity_keys.FACEPROPOSAL,
    identity_keys.NAMEPROPOSAL,
    identity_keys.EVIDENCEPROPOSAL,
)

#: The lanes that can carry a ``personId``. Named, not discovered: erasure must
#: cover every identity-bearing lane, and a list is auditable where a heuristic over
#: whatever namespaces happen to exist is not. Adding a lane means adding it here,
#: which is the intended friction.
IDENTITY_LANES: tuple[str, ...] = ("appearances.people", "audio.speaker-turns")

FACE_CROP_BUCKET = os.environ.get("DERIVED_BUCKET", "")
PIPELINE_BUCKET = os.environ.get("RUNTIME_DATA_BUCKET", "")
DISPLAY_BUCKET = os.environ.get("DISPLAY_BUCKET", "")

#: Run artifacts live under the execution prefix; the crops sit in the same prefix,
#: so one prefix delete takes the evidence and its images together.
_RUN_PREFIX = "tenants/{tenant_id}/runs/{run_id}/"
_FACE_CROP_PREFIX = "tenants/{tenant_id}/faces/{entity_id}/"

#: Presentation art, keyed ``tenant/{t}/entity/{id}/{slot}/{hash}.{ext}`` (see
#: ``shared_utilities.display_art``). Note ``tenant/`` singular — the Display
#: bucket's root differs from the Derived bucket's ``tenants/``, and using the
#: wrong one would delete nothing while reporting success.
_ART_PREFIX = "tenant/{tenant_id}/entity/{entity_id}/"


class ErasurePlan:
    """What the enumerate step found. Re-derived on every resume, never cached."""

    def __init__(
        self,
        *,
        face_ids: list[str],
        collection_id: str,
        asset_ids: list[str],
        run_ids: list[str],
        orphans: list[tuple[str, str]] | None = None,
    ) -> None:
        self.face_ids = face_ids
        self.collection_id = collection_id
        self.asset_ids = asset_ids
        self.run_ids = run_ids
        #: ``(collection_id, face_id)`` of vectors labelled with this identity that no
        #: face row owns. Not reachable from the rows, so enumerated separately — and
        #: possibly in a DIFFERENT collection than the profile's home.
        self.orphans = orphans or []


def _enumerate(tenant_id: str, entity_id: str) -> ErasurePlan:
    """Derive the whole plan from the entity id. Reads only.

    Re-derived rather than checkpointed because state moves: a lane committed
    between two attempts adds an asset, and an erasure that worked from a plan
    captured at the first attempt would miss it and still report success.
    """
    faces = _identity.list_faces(tenant_id, entity_id, include_deactivated=True)
    profile = _identity.get_face_profile(tenant_id, entity_id) or {}
    contributions = _identity.list_contributions(tenant_id, entity_id)
    # Live hours whose speakers' voice clusters are bound to the person:
    # their audio.speaker-turns lanes carry the person's id although the rollup ledger
    # may not list the hour, so LANES redacts them too. The clusters are deleted at the
    # end of LANES, so a resumed saga still finds them until the redaction is done.
    voice_assets = voice_lifecycle.person_voice_assets(tenant_id, entity_id)
    # The same for the person's face clusters (person-faces): the scope and source
    # assets of their faces carry the person's id on appearances.people.
    face_assets = face_lifecycle.person_face_assets(tenant_id, entity_id)

    return ErasurePlan(
        face_ids=[
            str(row["rekognition_face_id"])
            for row in faces
            # A deactivated face's vector is already gone; asking Rekognition to
            # delete it again is harmless but noisy, and skipping it keeps the
            # step's count honest.
            if row.get("status") == "active" and row.get("rekognition_face_id")
        ],
        collection_id=str(profile.get("collection_id") or ""),
        asset_ids=sorted(
            {str(row["asset_id"]) for row in contributions if row.get("asset_id")}
            | voice_assets
            | face_assets
        ),
        run_ids=sorted({str(row["run_id"]) for row in contributions if row.get("run_id")}),
        orphans=sorted(
            (str(row["collection_id"]), str(row["rekognition_face_id"]))
            for row in _identity.list_orphan_faces(tenant_id, entity_id=entity_id)
            if row.get("collection_id") and row.get("rekognition_face_id")
        ),
    )


def _erase_orphans(tenant_id: str, orphans: list[tuple[str, str]]) -> int:
    """Delete the orphaned vectors labelled with this identity, then their records.

    The vector first, the record second: a record whose vector is gone is harmless
    (the sweeper drops it), while a vector whose record was dropped first is invisible
    to erasure again — the gap these records exist to close. Idempotent: deleting an
    absent face (or from an absent collection) reports zero, and a re-run finds only
    the records not yet dropped.
    """
    by_collection: dict[str, list[str]] = {}
    for collection_id, face_id in orphans:
        by_collection.setdefault(collection_id, []).append(face_id)
    deleted = 0
    for collection_id, face_ids in by_collection.items():
        deleted += clients.delete_faces(collection_id, face_ids)
        for face_id in face_ids:
            _identity.delete_orphan_face(tenant_id, collection_id, face_id)
    return deleted


def erase_identity(tenant_id: str, entity_id: str, requested_by: dict[str, str]) -> dict[str, Any]:
    """Erasure: bypass Trash, claim the entity for purge, and purge it."""
    record = _identity.get_erasure_record(tenant_id, entity_id)
    if record is None:
        claimed = _entities.claim_purge(
            tenant_id,
            entity_id,
            ctx=ActivityContext.system("erasure-worker"),
            job=_identity.purge_job_item(
                tenant_id, entity_id, reason=PURGE_REASON_ERASURE, requested_by=requested_by
            ),
            from_trash=False,
        )
        if not claimed and _entities.get(tenant_id, entity_id, with_metadata=False) is not None:
            raise RuntimeError(f"could not claim entity {entity_id} for erasure")
    return purge_identity(tenant_id, entity_id, requested_by)


def _close_person_proposals(tenant_id: str, entity_id: str) -> int:
    """Close every open proposal whose subjects name *entity_id*. Idempotent."""
    closed = 0
    for row in proposal_outbox.open_rows(
        tenant_id, identity_keys.IDENTITY_PROPOSAL_PREFIXES, subject=entity_id
    ):
        if _proposals.decide(tenant_id, row, status="subject_erased", decided_by="erasure-worker"):
            closed += 1
    return closed


def _count_metric(name: str, value: int = 1) -> None:
    """Add *value* to the count *name*. Never raises: telemetry must not change a purge."""
    try:
        metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)
    except Exception:  # noqa: BLE001 - see docstring
        logger.warning("purge metric not emitted", extra={"metric": name}, exc_info=True)


def purge_identity(
    tenant_id: str, entity_id: str, requested_by: dict[str, str] | None = None
) -> dict[str, Any]:
    """Walk the step list, checkpointing after each one.

    ``PurgeStarted`` counts a purge once, when its ENUMERATE step runs (a resume after a
    crash does not count again). ``PurgeFailed`` counts an attempt that raised; the job
    resumer retries it, so one purge can fail more than once.
    """
    try:
        return _run_purge(tenant_id, entity_id, requested_by)
    except Exception:
        _count_metric("PurgeFailed")
        raise


def _run_purge(
    tenant_id: str, entity_id: str, requested_by: dict[str, str] | None = None
) -> dict[str, Any]:
    record = _identity.get_erasure_record(tenant_id, entity_id) or {}
    requested_by = requested_by or dict(record.get("requested_by") or {"type": "system"})
    completed: list[str] = list(record.get("completed_steps") or [])

    if steps.is_complete(completed):
        logger.info(
            "Purge already complete; returning the existing record",
            extra={"entity_id": entity_id},
        )
        return record

    erasure_id = f"erasure-{entity_id}"
    core = _entities.get(tenant_id, entity_id, with_metadata=False) or {}
    plan = _enumerate(tenant_id, entity_id)
    counts: dict[str, int] = {}

    for step in steps.remaining_steps(completed):
        if step == steps.ENUMERATE:
            _count_metric("PurgeStarted")
            # The job has started: tell consumers to stop work on this entity. Ids and
            # the enumerated reason only. A repeat after a crash before the checkpoint is
            # harmless; every consumer reconciles from the row.
            publish_event(
                EntityPurging(
                    entity_id=entity_id,
                    tenant_id=tenant_id,
                    performed_by=str(requested_by.get("id") or requested_by.get("type") or ""),
                    reason=str(record.get("reason") or ""),
                )
            )
            counts["faces_found"] = len(plan.face_ids)
            counts["orphan_vectors_found"] = len(plan.orphans)
            counts["assets_found"] = len(plan.asset_ids)
            counts["runs_found"] = len(plan.run_ids)

        elif step == steps.FACES:
            counts["vectors_deleted"] = (
                clients.delete_faces(plan.collection_id, plan.face_ids) if plan.collection_id else 0
            )
            counts["face_rows_deleted"] = _identity.delete_face_rows(tenant_id, entity_id)
            counts["orphan_vectors_deleted"] = _erase_orphans(tenant_id, plan.orphans)

        elif step == steps.CROPS:
            counts["crops_deleted"] = clients.delete_prefix(
                FACE_CROP_BUCKET,
                _FACE_CROP_PREFIX.format(tenant_id=tenant_id, entity_id=entity_id),
            )

        elif step == steps.ART:
            # Objects first, by PREFIX rather than from the rows: the prefix also
            # covers art already tagged superseded and still inside its retention
            # window, which is precisely the set a row-driven delete would leave
            # behind — and every one of those objects is a picture of the person
            # being erased.
            counts["art_objects_deleted"] = clients.delete_prefix(
                DISPLAY_BUCKET,
                _ART_PREFIX.format(tenant_id=tenant_id, entity_id=entity_id),
            )
            counts["art_rows_deleted"] = len(_art.delete_all_for_entity(tenant_id, entity_id))

        elif step == steps.VOICE:
            # Vectors by key from the voice rows, then the rows. Idempotent:
            # a re-run finds no voice rows and deletes nothing.
            # The person's voice clusters go after LANES, which finds
            # their live hours through them.
            counts.update(
                voice_lifecycle.erase_entity(
                    _identity, tenant_id, entity_id, include_clusters=False
                )
            )

        elif step == steps.EVIDENCE:
            # Forward rows and their reverse pointers.
            # Idempotent by construction — a re-run Queries an empty prefix —
            # and it never unbinds a pointer another identity has since claimed;
            # the repository deletes reverse rows conditionally on still naming
            # this entity. Voice vectors and rows went in the VOICE step before it.
            counts["evidence_rows_deleted"] = _identity.delete_evidence_rows(tenant_id, entity_id)

        elif step == steps.LANES:
            rows = 0
            for asset_id in plan.asset_ids:
                for namespace in IDENTITY_LANES:
                    result = clients.redact_segment_lane(
                        tenant_id, asset_id, namespace, entity_id, erasure_id
                    )
                    rows += int(result.get("rowsRedacted") or 0)
            counts["lane_rows_redacted"] = rows
            # Now the turn lanes of the person's live hours are redacted, their voice
            # clusters go: vector first, then rows, keeping hour-speaker markers.
            counts["voice_clusters_deleted"] = voice_lifecycle.delete_person_clusters(
                tenant_id, entity_id
            )
            # And the person's face clusters (person-faces): vectors and crops first,
            # then rows, keeping {status: deleted} ref markers so labels answer deleted.
            counts["face_clusters_deleted"] = face_lifecycle.delete_person_clusters(
                tenant_id, entity_id
            )

        elif step == steps.REVIEWS:
            redacted = 0
            for asset_id in plan.asset_ids:
                result = clients.redact_review_evidence(tenant_id, asset_id, entity_id, erasure_id)
                redacted += int(result.get("reviewsRedacted") or 0)
            counts["reviews_redacted"] = redacted

        elif step == steps.ARTIFACTS:
            deleted = 0
            for run_id in plan.run_ids:
                deleted += clients.delete_prefix(
                    PIPELINE_BUCKET,
                    _RUN_PREFIX.format(tenant_id=tenant_id, run_id=run_id),
                )
            counts["artifact_objects_deleted"] = deleted

        elif step == steps.CONSTRAINTS:
            counts["constraints_deleted"] = _identity.delete_match_exclusions(tenant_id, entity_id)
            # person-faces every open identity proposal naming the person closes
            # (`subject_erased`), which closes its review item, so no reviewer is asked
            # about a person who no longer exists.
            counts["proposals_closed"] = _close_person_proposals(tenant_id, entity_id)

        elif step == steps.ROLLUPS:
            counts["rollup_rows_deleted"] = _identity.delete_rollups(tenant_id, entity_id)

        elif step == steps.RELATIONSHIPS:
            counts["relationships_deleted"] = _delete_relationships(tenant_id, entity_id)

        elif step == steps.MERGED:
            survivor = str(core.get("merged_into") or "")
            if survivor and core.get("lifecycle_state") == "merged":
                _entities.delete_merge_redirect(tenant_id, survivor, entity_id)
                counts["merge_redirects_deleted"] = 1
            # This entity as a SURVIVOR: its absorbed losers' redirects are
            # marked dead before the partition (and its MERGED# rows) goes, so a read
            # that follows one stops at the loser rather than at a missing entity.
            retired = 0
            for loser_id in _entities.merged_losers(tenant_id, entity_id):
                if _entities.retire_merge_redirect(
                    tenant_id, loser_id, entity_id, ctx=ActivityContext.system("purge-worker")
                ):
                    retired += 1
            counts["merge_redirects_retired"] = retired

        elif step == steps.PARTITION:
            deleted = 0
            # Repeated until empty, so a row written during the purge cannot survive it.
            while page := _entities.partition_page(tenant_id, entity_id):
                deleted += _entities.delete_keys(page)
            counts["partition_rows_deleted"] = deleted

        elif step == steps.PROJECTIONS:
            # The existing consumers of EntityDeleted remove the Neptune vertex, the
            # search document and the embedding; EntityPurged removes the Activity
            # documents. Both are idempotent, and CORE is still present (purging), which
            # every consumer treats as "not projected" (``projection_state``). That this
            # worked is confirmed by the VERIFY step, not assumed.
            publish_event(
                EntityDeleted(entity_id=entity_id, tenant_id=tenant_id, performed_by="purge")
            )
            publish_event(EntityPurged(entity_id=entity_id, tenant_id=tenant_id))

        elif step == steps.VERIFY:
            # CORE is deleted only once every projection is confirmed gone. A sink that
            # still holds something gets the removal events again and fails the step;
            # the checkpoint stands at PROJECTIONS and the job resumer retries.
            pending = clients.projections_pending(tenant_id, entity_id)
            counts["projections_pending"] = len(pending)
            if pending:
                _count_metric("PurgeProjectionPending", len(pending))
                publish_event(
                    EntityDeleted(entity_id=entity_id, tenant_id=tenant_id, performed_by="purge")
                )
                publish_event(EntityPurged(entity_id=entity_id, tenant_id=tenant_id))
                raise clients.ErasureStepError(
                    f"projections still present for {entity_id}: {', '.join(pending)}"
                )

        elif step == steps.CORE:
            counts["core_deleted"] = int(_entities.delete_purged_core(tenant_id, entity_id))

        elif step == steps.COMPLETE:
            _count_metric("EntityPurgesCompleted")

        completed.append(step)
        record = _identity.put_erasure_record(
            tenant_id,
            entity_id,
            requested_by=requested_by,
            step_counts=counts,
            completed_steps=completed,
            status="completed" if step == steps.COMPLETE else "in_progress",
        )
        logger.info(
            "Erasure step complete",
            extra={"entity_id": entity_id, "step": step, "counts": counts},
        )

    return record


def _delete_relationships(tenant_id: str, entity_id: str) -> int:
    """Remove every link the entity is part of, both copies of each.

    The entity is an endpoint of every row in its partition, so each delete is
    addressed from this entity; ``delete_relationship`` removes both copies in one
    transaction. Each delete commits the same ``RelationshipDeleted`` the API's
    unlink does, so the relationship and asset-link indexes drop the link too;
    without it the indexes kept counting links the purge had removed.
    """

    def deleted_event(row: dict[str, Any]) -> RelationshipDeleted:
        return RelationshipDeleted(
            relationship_id=str(row.get("relationship_id") or ""),
            tenant_id=tenant_id,
            performed_by="purge-worker",
            source_id=str(row.get("source_id") or ""),
            target_id=str(row.get("target_id") or ""),
            relationship_type=str(row.get("relationship_type") or ""),
            source_type=str(row.get("source_type") or ""),
            target_type=str(row.get("target_type") or ""),
        )

    deleted = 0
    for row in _entities.list_relationships(tenant_id, entity_id):
        relationship_id = str(row.get("relationship_id") or "")
        if relationship_id and _entities.delete_relationship(
            tenant_id,
            entity_id,
            relationship_id,
            ctx=ActivityContext.system("purge-worker"),
            event_for=deleted_event,
            purging=True,
        ):
            deleted += 1
            # With no other entity endpoint (an asset link, or a self-link) no
            # Activity row survives to carry the event, so it is published here.
            if not _surviving_entity_endpoint(row, entity_id):
                publish_event(deleted_event(row))
    return deleted


def _surviving_entity_endpoint(row: dict[str, Any], purged_id: str) -> bool:
    """Whether the link has an entity endpoint other than the one being purged."""
    return any(
        row.get(f"{side}_type") != "asset"
        and row.get(f"{side}_id")
        and row.get(f"{side}_id") != purged_id
        for side in ("source", "target")
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Erase one identity, one face index, every index of a deleted tenant, or voiceprints.

    Six shapes, dispatched on what the event carries:

    * ``{"entityId", "tenantId", "requestedBy"}`` — per-identity erasure.
    * EventBridge ``FaceIndexErasureRequested`` (or a direct
      ``{"collectionId", "tenantId"}``) — one custom index.
    * EventBridge ``TenantDeletionRequested`` — the tenant's stored voiceprints and
      every index the tenant has, default included, then a
      ``TenantDataErased(domain="entities")`` ack.
    * EventBridge ``EntityDeleted`` — acknowledged only: a trashed person's voice data
      is erased by the purge saga's VOICE step, not on the move to Trash.
    * EventBridge ``VoiceprintPurgeRequested`` — every stored voiceprint of a tenant
      whose switch left ``persistent``, and its voice registry.
    * EventBridge ``AssetPermanentlyDeleted`` — the asset's hour speakers leave the voice
      registry.
    * EventBridge ``FacePurgeRequested`` — every enrolled face of a tenant whose face
      switch left ``persistent`` (person-faces).

    All of them are idempotent — safe to re-invoke after a partial failure.
    """
    detail_type = str(event.get("detail-type") or "")
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}

    action = str(event.get("action") or "")
    if action:
        return _purge_action(action, event, context)

    if detail_type == "TenantDeletionRequested":
        return _erase_tenant_indexes(detail)

    if detail_type == "EntityDeleted":
        # EntityDeleted now means "moved to Trash", which a restore undoes, so a
        # trashed person's voiceprints stay until the purge. The purge saga (and an
        # identity erasure) runs the VOICE step before PARTITION: vectors by key, then
        # the rows. Erasing them here would leave a restored person without
        # the voice data they had.
        entity_id = str(detail.get("entity_id") or "")
        return {"entityId": entity_id, "voice": "kept_until_purge"}

    if detail_type == "VoiceprintPurgeRequested":
        # The tenant switch left `persistent`: nothing may be kept.
        tenant_id = str(detail.get("tenant_id") or "")
        if not tenant_id:
            raise ValueError("VoiceprintPurgeRequested without a tenant_id")
        return {"tenantId": tenant_id, **voice_lifecycle.purge_tenant(_identity, tenant_id)}

    if detail_type == "FacePurgeRequested":
        # The tenant face switch left `persistent` (person-faces): nothing may be kept.
        tenant_id = str(detail.get("tenant_id") or "")
        if not tenant_id:
            raise ValueError("FacePurgeRequested without a tenant_id")
        return {
            "tenantId": tenant_id,
            **purge_tenant_faces(
                tenant_id,
                requested_at=str(detail.get("requested_at") or ""),
                requested_by=str(detail.get("requested_by") or ""),
            ),
        }

    if detail_type == "AssetPermanentlyDeleted":
        # An hour or source asset left the trash for good: its hour speakers leave the
        # voice registry. Moving to the trash does nothing.
        tenant_id = str(detail.get("tenant_id") or detail.get("tenantId") or "")
        asset_id = str(detail.get("asset_id") or detail.get("assetId") or "")
        if not (tenant_id and asset_id):
            raise ValueError("AssetPermanentlyDeleted without a tenant_id and asset_id")
        # Both registries (and person-faces). Each is idempotent; a
        # failure in one does not skip the other, and is raised afterwards so the event
        # is retried.
        result: dict[str, Any] = {"tenantId": tenant_id, "assetId": asset_id}
        failures: list[Exception] = []
        for purge in (voice_lifecycle.purge_asset, face_lifecycle.purge_asset):
            try:
                result.update(purge(tenant_id, asset_id))
            except Exception as exc:  # noqa: BLE001 — raised below after the other ran
                logger.exception("Asset purge step failed", extra={"asset_id": asset_id})
                failures.append(exc)
        if failures:
            raise failures[0]
        return result

    if detail_type == "FaceIndexErasureRequested" or event.get("collectionId"):
        source = detail if detail_type else event
        tenant_id = str(source.get("tenant_id") or source.get("tenantId") or "")
        collection_id = str(source.get("collection_id") or source.get("collectionId") or "")
        if not (tenant_id and collection_id):
            raise ValueError("index erasure requires tenantId and collectionId")
        requested_by = source.get("requested_by") or source.get("requestedBy") or {"type": "system"}
        record = index_erasure.erase_index(
            tenant_id,
            collection_id,
            {str(k): str(v) for k, v in dict(requested_by).items()},
            remaining_ms=context.get_remaining_time_in_millis,
            reinvoke_event=event,
        )
        return {
            "collectionId": collection_id,
            "status": record.get("status"),
            "stepCounts": record.get("step_counts"),
        }

    entity_id = str(event.get("entityId") or "")
    tenant_id = str(event.get("tenantId") or "")
    if not (entity_id and tenant_id):
        raise ValueError("erasure requires entityId and tenantId")
    requested_by = event.get("requestedBy") or {"type": "system", "id": "erasure-worker"}

    record = erase_identity(tenant_id, entity_id, requested_by)
    return {
        "entityId": entity_id,
        "status": record.get("status"),
        "completedSteps": record.get("completed_steps"),
        "stepCounts": record.get("step_counts"),
    }


#: Identities read per page while purging a tenant's faces.
_FACE_PURGE_PAGE = 50


def purge_tenant_faces(tenant_id: str, *, requested_at: str, requested_by: str) -> dict[str, int]:
    """Delete every enrolled face of a tenant (person-faces), then record completion.

    For every identity homed in any of the tenant's indexes: the vectors first, then the
    face rows, the identity's recorded orphan vectors and its crops (the person-erasure
    FACES and CROPS steps), then its home pointer. Then any orphan vector of the tenant
    still recorded. A vector whose row went first would be invisible to the next purge,
    which is why the order is vector, then row. Idempotent: a replay finds nothing left
    and only writes the completion row again. The face-cluster registry goes first
    (person-faces): its open proposals' review items are closed, then its collection
    (deregistered) and every row under ``FACE_REGISTRY_PREFIXES``.
    """
    counts: dict[str, int] = {
        "identities": 0,
        "vectors_deleted": 0,
        "face_rows_deleted": 0,
        "crops_deleted": 0,
    }
    counts.update(face_lifecycle.purge_tenant(tenant_id))
    for collection in _identity.list_collections(tenant_id):
        collection_id = str(collection.get("collection_id") or "")
        if not collection_id:
            continue
        start_key: dict[str, Any] | None = None
        while True:
            members, start_key = _identity.page_profiles_by_collection(
                tenant_id, collection_id, start_key=start_key, limit=_FACE_PURGE_PAGE
            )
            for member in members:
                entity_id = str(member.get("entity_id") or "")
                if not entity_id:
                    continue
                face_ids = [
                    str(row["rekognition_face_id"])
                    for row in _identity.list_faces(tenant_id, entity_id, include_deactivated=True)
                    if row.get("status") == "active" and row.get("rekognition_face_id")
                ]
                counts["vectors_deleted"] += (
                    clients.delete_faces(collection_id, face_ids) if face_ids else 0
                )
                counts["face_rows_deleted"] += _identity.delete_face_rows(tenant_id, entity_id)
                orphans = sorted(
                    (str(row["collection_id"]), str(row["rekognition_face_id"]))
                    for row in _identity.list_orphan_faces(tenant_id, entity_id=entity_id)
                    if row.get("collection_id") and row.get("rekognition_face_id")
                )
                counts["vectors_deleted"] += _erase_orphans(tenant_id, orphans)
                counts["crops_deleted"] += clients.delete_prefix(
                    FACE_CROP_BUCKET,
                    _FACE_CROP_PREFIX.format(tenant_id=tenant_id, entity_id=entity_id),
                )
                _identity.clear_face_profile(tenant_id, entity_id)
                counts["identities"] += 1
            if not start_key:
                break
    remaining = sorted(
        (str(row["collection_id"]), str(row["rekognition_face_id"]))
        for row in _identity.list_orphan_faces(tenant_id)
        if row.get("collection_id") and row.get("rekognition_face_id")
    )
    counts["vectors_deleted"] += _erase_orphans(tenant_id, remaining)
    _identity.put_face_purge_record(
        tenant_id, requested_at=requested_at, requested_by=requested_by, counts=counts
    )
    logger.info("Tenant face purge complete", extra={"tenant_id": tenant_id, **counts})
    _count_metric("TenantFacePurgesCompleted")
    return counts


def _purge_action(action: str, event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Trash purge entry points.

    * ``purge-sweep`` (schedule, only when automatic purge is on): claim due Trash
      entries, then run jobs.
    * ``purge-resume`` (schedule, always on): run due and stalled jobs.
    * ``purge-run``: run one claimed job now (the API's permanent delete).
    * ``empty-trash``: claim Trash up to the previewed cutoff, then run jobs.
    """
    remaining = context.get_remaining_time_in_millis
    result: dict[str, Any] = {"action": action}
    if action == "purge-sweep":
        result["sweep"] = purge_jobs.sweep()
        metrics.add_metric(
            name="TrashOldestOverdueSeconds",
            unit=MetricUnit.Seconds,
            value=result["sweep"]["oldest_overdue_seconds"],
        )
    elif action == "empty-trash":
        result["claims"] = purge_jobs.empty_trash(
            str(event["tenantId"]),
            until=str(event["until"]),
            requested_by=dict(event.get("requestedBy") or {"type": "system"}),
        )
    elif action == "purge-run":
        record = purge_identity(str(event["tenantId"]), str(event["entityId"]))
        return {**result, "status": record.get("status")}
    elif action != "purge-resume":
        raise ValueError(f"unknown purge action {action!r}")
    result["jobs"] = purge_jobs.resume(purge_identity, remaining_ms=remaining)
    metrics.add_metric(
        name="PurgeJobOldestDueSeconds",
        unit=MetricUnit.Seconds,
        value=_identity.oldest_due_purge_age(),
    )
    logger.info("purge action finished", extra=result)
    return result


def _erase_tenant_indexes(detail: dict[str, Any]) -> dict[str, Any]:
    """``TenantDeletionRequested``: every index, then the ack the audit verifier waits for.

    The ack is published only after every index reports complete; a partial run
    raises so EventBridge retries and no ack is sent for work not done. The lifecycle
    projection is flipped to ``deleted`` here too — the provisioning worker also does
    it on ``TenantDeleted``, but that event may never arrive if the cascade fails
    later, and a deleted tenant must not be re-provisioned by the sweep meanwhile.
    """
    tenant_id = str(detail.get("tenant_id") or detail.get("tenantId") or "")
    if not tenant_id:
        raise ValueError("TenantDeletionRequested without a tenant_id")
    if tenant_id == "default":
        # The bootstrap tenant is never cascade-deleted. Refusing here is
        # cheaper than discovering the guard was only in the tenants domain.
        logger.warning("Refusing to erase the default tenant's face indexes")
        return {"tenantId": tenant_id, "status": "refused"}

    _identity.put_tenant_lifecycle(tenant_id, "deleted")
    # Stored voiceprints first: every vector the tenant's voice rows name,
    # the rows, then a walk of the speaker index for any vector still carrying the
    # tenant id. Raises on failure, so EventBridge retries and no ack is sent.
    voice = voice_lifecycle.purge_tenant(_identity, tenant_id)
    # The face-cluster registry (person-faces) before the face indexes: its open
    # proposals close, then its collection (deregistered) and its rows.
    face_registry = face_lifecycle.purge_tenant(tenant_id)
    # The other identity proposals: their review items close before the rows go.
    proposal_outbox.close_all_open(tenant_id, _OTHER_PROPOSAL_PREFIXES, outcome="purged")
    _proposals.delete_prefixes(tenant_id, (*_OTHER_PROPOSAL_PREFIXES, identity_keys.HUMANDECISION))
    records = index_erasure.erase_every_index(
        tenant_id, {"type": "system", "id": "tenant-deletion-cascade"}
    )
    incomplete = [r for r in records if r.get("status") != index_erasure.STATUS_COMPLETED]
    if incomplete:
        raise RuntimeError(
            f"{len(incomplete)} face index erasure(s) for tenant {tenant_id} did not complete"
        )

    totals = {"vectors_deleted": 0, "identities_cleared": 0}
    for record in records:
        for key in totals:
            totals[key] += int((record.get("step_counts") or {}).get(key) or 0)
    tenant_erasure.publish_ack(
        TenantDataErased(
            tenant_id=tenant_id,
            indexes_erased=len(records),
            vectors_deleted=totals["vectors_deleted"],
            identities_cleared=totals["identities_cleared"],
        ),
        publish=publish_event,
    )
    metrics.add_metric(name="TenantFaceIndexesErased", unit=MetricUnit.Count, value=len(records))
    return {
        "tenantId": tenant_id,
        "indexesErased": len(records),
        **totals,
        **voice,
        **face_registry,
    }

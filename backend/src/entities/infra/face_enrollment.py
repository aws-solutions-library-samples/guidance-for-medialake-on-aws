"""Enrolling a bound face cluster's crops in the tenant's default index (person-faces).

A cluster bound through a card + face pair (``card``) or a reviewer (``confirmed``) gets
its best crops (up to 3) indexed into the person's face index, so ``identify`` recognises
the person in later runs. A cluster bound through a voice (``voice``) is never enrolled
here: a reviewer confirms it first (``face.voice_bind``).

The same steps as ``POST /entities/{id}/faces`` (crop check before ``IndexFaces``, the
``FACE#``/``FACEPTR#`` transaction, orphan recording on a failed row write), kept in
``infra`` so the identity review apply worker can enroll too. The home index is the
person's sticky home when it has one, else the tenant's default index (the
default index only, no routing rows).

Before enrolling, the best crop is searched in that index: a match at
:data:`ENROLL_CONFLICT_SIMILARITY` or above to another person enrolls nothing and is
reported as a conflict (the caller raises ``face.bind_conflict``); a match to the same
person adds at most one crop.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore.exceptions import ClientError
from domain.activity import ActivityContext

from shared_utilities.identity_features import (
    ENV_FACES_ENABLED,
    ENV_FACES_ENROLLMENT_ENABLED,
    feature_enabled,
)

from . import face_index_provisioner as provisioner
from . import face_registry_ops as ops
from .face_registry_repository import FaceRegistryRepository
from .identity_repository import IdentityRepository
from .rekognition import NoFaceInCropError, RekognitionClient, TooManyFacesInCropError
from .repositories import EntityRepository

logger = logging.getLogger(__name__)

#: An identify match at or above this to someone else blocks the enrollment (U5's 99).
ENROLL_CONFLICT_SIMILARITY = 99.0

_rekognition = RekognitionClient()
_s3_client: Any = None


def _s3() -> Any:
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


#: A live hour crop's key ends in its frame time (``…/faces/live/{hour}/{track}/{t_ms:08d}.jpg``).
_LIVE_CROP_TIME = re.compile(r"/faces/live/[^/]+/[^/]+/(\d{8})\.jpg$")


def _crop_frame_time_ms(key: str) -> int:
    """The frame time of a live hour crop, from its key; 0 when the key does not carry one."""
    match = _LIVE_CROP_TIME.search(key)
    return int(match.group(1)) if match else 0


def enrollment_enabled() -> bool:
    return feature_enabled(ENV_FACES_ENABLED) and feature_enabled(ENV_FACES_ENROLLMENT_ENABLED)


def _home_collection(identity: IdentityRepository, tenant_id: str, person_id: str) -> str:
    profile = identity.get_face_profile(tenant_id, person_id) or {}
    home = str(profile.get("collection_id") or "")
    if home:
        row = identity.get_collection(tenant_id, home) or {}
        return home if row.get("status") == "active" else ""
    return str(provisioner.ensure_index(tenant_id).get("collection_id") or "")


def enroll_cluster(
    tenant_id: str,
    cluster_id: str,
    person_id: str,
    *,
    source: str,
    scope_asset_id: str,
    authorized_by: dict[str, str],
    attached_by: dict[str, str],
    ctx: ActivityContext,
    repo: FaceRegistryRepository | None = None,
    identity: IdentityRepository | None = None,
    entities: EntityRepository | None = None,
) -> dict[str, Any]:
    """Index the cluster's best crops into the person's face index.

    Returns ``{enrolled, conflict_person_id?, reason?}``. Never raises for a crop or
    index problem: the binding stands, and the enrollment is retried on the next bind.
    """
    if not enrollment_enabled():
        return {"enrolled": 0, "reason": "enrollment_disabled"}
    repo = repo or FaceRegistryRepository()
    identity = identity or IdentityRepository()
    entities = entities or EntityRepository()
    item = entities.get(tenant_id, person_id, with_metadata=False)
    if item is None or str(item.get("lifecycle_state") or "") == "merged":
        return {"enrolled": 0, "reason": "person_gone"}
    crops = ops.best_crop_keys(repo, tenant_id, cluster_id)
    if not crops:
        return {"enrolled": 0, "reason": "no_crops"}
    bucket = ops.derived_bucket()
    collection_id = _home_collection(identity, tenant_id, person_id)
    if not collection_id:
        return {"enrolled": 0, "reason": "home_index_unavailable"}

    try:
        hits = _rekognition.search_face(
            collection_id,
            bucket=bucket,
            key=crops[0],
            max_candidates=5,
            min_similarity=ENROLL_CONFLICT_SIMILARITY,
        )
    except NoFaceInCropError:
        hits = []
    live = identity.registered_faces(tenant_id, [(collection_id, h["face_id"]) for h in hits])
    hits = [h for h in hits if (collection_id, h["face_id"]) in live]
    other = next((h for h in hits if h["entity_id"] != person_id), None)
    if other is not None:
        return {"enrolled": 0, "conflict_person_id": other["entity_id"], "reason": "conflict"}
    budget = 1 if any(h["entity_id"] == person_id for h in hits) else len(crops)

    provenance = {
        "source": source,
        "scopeAssetId": scope_asset_id,
        "globalFaceId": cluster_id,
        "runId": authorized_by.get("run_id", ""),
    }
    record = {**authorized_by, "authorized_at": datetime.now(UTC).isoformat()}
    # Where each crop was cut from, so the stored face links its asset and time even when
    # the caller (a reviewer binding a cluster) has no scope of its own.
    crop_scopes = ops.best_crop_scopes(repo, tenant_id, cluster_id)
    enrolled = 0
    for key in crops[:budget]:
        target = f"tenants/{tenant_id}/faces/{person_id}/registry-{os.path.basename(key)}"
        try:
            _s3().copy_object(
                Bucket=bucket,
                Key=target,
                CopySource={"Bucket": bucket, "Key": key},
                MetadataDirective="REPLACE",
                ContentType="image/jpeg",
                # The durable copy carries no tags. The default (COPY) reads and writes the
                # source's tags, which this role may not do (AccessDenied on every live
                # crop), and would carry the crop's 7-day medialake:retention and
                # medialake:pending expiry onto the registry copy.
                TaggingDirective="REPLACE",
            )
            indexed = _rekognition.index_face(
                collection_id, bucket=bucket, key=target, external_image_id=person_id
            )
        except (NoFaceInCropError, TooManyFacesInCropError, ClientError) as exc:
            stray = getattr(exc, "stray_face_id", "")
            if stray:
                identity.record_orphan_face(
                    tenant_id,
                    collection_id=collection_id,
                    face_id=stray,
                    entity_id=person_id,
                    reason="ambiguous_crop_backstop",
                )
            logger.info("Registry crop not enrolled: %s", exc, extra={"cluster_id": cluster_id})
            continue
        try:
            identity.attach_face(
                tenant_id,
                person_id,
                face_id=indexed.face_id,
                collection_id=collection_id,
                face_model_version=indexed.face_model_version,
                source_asset_id=crop_scopes.get(key) or scope_asset_id,
                source_representation_id="",
                frame_time_ms=_crop_frame_time_ms(key),
                bounding_box=indexed.bounding_box,
                crop_key=target,
                attached_by=attached_by,
                authorized_by=record,
                ctx=ctx,
                provenance=provenance,
            )
        except Exception:  # noqa: BLE001 — the vector is recorded for the sweeper
            logger.exception("Enrollment row not written", extra={"cluster_id": cluster_id})
            identity.record_orphan_face(
                tenant_id,
                collection_id=collection_id,
                face_id=indexed.face_id,
                entity_id=person_id,
                reason="row_write_failed",
            )
            continue
        enrolled += 1
    logger.info(
        "Enrolled a face cluster's crops in the person's face index",
        extra={"tenant_id": tenant_id, "cluster_id": cluster_id, "enrolled": enrolled},
    )
    return {"enrolled": enrolled}


def enroll_bound_cluster(
    tenant_id: str,
    cluster_id: str,
    person_id: str,
    *,
    source: str,
    scope_asset_id: str,
    face: str,
    authorized_by: dict[str, str],
    attached_by: dict[str, str],
    ctx: ActivityContext,
    repo: FaceRegistryRepository | None = None,
) -> dict[str, Any]:
    """Enroll a ``card`` or ``confirmed`` binding once per person.

    The cluster row's ``enrolled_person_id`` makes a repeated bind a no-op. A conflict
    (the best crop already matches someone else at 99 or more) enrolls nothing and raises
    a ``face.bind_conflict`` proposal naming both persons. Returns the enrollment result
    with ``proposal_id`` when one was raised.
    """
    repo = repo or FaceRegistryRepository()
    row = repo.get_cluster(tenant_id, cluster_id) or {}
    if str(row.get("enrolled_person_id") or "") == person_id:
        return {"enrolled": 0, "reason": "already_enrolled"}
    result = enroll_cluster(
        tenant_id,
        cluster_id,
        person_id,
        source=source,
        scope_asset_id=scope_asset_id,
        authorized_by=authorized_by,
        attached_by=attached_by,
        ctx=ctx,
        repo=repo,
    )
    conflict = str(result.get("conflict_person_id") or "")
    if conflict:
        result["proposal_id"] = repo.put_proposal(
            tenant_id,
            kind="bind_conflict",
            a=cluster_id,
            score=ENROLL_CONFLICT_SIMILARITY,
            evidence={
                "scope": scope_asset_id,
                "f": face,
                "personId": person_id,
                "conflictPersonId": conflict,
            },
            subjects=[
                {"role": "a", "cluster_id": cluster_id},
                {"role": "person", "entity_id": person_id},
                {"role": "candidate", "entity_id": conflict},
            ],
            identity=("enroll_conflict", cluster_id, person_id, conflict),
        )
        return result
    if int(result.get("enrolled") or 0) > 0:

        def mark(current: dict[str, Any]) -> dict[str, Any]:
            current["enrolled_person_id"] = person_id
            return current

        repo.update_cluster(tenant_id, cluster_id, mark)
    return result

"""Cluster operations of the face-cluster registry (person-faces).

Shared by the registry routes, the identity review apply worker, the lifecycle and the
sweeper. The orders the design fixes are kept here:

* **vectors first, rows second** on every delete, so a vector is never left with no row
  naming it (a vector with no ``FACEVEC#`` row is an orphan sweeper pass 4 deletes);
* a merge marks the loser ``merging`` before moving anything, so an interrupted merge is
  found and finished; ``FACEVEC#`` rows are re-pointed in pages of 25, replay-safe;
* cluster rows change only through conditional ``revision`` updates.

Registry crops are copied to ``tenants/{t}/face-clusters/{G}/{faceId}.jpg`` in the Derived
bucket (they must outlive run prefixes, because binding a cluster to a person enrolls
them). They are deleted with their vectors.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import boto3
from botocore.exceptions import ClientError
from domain.activity import ActivityContext
from domain.face_registry import (
    CROPS_PER_CONTRIBUTION,
    cap_vectors,
    cluster_id_for,
    identity_conflict,
    survivor,
)

from . import identity_keys as keys
from .entity_writes import activity_item, transact
from .face_registry_repository import FaceRegistryRepository, now_iso
from .rekognition import NoFaceInCropError, RekognitionClient, TooManyFacesInCropError

logger = logging.getLogger(__name__)

_SERVICE = "face-registry"

#: Cluster states a merge or a resolve may still touch.
LIVE_STATUSES = frozenset({"active", "merging"})

_rekognition = RekognitionClient()
_s3_client: Any = None


class FaceMergeRefused(ValueError):
    """A merge a safeguard refuses. ``code`` names the rule for the 409."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def rekognition() -> RekognitionClient:
    return _rekognition


def _s3() -> Any:
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


def derived_bucket() -> str:
    return os.environ.get("DERIVED_BUCKET", "")


def crop_store_key(tenant_id: str, cluster_id: str, face_id: str) -> str:
    """Where a registry crop is kept: under the tenant, keyed by its Rekognition face id."""
    return f"tenants/{tenant_id}/face-clusters/{cluster_id}/{face_id}.jpg"


def crop_in_tenant(tenant_id: str, key: str) -> bool:
    """A crop key the caller may hand the registry: under ``tenants/{tenant}/``, no ``..``."""
    return key.startswith(f"tenants/{tenant_id}/") and ".." not in key


def record_activity(
    tenant_id: str,
    person_id: str,
    kind: str,
    details: dict[str, Any],
    ctx: ActivityContext | None = None,
) -> None:
    """One Activity row on the person. Best effort: a binding is never undone by it."""
    try:
        item, _row = activity_item(
            ctx or ActivityContext.system(_SERVICE), tenant_id, person_id, kind, details=details
        )
        transact([item], f"activity {kind} {person_id}")
    except Exception:  # noqa: BLE001 — the registry change is committed
        logger.warning(
            "Face registry Activity not recorded",
            extra={"kind": kind, "entity_id": person_id},
            exc_info=True,
        )


# ---------------------------------------------------------------- vectors


def index_crops(
    repo: FaceRegistryRepository,
    tenant_id: str,
    collection_id: str,
    *,
    cluster_id: str,
    scope: str,
    assignment_id: str,
    face: str,
    crops: list[dict[str, Any]],
) -> tuple[list[str], list[str]]:
    """Index up to 3 crops into the registry collection; returns ``(face_ids, crop_keys)``.

    Each vector is labelled with the cluster id, its crop is copied to the registry's
    durable key, and its ``FACEVEC#`` row is written. A crop with no face or a second face
    is skipped (a stray vector the backstop reports is deleted at once: this role holds
    ``DeleteFaces`` on the registry collection). A vector whose crop copy fails is deleted.
    """
    bucket = derived_bucket()
    face_ids: list[str] = []
    crop_keys: list[str] = []
    rows: list[dict[str, Any]] = []
    for crop in crops[:CROPS_PER_CONTRIBUTION]:
        key = str(crop.get("key") or "")
        if not key:
            continue
        try:
            indexed = _rekognition.index_cluster_face(
                collection_id, bucket=bucket, key=key, cluster_id=cluster_id
            )
        except (NoFaceInCropError, TooManyFacesInCropError) as exc:
            stray = getattr(exc, "stray_face_id", "")
            if stray:
                _delete_vectors_quietly(collection_id, [stray])
            logger.info("Registry crop skipped: %s", exc, extra={"cluster_id": cluster_id})
            continue
        stored = crop_store_key(tenant_id, cluster_id, indexed.face_id)
        try:
            _s3().copy_object(
                Bucket=bucket,
                Key=stored,
                CopySource={"Bucket": bucket, "Key": key},
                MetadataDirective="REPLACE",
                ContentType="image/jpeg",
                # The durable copy carries no tags. The default (COPY) reads and writes the
                # source's tags, which this role may not do (AccessDenied on every live
                # crop), and would carry the crop's 7-day medialake:retention and
                # medialake:pending expiry onto the registry copy.
                TaggingDirective="REPLACE",
            )
        except ClientError:
            logger.warning(
                "Registry crop not copied; its vector is deleted", extra={"cluster_id": cluster_id}
            )
            _delete_vectors_quietly(collection_id, [indexed.face_id])
            continue
        face_ids.append(indexed.face_id)
        crop_keys.append(stored)
        rows.append(
            repo.vector_item(
                tenant_id,
                face_id=indexed.face_id,
                cluster_id=cluster_id,
                scope=scope,
                assignment_id=assignment_id,
                face=face,
            )
        )
    if rows:
        repo.put_rows(rows)
    return face_ids, crop_keys


def _delete_vectors_quietly(collection_id: str, face_ids: list[str]) -> None:
    try:
        _rekognition.delete_faces(collection_id, face_ids)
    except Exception:  # noqa: BLE001 — sweeper pass 4 deletes what this could not
        logger.warning("Registry vectors not deleted; pass 4 will", exc_info=True)


def delete_vectors(
    repo: FaceRegistryRepository,
    tenant_id: str,
    collection_id: str,
    face_ids: list[str],
    crop_keys: list[str],
    *,
    rekognition_client: Any = None,
) -> int:
    """Vectors first, then their crops, then their ``FACEVEC#`` rows. Returns how many."""
    ids = [f for f in dict.fromkeys(face_ids) if f]
    deleted = 0
    client = rekognition_client or _rekognition
    if ids and collection_id:
        for start in range(0, len(ids), 1000):
            try:
                deleted += len(client.delete_faces(collection_id, ids[start : start + 1000]))
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
                    raise
    bucket = derived_bucket()
    for key in crop_keys:
        if key and bucket:
            try:
                _s3().delete_object(Bucket=bucket, Key=key)
            except ClientError:
                logger.warning("Registry crop not deleted", extra={"key": key})
    repo.delete_rows(tenant_id, [keys.face_vec_sk(f) for f in ids])
    return deleted


# ---------------------------------------------------------------- clusters


def refresh_cluster(
    repo: FaceRegistryRepository,
    tenant_id: str,
    cluster_id: str,
    collection_id: str,
    *,
    new_member: bool = False,
    seen: bool = True,
) -> dict[str, Any] | None:
    """Re-apply the 12-vector cap and update the cluster's counts.

    A contribution beyond the cap loses its vectors, crops and row; its membership and
    pointer rows stay, so deletion still finds the face.
    """
    contributions = repo.contributions(tenant_id, cluster_id)
    kept, dropped = cap_vectors(contributions)
    for row in dropped:
        delete_vectors(
            repo,
            tenant_id,
            collection_id,
            list(row.get("face_ids") or []),
            list(row.get("crop_keys") or []),
        )
        repo.delete_row(tenant_id, row["SK"])

    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        current["vector_count"] = sum(len(r.get("face_ids") or []) for r in kept)
        current["contribution_count"] = len(kept)
        current["screen_ms"] = sum(int(r.get("screen_ms") or 0) for r in kept)
        current["vector_pending"] = False
        if new_member:
            current["member_count"] = int(current.get("member_count") or 0) + 1
        if seen:
            current["last_seen_at"] = now_iso()
        return current

    return repo.update_cluster(tenant_id, cluster_id, mutate)


def cluster_item(
    tenant_id: str, *, cluster_id: str, number: int, evidence_names: list[str]
) -> dict[str, Any]:
    now = now_iso()
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": keys.face_cluster_sk(cluster_id),
        "item_type": "face_cluster",
        "tenant_id": tenant_id,
        "cluster_id": cluster_id,
        "number": int(number),
        "status": "active",
        "evidence_names": sorted(set(evidence_names)),
        "vector_count": 0,
        "contribution_count": 0,
        "member_count": 1,
        "screen_ms": 0,
        "first_seen_at": now,
        "last_seen_at": now,
        "vector_pending": True,
        "revision": 1,
        "created_at": now,
    }


def new_cluster(repo: FaceRegistryRepository, tenant_id: str) -> dict[str, Any]:
    """An empty active cluster row with the next tenant number (split targets)."""
    number = repo.next_number(tenant_id)
    row = cluster_item(
        tenant_id, cluster_id=cluster_id_for(number), number=number, evidence_names=[]
    )
    row.update(member_count=0, vector_pending=False)
    repo.put_row(row)
    repo.add_active(tenant_id, 1)
    return row


def add_evidence_names(
    repo: FaceRegistryRepository, tenant_id: str, cluster_id: str, names: list[str]
) -> None:
    """Fold card names into the cluster (the caller already refused a conflicting one)."""
    wanted = {str(n) for n in names if str(n or "").strip()}
    if not wanted:
        return

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        have = set(current.get("evidence_names") or [])
        if wanted <= have:
            return None
        current["evidence_names"] = sorted(have | wanted)
        return current

    repo.update_cluster(tenant_id, cluster_id, mutate)


def bind_cluster(
    repo: FaceRegistryRepository,
    tenant_id: str,
    cluster_id: str,
    person_id: str | None,
    *,
    via: str,
    ctx: ActivityContext | None = None,
) -> dict[str, Any] | None:
    """Bind a cluster to a person (or unbind with ``None``) and keep ``FACEPERSON#``.

    Re-binding to the same person with a stronger ``via`` (``voice`` → ``confirmed``)
    updates ``bound_via``.
    """
    previous: dict[str, str] = {}

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        old = str(current.get("person_id") or "")
        previous["person"] = old
        if old == (person_id or "") and (not person_id or current.get("bound_via") == via):
            return None
        if person_id:
            current.update(person_id=person_id, bound_via=via, bound_at=now_iso())
        else:
            for field in ("person_id", "bound_via", "bound_at"):
                current.pop(field, None)
        return current

    row = repo.update_cluster(tenant_id, cluster_id, mutate)
    old = previous.get("person", "")
    if old and old != (person_id or ""):
        repo.delete_person(tenant_id, old, cluster_id)
    if person_id and old != person_id:
        repo.put_person(tenant_id, person_id, cluster_id)
        record_activity(
            tenant_id, person_id, "face.bound", {"globalFaceId": cluster_id, "via": via}, ctx
        )
    return row


def _rekey_to(target: str, builder: Any) -> Any:
    def rekey(row: dict[str, Any]) -> dict[str, Any]:
        row["SK"] = builder(
            target,
            str(row["scope_asset_id"]),
            str(row["assignment_id"]),
            str(row["hour_face_id"]),
        )
        row["cluster_id"] = target
        return row

    return rekey


def merge_clusters(
    repo: FaceRegistryRepository,
    tenant_id: str,
    cluster_a: str,
    cluster_b: str,
    collection_id: str,
    *,
    ctx: ActivityContext | None = None,
    check: bool = True,
) -> tuple[str, str]:
    """Fold the newer of two clusters into the older one. Returns ``(survivor, loser)``.

    Refused (:class:`FaceMergeRefused`) when the two were seen in one frame
    (``FACE_COOCCURRED``), kept distinct (``FACE_NOT_SAME``), or are bound to or named as
    different people (``FACE_PEOPLE_DIFFER``).
    """
    rows = repo.get_clusters(tenant_id, [cluster_a, cluster_b])
    a, b = rows.get(cluster_a), rows.get(cluster_b)
    if a is None or b is None or cluster_a == cluster_b:
        raise FaceMergeRefused("FACE_NOT_FOUND", "both face clusters must exist and differ")
    if str(a.get("status")) not in LIVE_STATUSES or str(b.get("status")) not in LIVE_STATUSES:
        raise FaceMergeRefused("FACE_NOT_ACTIVE", "only active face clusters merge")
    if check:
        blocked = repo.blocked(tenant_id, cluster_a, cluster_b)
        if blocked == "cooccurred":
            raise FaceMergeRefused("FACE_COOCCURRED", "the two faces were seen in the same frame")
        if blocked == "not_same":
            raise FaceMergeRefused("FACE_NOT_SAME", "the two faces were kept distinct")
        if identity_conflict(a, b):
            raise FaceMergeRefused(
                "FACE_PEOPLE_DIFFER", "the two faces are bound to or named as different people"
            )
        for person in (str(a.get("person_id") or ""), str(b.get("person_id") or "")):
            if person and (
                person in repo.not_person(tenant_id, cluster_a)
                or person in repo.not_person(tenant_id, cluster_b)
            ):
                raise FaceMergeRefused(
                    "FACE_NOT_PERSON", "a reviewer said one of the faces is not that person"
                )
    keep, gone = survivor(a, b)
    keep_id, gone_id = str(keep["cluster_id"]), str(gone["cluster_id"])

    def mark_merging(current: dict[str, Any]) -> dict[str, Any]:
        current["status"] = "merging"
        current["merging_into"] = keep_id
        return current

    repo.update_cluster(tenant_id, gone_id, mark_merging)
    finish_merge(repo, tenant_id, gone_id, keep_id, collection_id, ctx=ctx)
    return keep_id, gone_id


def finish_merge(
    repo: FaceRegistryRepository,
    tenant_id: str,
    gone_id: str,
    keep_id: str,
    collection_id: str,
    *,
    ctx: ActivityContext | None = None,
) -> None:
    """Carry a ``merging`` loser into its survivor. Idempotent, so the sweeper can resume."""
    contributions = repo.contributions(tenant_id, gone_id)
    face_ids = [f for row in contributions for f in row.get("face_ids") or []]
    repo.repoint_vectors(tenant_id, face_ids, keep_id)
    repo.move_rows(contributions, _rekey_to(keep_id, keys.face_contrib_sk))
    repo.move_rows(repo.members(tenant_id, gone_id), _rekey_to(keep_id, keys.fc_member_sk))
    for person in repo.not_person(tenant_id, gone_id):
        if person:
            repo.put_not_person(tenant_id, keep_id, person, decided_by="carried")
    for link in repo.delete_links(tenant_id, gone_id):
        other = str(link.get("other_cluster_id") or "")
        if not other or other == keep_id:
            continue
        if link.get("item_type") == "face_cooc":
            repo.put_cooc(tenant_id, keep_id, other, scope=str(link.get("scope") or ""))
        else:
            repo.put_notsame(
                tenant_id,
                keep_id,
                other,
                decided_by=str(link.get("decided_by") or _SERVICE),
                reason=str(link.get("reason") or "carried"),
            )
    gone = repo.get_cluster(tenant_id, gone_id) or {}
    gone_person = str(gone.get("person_id") or "")
    gone_names = list(gone.get("evidence_names") or [])
    gone_members = int(gone.get("member_count") or 0)

    def absorb(current: dict[str, Any]) -> dict[str, Any]:
        current["evidence_names"] = sorted(
            set(current.get("evidence_names") or []) | set(gone_names)
        )
        current["member_count"] = int(current.get("member_count") or 0) + gone_members
        if gone.get("first_seen_at") and str(gone["first_seen_at"]) < str(
            current.get("first_seen_at") or "~"
        ):
            current["first_seen_at"] = gone["first_seen_at"]
        if gone_person and not current.get("person_id"):
            current.update(
                person_id=gone_person,
                bound_via=gone.get("bound_via") or "card",
                bound_at=gone.get("bound_at") or now_iso(),
            )
        return current

    keep = repo.update_cluster(tenant_id, keep_id, absorb) or {}
    if gone_person:
        repo.delete_person(tenant_id, gone_person, gone_id)
        if str(keep.get("person_id") or "") == gone_person:
            repo.put_person(tenant_id, gone_person, keep_id)

    def tombstone(current: dict[str, Any]) -> dict[str, Any]:
        for field in ("person_id", "bound_via", "bound_at", "merging_into"):
            current.pop(field, None)
        current.update(
            status="merged",
            merged_into=keep_id,
            evidence_names=[],
            vector_count=0,
            contribution_count=0,
            screen_ms=0,
            vector_pending=False,
        )
        return current

    repo.update_cluster(tenant_id, gone_id, tombstone)
    repo.add_active(tenant_id, -1)
    refresh_cluster(repo, tenant_id, keep_id, collection_id, seen=False)
    person = str(keep.get("person_id") or "")
    if person:
        record_activity(
            tenant_id, person, "face.merged", {"globalFaceId": keep_id, "mergedFrom": gone_id}, ctx
        )
    logger.info(
        "Merged two face clusters",
        extra={"tenant_id": tenant_id, "survivor": keep_id, "loser": gone_id},
    )


def move_face(
    repo: FaceRegistryRepository,
    tenant_id: str,
    member: dict[str, Any],
    from_id: str,
    to_id: str,
) -> None:
    """Move one face's contribution (with its vectors' pointers) and membership."""
    scope, assignment, face = (
        str(member["scope_asset_id"]),
        str(member["assignment_id"]),
        str(member["hour_face_id"]),
    )
    contribution = repo.get_contribution(tenant_id, from_id, scope, assignment, face)
    if contribution is not None:
        repo.repoint_vectors(tenant_id, list(contribution.get("face_ids") or []), to_id)
        repo.move_rows([contribution], _rekey_to(to_id, keys.face_contrib_sk))
    repo.move_rows([member], _rekey_to(to_id, keys.fc_member_sk))
    repo.set_ref(tenant_id, scope, assignment, face, cluster_id=to_id)


def split_members(
    repo: FaceRegistryRepository,
    tenant_id: str,
    cluster_id: str,
    members: list[tuple[str, str, str]],
    collection_id: str,
    *,
    decided_by: str,
    reason: str,
) -> str:
    """Move the named faces of a cluster to a new, unbound cluster joined by ``FACENOTSAME``.

    ``members``: ``(scope asset, assignment, F)``. Raises ``ValueError`` when one is not a
    member, or when the split would leave the cluster with no member.
    """
    rows = {
        (str(r["scope_asset_id"]), str(r["assignment_id"]), str(r["hour_face_id"])): r
        for r in repo.members(tenant_id, cluster_id)
    }
    wanted = list(dict.fromkeys(members))
    missing = [m for m in wanted if m not in rows]
    if missing:
        raise ValueError(f"not members of {cluster_id}: {missing[:3]}")
    if len(wanted) >= len(rows):
        raise ValueError("a split must leave the cluster at least one member")
    target = new_cluster(repo, tenant_id)
    target_id = str(target["cluster_id"])
    for key in wanted:
        move_face(repo, tenant_id, rows[key], cluster_id, target_id)

    def shrink(current: dict[str, Any]) -> dict[str, Any]:
        current["member_count"] = max(0, int(current.get("member_count") or 0) - len(wanted))
        return current

    def grow(current: dict[str, Any]) -> dict[str, Any]:
        current["member_count"] = len(wanted)
        return current

    repo.update_cluster(tenant_id, cluster_id, shrink)
    repo.update_cluster(tenant_id, target_id, grow)
    repo.put_notsame(tenant_id, cluster_id, target_id, decided_by=decided_by, reason=reason)
    refresh_cluster(repo, tenant_id, cluster_id, collection_id, seen=False)
    refresh_cluster(repo, tenant_id, target_id, collection_id, seen=False)
    return target_id


def drop_face(
    repo: FaceRegistryRepository,
    tenant_id: str,
    collection_id: str,
    cluster_id: str,
    scope: str,
    assignment: str,
    face: str,
    *,
    keep_marker: bool,
    source_asset_id: str = "",
) -> None:
    """Remove one face from a cluster: vectors, crops, contribution, membership, pointers."""
    contribution = repo.get_contribution(tenant_id, cluster_id, scope, assignment, face)
    if contribution is not None:
        delete_vectors(
            repo,
            tenant_id,
            collection_id,
            list(contribution.get("face_ids") or []),
            list(contribution.get("crop_keys") or []),
        )
        repo.delete_row(tenant_id, contribution["SK"])
    member = repo.get_member(tenant_id, cluster_id, scope, assignment, face)
    source = source_asset_id or str((member or {}).get("source_asset_id") or "")
    if member is not None:
        repo.delete_row(tenant_id, member["SK"])
    if keep_marker:
        repo.mark_ref_deleted(tenant_id, scope, assignment, face)
    else:
        repo.delete_row(tenant_id, keys.face_hour_ref_sk(scope, assignment, face))
    repo.delete_rows(
        tenant_id,
        [
            keys.face_asset_sk(a, scope, assignment, face)
            for a in dict.fromkeys((scope, source))
            if a
        ],
    )


def delete_cluster(
    repo: FaceRegistryRepository,
    tenant_id: str,
    cluster_id: str,
    collection_id: str,
    *,
    keep_markers: bool,
) -> bool:
    """Delete one cluster: vectors and crops, then its rows, then a ``deleted`` tombstone.

    Each member face's ``FACEHOURREF#`` row becomes a ``{status: deleted}`` marker
    (``keep_markers``) or is deleted. Returns ``False`` when the cluster was already gone.
    """
    row = repo.get_cluster(tenant_id, cluster_id)
    if row is None or str(row.get("status")) == "deleted":
        return False
    for member in repo.members(tenant_id, cluster_id):
        drop_face(
            repo,
            tenant_id,
            collection_id,
            cluster_id,
            str(member["scope_asset_id"]),
            str(member["assignment_id"]),
            str(member["hour_face_id"]),
            keep_marker=keep_markers,
            source_asset_id=str(member.get("source_asset_id") or ""),
        )
    for contribution in repo.contributions(tenant_id, cluster_id):
        delete_vectors(
            repo,
            tenant_id,
            collection_id,
            list(contribution.get("face_ids") or []),
            list(contribution.get("crop_keys") or []),
        )
        repo.delete_row(tenant_id, contribution["SK"])
    if row.get("person_id"):
        repo.delete_person(tenant_id, str(row["person_id"]), cluster_id)
    repo.delete_links(tenant_id, cluster_id)
    was_live = str(row.get("status")) in LIVE_STATUSES

    def tombstone(current: dict[str, Any]) -> dict[str, Any]:
        for field in ("person_id", "bound_via", "bound_at", "merging_into", "merged_into"):
            current.pop(field, None)
        current.update(
            status="deleted",
            evidence_names=[],
            vector_count=0,
            contribution_count=0,
            member_count=0,
            screen_ms=0,
            vector_pending=False,
            voice_bind_evidence={},
        )
        return current

    repo.update_cluster(tenant_id, cluster_id, tombstone)
    if was_live:
        repo.add_active(tenant_id, -1)
    return True


def retire_scope(
    repo: FaceRegistryRepository,
    tenant_id: str,
    scope: str,
    keep_assignment_id: str,
    collection_id: str,
) -> dict[str, int]:
    """Drop a scope's share under every other assignment id. Idempotent.

    For each face of *scope* resolved under an older numbering: its vectors, crops,
    contribution, membership, ref and pointers go; each affected cluster's counts are
    recomputed; an unbound cluster left with no member is deleted. A bound cluster stays,
    except a card-bound one left with no member and no contribution: the re-run's bind step
    binds the person again, so the empty shell is deleted. A cluster bound by a person's
    decision (``confirmed``, ``voice``) stays even when empty (product decision).
    """
    affected: set[str] = set()
    retired = 0
    for ref in repo.refs(tenant_id, scope):
        assignment = str(ref.get("assignment_id") or "")
        if not assignment or assignment == keep_assignment_id:
            continue
        face = str(ref.get("hour_face_id") or "")
        cluster_id = str(ref.get("cluster_id") or "")
        live = ""
        if cluster_id:
            live, row = repo.resolve_chain(tenant_id, cluster_id)
            if row is None:
                live = ""
        if live:
            drop_face(
                repo,
                tenant_id,
                collection_id,
                live,
                scope,
                assignment,
                face,
                keep_marker=False,
                source_asset_id=str(ref.get("source_asset_id") or ""),
            )
            affected.add(live)
        else:
            repo.delete_row(tenant_id, ref["SK"])
        retired += 1
    deleted = 0
    for cluster_id in sorted(affected):
        row = repo.get_cluster(tenant_id, cluster_id) or {}
        remaining = repo.members(tenant_id, cluster_id)
        empty_card_bound = (
            not remaining
            and row.get("bound_via") == "card"
            and not repo.contributions(tenant_id, cluster_id)
        )
        if not remaining and (not row.get("person_id") or empty_card_bound):
            if delete_cluster(repo, tenant_id, cluster_id, collection_id, keep_markers=False):
                deleted += 1
            continue

        def recount(current: dict[str, Any], _n: int = len(remaining)) -> dict[str, Any]:
            current["member_count"] = _n
            return current

        repo.update_cluster(tenant_id, cluster_id, recount)
        refresh_cluster(repo, tenant_id, cluster_id, collection_id, seen=False)
    return {"retired_contributions": retired, "deleted_clusters": deleted}


def best_crop_scopes(
    repo: FaceRegistryRepository, tenant_id: str, cluster_id: str
) -> dict[str, str]:
    """Each of the cluster's stored crop keys -> the asset (hour or VoD asset) it was cut from.

    The enrollment row records where its crop came from, so the person page can link the
    asset; a reviewer's enrollment has no scope of its own and would otherwise say nothing.
    """
    out: dict[str, str] = {}
    for row in repo.contributions(tenant_id, cluster_id):
        scope = str(row.get("scope_asset_id") or "")
        for key in row.get("crop_keys") or []:
            if key and scope:
                out.setdefault(str(key), scope)
    return out


def best_crop_keys(repo: FaceRegistryRepository, tenant_id: str, cluster_id: str) -> list[str]:
    """The cluster's stored crops, newest contribution first (up to 3)."""
    contributions = sorted(
        repo.contributions(tenant_id, cluster_id),
        key=lambda r: str(r.get("seen_at") or ""),
        reverse=True,
    )
    keys_out: list[str] = []
    for row in contributions:
        for key in row.get("crop_keys") or []:
            if key and key not in keys_out:
                keys_out.append(str(key))
            if len(keys_out) >= CROPS_PER_CONTRIBUTION:
                return keys_out
    return keys_out

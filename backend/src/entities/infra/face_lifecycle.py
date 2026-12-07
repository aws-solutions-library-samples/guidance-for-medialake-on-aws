"""The face-cluster registry's lifecycle (person-faces).

| Event | What happens here |
|---|---|
| ``EntityMerged`` | :func:`rebind_person_clusters`: the loser's clusters bound to the survivor |
| person purge / erasure | :func:`delete_person_clusters`, keeping ``{status: deleted}`` ref markers |
| "Remove face data" | :func:`remove_face_data`: enrolled faces deactivated, bound clusters deleted |
| switch leaves ``persistent`` | :func:`purge_tenant`: proposals closed, collection, rows |
| ``AssetPermanentlyDeleted`` | :func:`purge_asset`: the asset's faces and human decisions |
| sweeper pass 7 | :func:`sweep_registry`: retention, interrupted merges, chains, pending rows |
| sweeper pass 7 | :func:`sweep_human_decisions`: ``HUMANDECISION#`` rows under assignments that are gone |
| sweeper pass 4 | :func:`reconcile_orphans`: registry vectors with no ``FACEVEC#`` row |

Vectors go first and rows second on every path.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from domain.activity import ActivityContext
from domain.face_registry import UNBOUND_RETENTION_DAYS_DEFAULT, VECTOR_CAP

from . import face_cluster_provisioner as provisioner
from . import face_registry_ops as ops
from . import identity_keys as keys
from . import proposal_outbox
from .face_registry_repository import FaceRegistryRepository

logger = logging.getLogger(__name__)

#: A cluster still ``vector_pending`` this long after its last update is repaired.
_PENDING_REPAIR_SECONDS = 900
#: A human decision under an assignment with no rows left is kept this long.
HUMAN_DECISION_RETENTION_DAYS = 30
#: How long a registry vector may sit with no ``FACEVEC#`` row before pass 4 deletes it
#: (the resolve writes the row right after IndexFaces).
ORPHAN_GRACE_SECONDS = 3600
#: Registry orphans deleted per tenant per run.
MAX_ORPHAN_DELETIONS = 1000

_repo: FaceRegistryRepository | None = None


def _registry() -> FaceRegistryRepository:
    global _repo  # noqa: PLW0603
    if _repo is None:
        _repo = FaceRegistryRepository()
    return _repo


def _collection(tenant_id: str) -> str:
    return provisioner.active_collection(tenant_id)


def person_face_assets(tenant_id: str, person_id: str) -> set[str]:
    """Scope and source assets of every face in the person's bound clusters."""
    repo = _registry()
    assets: set[str] = set()
    for cluster_id in repo.person_clusters(tenant_id, person_id):
        for member in repo.members(tenant_id, cluster_id):
            assets.add(str(member.get("scope_asset_id") or ""))
            assets.add(str(member.get("source_asset_id") or ""))
    assets.discard("")
    return assets


def delete_person_clusters(tenant_id: str, person_id: str) -> int:
    """Delete every cluster bound to the person, keeping ref markers (labels say deleted)."""
    repo = _registry()
    collection = _collection(tenant_id)
    deleted = 0
    for cluster_id in repo.person_clusters(tenant_id, person_id):
        if ops.delete_cluster(repo, tenant_id, cluster_id, collection, keep_markers=True):
            deleted += 1
        else:
            repo.delete_person(tenant_id, person_id, cluster_id)
    return deleted


def remove_face_data(
    identity: Any, tenant_id: str, person_id: str, ctx: ActivityContext | None = None
) -> dict[str, int]:
    """A person's "Remove face data" (``DELETE /entities/{id}/evidence/face``).

    Every active enrolled face is deactivated (its pointer goes at once, so ``identify``
    stops returning it, and its vector is recorded as an orphan the sweeper deletes; the
    API role holds no ``DeleteFaces`` on face indexes), then every cluster bound to the
    person is deleted from the registry. The person stays.
    """
    base = ctx or ActivityContext.system("face-registry")
    faces = [
        row
        for row in identity.list_faces(tenant_id, person_id)
        if row.get("status") == "active" and row.get("rekognition_face_id")
    ]
    deactivated = 0
    for index, row in enumerate(faces):
        if identity.deactivate_face(
            tenant_id, person_id, str(row["rekognition_face_id"]), ctx=base.child(index)
        ):
            deactivated += 1
    clusters = delete_person_clusters(tenant_id, person_id)
    logger.info(
        "Removed a person's face data",
        extra={"entity_id": person_id, "faces_deactivated": deactivated, "clusters": clusters},
    )
    return {"faces_deactivated": deactivated, "face_clusters_deleted": clusters}


def rebind_person_clusters(tenant_id: str, loser_id: str, survivor_id: str) -> int:
    """``EntityMerged``: the loser's clusters are bound to the survivor.

    When both persons had clusters they stay separate, and one ``same_face`` proposal asks a
    reviewer whether they are one face.
    """
    repo = _registry()
    theirs = repo.person_clusters(tenant_id, loser_id)
    if not theirs:
        return 0
    ours = repo.person_clusters(tenant_id, survivor_id)
    for cluster_id in theirs:
        row = repo.get_cluster(tenant_id, cluster_id) or {}
        ops.bind_cluster(
            repo, tenant_id, cluster_id, survivor_id, via=str(row.get("bound_via") or "confirmed")
        )
    if ours:
        repo.put_proposal(tenant_id, kind="same_face", a=ours[0], b=theirs[0])
    return len(theirs)


def purge_tenant(tenant_id: str, rekognition: Any = None) -> dict[str, int]:
    """The face switch left ``persistent`` (or tenant erasure): nothing may be kept.

    Open face proposals are closed (``purged``) BEFORE their rows go; a failed publish
    raises so the purge's retry runs again with the rows still there. Then the registry
    collection (and its runtime-registry row), then every row under
    ``FACE_REGISTRY_PREFIXES``, the face proposals and the face human decisions' crops
    directory. ``FACESETTINGS#`` is never touched.
    """
    repo = _registry()
    proposal_outbox.close_all_open(tenant_id, (keys.FACEPROPOSAL,), outcome="purged")
    crops = 0
    bucket = ops.derived_bucket()
    if bucket:
        crops = _delete_prefix(bucket, f"tenants/{tenant_id}/face-clusters/")
    collection_existed = provisioner.delete_collection(tenant_id, rekognition)
    rows = repo.delete_prefixes(tenant_id, (*keys.FACE_REGISTRY_PREFIXES, keys.FACEPROPOSAL))
    logger.info(
        "Purged a tenant's face-cluster registry",
        extra={"tenant_id": tenant_id, "rows": rows, "crops": crops},
    )
    return {
        "face_registry_rows_deleted": rows,
        "face_registry_crops_deleted": crops,
        "face_registry_collection_deleted": int(bool(collection_existed)),
    }


def _delete_prefix(bucket: str, prefix: str) -> int:
    s3 = ops._s3()  # noqa: SLF001 - the same client the registry writes with
    deleted = 0
    token: str | None = None
    while True:
        kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kwargs["ContinuationToken"] = token
        page = s3.list_objects_v2(**kwargs)
        objects = [{"Key": o["Key"]} for o in page.get("Contents") or []]
        for start in range(0, len(objects), 1000):
            s3.delete_objects(Bucket=bucket, Delete={"Objects": objects[start : start + 1000]})
            deleted += len(objects[start : start + 1000])
        if not page.get("IsTruncated"):
            return deleted
        token = page.get("NextContinuationToken")


def purge_asset(tenant_id: str, asset_id: str) -> dict[str, int]:
    """``AssetPermanentlyDeleted``: the asset's faces leave the registry.

    Their vectors, crops and rows go; a cluster left with no member is deleted; the
    scope's ``HUMANDECISION#{asset}#`` rows are deleted. Moving to the trash does nothing.
    """
    repo = _registry()
    collection = _collection(tenant_id)
    affected: set[str] = set()
    faces = 0
    for pointer in repo.asset_pointers(tenant_id, asset_id):
        scope, assignment, face = (
            str(pointer["scope_asset_id"]),
            str(pointer["assignment_id"]),
            str(pointer["hour_face_id"]),
        )
        ref = repo.get_ref(tenant_id, scope, assignment, face) or {}
        source = str(ref.get("source_asset_id") or pointer.get("source_asset_id") or "")
        if ref.get("cluster_id"):
            live, row = repo.resolve_chain(tenant_id, str(ref["cluster_id"]))
            if row is not None:
                ops.drop_face(
                    repo,
                    tenant_id,
                    collection,
                    live,
                    scope,
                    assignment,
                    face,
                    keep_marker=False,
                    source_asset_id=source,
                )
                affected.add(live)
        repo.delete_row(tenant_id, keys.face_hour_ref_sk(scope, assignment, face))
        repo.delete_rows(
            tenant_id,
            [
                keys.face_asset_sk(a, scope, assignment, face)
                for a in dict.fromkeys((scope, source, asset_id))
                if a
            ],
        )
        faces += 1
    emptied = 0
    for cluster_id in sorted(affected):
        members = repo.members(tenant_id, cluster_id)
        if not members:
            if ops.delete_cluster(repo, tenant_id, cluster_id, collection, keep_markers=False):
                emptied += 1
            continue

        def recount(current: dict[str, Any], _n: int = len(members)) -> dict[str, Any]:
            current["member_count"] = _n
            return current

        repo.update_cluster(tenant_id, cluster_id, recount)
        ops.refresh_cluster(repo, tenant_id, cluster_id, collection, seen=False)
    decisions = [
        row["SK"]
        for row in repo._query(  # noqa: SLF001 - the registry's own paged query
            tenant_id, keys.human_decision_scope_prefix(asset_id), ProjectionExpression="SK"
        )
    ]
    repo.delete_rows(tenant_id, decisions)
    return {
        "face_scope_faces_purged": faces,
        "face_clusters_updated": len(affected) - emptied,
        "face_clusters_deleted": emptied,
        "human_decisions_deleted": len(decisions),
    }


def _older_than(value: Any, cutoff: datetime) -> bool:
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment < cutoff


def sweep_registry(
    tenant_id: str, *, unbound_days: int | None, bound_days: int | None, now: datetime
) -> dict[str, int]:
    """Sweeper pass 7 for one tenant's registry.

    Unbound clusters not seen for ``unbound_days`` (default 30) are deleted; bound clusters
    whose binding is older than ``bound_days`` (the tenant's ``faceRetentionDays``, when
    set) are deleted keeping markers; over-cap vectors are dropped; clusters left
    ``vector_pending`` are recounted; interrupted merges are finished; long tombstone
    chains are compressed.
    """
    repo = _registry()
    collection = _collection(tenant_id)
    unbound_cutoff = now - timedelta(days=unbound_days or UNBOUND_RETENTION_DAYS_DEFAULT)
    bound_cutoff = now - timedelta(days=bound_days) if bound_days else None
    pending_cutoff = now - timedelta(seconds=_PENDING_REPAIR_SECONDS)
    counts = {
        "unbound_deleted": 0,
        "bound_deleted": 0,
        "repaired": 0,
        "merges_finished": 0,
        "chains_compressed": 0,
        "capped": 0,
    }
    rows = {str(r["cluster_id"]): r for r in repo.clusters(tenant_id)}
    for cluster_id, row in sorted(rows.items()):
        status = str(row.get("status") or "")
        if status == "merging" and row.get("merging_into"):
            ops.finish_merge(repo, tenant_id, cluster_id, str(row["merging_into"]), collection)
            counts["merges_finished"] += 1
            continue
        if status == "merged":
            target = str(row.get("merged_into") or "")
            if target and str((rows.get(target) or {}).get("status")) == "merged":
                final, final_row = repo.resolve_chain(tenant_id, target)
                if final_row is not None and final != target:

                    def point(current: dict[str, Any], _to: str = final) -> dict[str, Any]:
                        current["merged_into"] = _to
                        return current

                    repo.update_cluster(tenant_id, cluster_id, point)
                    counts["chains_compressed"] += 1
            continue
        if status != "active":
            continue
        person = str(row.get("person_id") or "")
        if not person and _older_than(row.get("last_seen_at"), unbound_cutoff):
            if ops.delete_cluster(repo, tenant_id, cluster_id, collection, keep_markers=False):
                counts["unbound_deleted"] += 1
            continue
        if person and bound_cutoff is not None and _older_than(row.get("bound_at"), bound_cutoff):
            if ops.delete_cluster(repo, tenant_id, cluster_id, collection, keep_markers=True):
                counts["bound_deleted"] += 1
            continue
        stale = row.get("vector_pending") and _older_than(row.get("updated_at"), pending_cutoff)
        if stale or int(row.get("vector_count") or 0) > VECTOR_CAP:
            ops.refresh_cluster(repo, tenant_id, cluster_id, collection, seen=False)
            counts["repaired" if stale else "capped"] += 1
    return counts


def _assignment_live(
    repo: FaceRegistryRepository, tenant_id: str, scope: str, assignment: str, subject: str
) -> bool:
    """Whether a decision's assignment still numbers something the decision point reads.

    An ``F`` subject or a live hour ``S`` subject is live while a ``FACEHOURREF#`` or
    ``VOICEHOUR#`` row exists under its assignment id. A VoD speaker subject is
    keyed by the speaker assignment ``sha256(assetId:diarizationVersion)``, which has no
    rows of its own: it stays live while the asset (a scope with no ``VOICEHOUR#`` rows)
    still has face rows, and goes with them or with the asset purge.
    """
    if repo.has_prefix(tenant_id, f"{keys.face_hour_ref_prefix(scope)}{assignment}#"):
        return True
    if repo.has_prefix(tenant_id, f"{keys.voice_hour_prefix(scope)}{assignment}#"):
        return True
    if subject.startswith("S") and not repo.has_prefix(tenant_id, keys.voice_hour_prefix(scope)):
        return repo.has_prefix(tenant_id, keys.face_hour_ref_prefix(scope))
    return False


def sweep_human_decisions(tenant_id: str, *, now: datetime) -> dict[str, int]:
    """Sweeper pass 7: delete ``HUMANDECISION#`` rows whose assignment is gone.

    A re-run mints a new assignment id, so a decision under an older one is never read
    again. A row older than :data:`HUMAN_DECISION_RETENTION_DAYS` whose assignment has no
    ``FACEHOURREF#`` or ``VOICEHOUR#`` row left is deleted; a younger one is kept, so a
    run that is still writing its rows never loses a decision.
    """
    repo = _registry()
    cutoff = now - timedelta(days=HUMAN_DECISION_RETENTION_DAYS)
    live: dict[tuple[str, str, bool], bool] = {}
    expired: list[str] = []
    for row in repo._query(  # noqa: SLF001 - the registry's own paged query
        tenant_id,
        keys.HUMANDECISION,
        ProjectionExpression="SK, #scope, assignment_id, subject, decided_at",
        ExpressionAttributeNames={"#scope": "scope"},
    ):
        if not _older_than(row.get("decided_at"), cutoff):
            continue
        scope = str(row.get("scope") or "")
        assignment = str(row.get("assignment_id") or "")
        subject = str(row.get("subject") or "")
        if not scope or not assignment:
            continue
        key = (scope, assignment, subject.startswith("S"))
        if key not in live:
            live[key] = _assignment_live(repo, tenant_id, scope, assignment, subject)
        if not live[key]:
            expired.append(str(row["SK"]))
    repo.delete_rows(tenant_id, expired)
    return {"human_decisions_expired": len(expired)}


def reconcile_orphans(
    tenant_id: str, *, now_epoch: float, rekognition: Any = None, grace_seconds: float | None = None
) -> dict[str, int]:
    """Sweeper pass 4 for the registry collection: a vector with no ``FACEVEC#`` row.

    First sighting records it (``ORPHANFACE#``, the tenant indexes' record) with the
    registry collection id; a later run past the grace period deletes it if it is still
    unowned. The registry writes the row right after ``IndexFaces``, so the grace is short.
    """
    from .identity_repository import IdentityRepository  # noqa: PLC0415

    counts = {
        "registry_vectors_scanned": 0,
        "registry_orphans_recorded": 0,
        "registry_orphans_deleted": 0,
    }
    collection = _collection(tenant_id)
    if not collection:
        return counts
    client = rekognition or ops.rekognition()
    repo = _registry()
    identity = IdentityRepository()
    owned = repo.all_vectors(tenant_id)
    recorded = {
        str(row.get("rekognition_face_id") or ""): row
        for row in identity.list_orphan_faces(tenant_id)
        if str(row.get("collection_id") or "") == collection
    }
    grace = ORPHAN_GRACE_SECONDS if grace_seconds is None else max(0.0, grace_seconds)
    doomed: list[str] = []
    seen: set[str] = set()
    for face in client.list_collection_faces(collection):
        counts["registry_vectors_scanned"] += 1
        face_id = face["face_id"]
        if face_id in owned:
            continue
        seen.add(face_id)
        record = recorded.get(face_id)
        if record is None:
            if identity.record_orphan_face(
                tenant_id,
                collection_id=collection,
                face_id=face_id,
                entity_id=face.get("external_image_id") or "",
                reason="registry_sweep_found",
                first_seen_epoch=now_epoch,
            ):
                counts["registry_orphans_recorded"] += 1
            continue
        age = now_epoch - float(record.get("first_seen_epoch") or now_epoch)
        if age >= grace and len(doomed) < MAX_ORPHAN_DELETIONS:
            doomed.append(face_id)
    fresh = repo.all_vectors(tenant_id) if doomed else owned
    doomed = [f for f in doomed if f not in fresh]
    if doomed:
        counts["registry_orphans_deleted"] = len(client.delete_faces(collection, doomed))
    for face_id in list(recorded):
        if face_id in doomed or face_id in fresh or face_id not in seen:
            identity.delete_orphan_face(tenant_id, collection, face_id)
    return counts

"""The voice evidence lifecycle — rows and vectors together.

Every operation deletes the VECTORS first and the ROWS second. A row whose vector is
gone is harmless (a later pass finds nothing to delete); a vector whose row is gone is
invisible to every later deletion, because each one starts from the rows. That is the
same order the face erasure uses, for the same reason.

* ``detach`` (a user's "Remove voice data", the 20-per-person cap, retention): the
  vector is deleted and the binding is DEACTIVATED, so the record of what was bound,
  by whom and when survives while nothing can match it.
* ``erase_entity`` (``EntityDeleted``, identity erasure): vectors deleted, rows
  deleted.
* ``repoint_on_merge`` (``EntityMerged``): the loser's bindings move to the survivor
  with their reverse pointers; the vectors hold no person id and do not change. The
  cap is then re-applied on the survivor.
* ``purge_tenant`` (tenant erasure, and the switch leaving ``persistent``): every
  voice row's vector, then the rows, then a completeness pass over the speaker index
  for any vector still carrying the tenant id (one written by a run that crashed
  before it attached it).

**The voice registry** follows the same paths. A person's delete, erasure
and "Remove voice data" delete every cluster bound to them, keeping each member hour
speaker as a ``{status: deleted}`` marker so the labels read can say so; a person merge
re-binds the loser's clusters to the survivor; the tenant purge deletes every registry
row (never ``VOICESETTINGS#``) after the cluster vectors; an asset's permanent deletion
drops its hour speakers' contributions; and the sweeper's pass 6 applies retention and
finishes interrupted work.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger
from domain.activity import ActivityContext
from domain.voice_evidence import VOICEPRINT_CAP, expired_rows, over_cap_rows
from domain.voice_registry import CONTRIB_CAP, UNBOUND_RETENTION_DAYS_DEFAULT

from . import identity_keys as keys
from . import proposal_outbox, voice_cluster_vectors, voice_vectors
from . import voice_registry_ops as ops
from .voice_registry_repository import VoiceRegistryRepository

logger = Logger(child=True)

VOICE = "voice"
#: The service a worker-initiated detach is recorded as (Activity actor).
_SERVICE = "voice-lifecycle"


def detach(
    identity: Any,
    tenant_id: str,
    entity_id: str,
    rows: list[dict[str, Any]],
    ctx: ActivityContext | None = None,
) -> int:
    """Delete the rows' vectors, then deactivate the still-active bindings.

    Each deactivation records ``evidence.removed`` Activity under ``ctx`` (the
    request's, or this worker's own when omitted), one sub-operation per binding.
    """
    active = [r for r in rows if r.get("status") == "active" and r.get("modality") == VOICE]
    if not active:
        return 0
    voice_vectors.delete_keys(voice_vectors.pointers_of(active))
    base = ctx or ActivityContext.system(_SERVICE)
    for index, row in enumerate(active):
        identity.deactivate_evidence(
            tenant_id, entity_id, VOICE, str(row["evidence_key"]), ctx=base.child(index)
        )
    return len(active)


def detach_all(
    identity: Any, tenant_id: str, entity_id: str, ctx: ActivityContext | None = None
) -> int:
    """A person's "Remove voice data": every active voice binding, vector first.

    Also deletes every voice cluster bound to the person, so their voice
    is recognised nowhere until a name card identifies them again.
    """
    detached = detach(
        identity,
        tenant_id,
        entity_id,
        identity.list_evidence(tenant_id, entity_id, modality=VOICE),
        ctx,
    )
    clusters = delete_person_clusters(tenant_id, entity_id)
    if clusters:
        logger.info(
            "Deleted a person's voice clusters",
            extra={"entity_id": entity_id, "voice_clusters_deleted": clusters},
        )
    return detached


def enforce_cap(
    identity: Any,
    tenant_id: str,
    entity_id: str,
    cap: int = VOICEPRINT_CAP,
    ctx: ActivityContext | None = None,
) -> int:
    """Detach the oldest voice bindings beyond ``cap``. Returns how many."""
    rows = identity.list_evidence(tenant_id, entity_id, modality=VOICE)
    over = over_cap_rows(rows, cap)
    if over:
        logger.info(
            "Voiceprint cap reached; detaching the oldest bindings",
            extra={"entity_id": entity_id, "detached": len(over), "cap": cap},
        )
    return detach(identity, tenant_id, entity_id, over, ctx)


def repoint_on_merge(
    identity: Any, tenant_id: str, loser_id: str, survivor_id: str
) -> dict[str, int]:
    """Move the loser's voice bindings to the survivor, then re-apply the cap there."""
    rows = [
        r
        for r in identity.list_evidence(
            tenant_id, loser_id, modality=VOICE, include_deactivated=True
        )
        if r.get("status") == "active"
    ]
    for row in rows:
        identity.repoint_evidence(tenant_id, row, survivor_id=survivor_id)
    capped = enforce_cap(identity, tenant_id, survivor_id) if rows else 0
    rebound = rebind_person_clusters(tenant_id, loser_id, survivor_id)
    return {"voice_repointed": len(rows), "voice_capped": capped, "voice_clusters_rebound": rebound}


def erase_entity(
    identity: Any, tenant_id: str, entity_id: str, *, include_clusters: bool = True
) -> dict[str, int]:
    """Delete every voice vector the identity's rows name, then the rows.

    ``include_clusters`` also deletes the person's voice clusters. The
    erasure saga passes ``False`` and deletes them after its LANES step instead, because
    the clusters are how it finds live hours the rollup ledger does not list, and a
    resumed saga re-derives its plan from what is still there.
    """
    rows = identity.list_evidence(tenant_id, entity_id, modality=VOICE, include_deactivated=True)
    deleted = voice_vectors.delete_keys(voice_vectors.pointers_of(rows))
    for row in rows:
        identity.delete_evidence_row(tenant_id, row)
    clusters = delete_person_clusters(tenant_id, entity_id) if include_clusters else 0
    return {
        "voice_vectors_deleted": deleted,
        "voice_rows_deleted": len(rows),
        "voice_clusters_deleted": clusters,
    }


def purge_tenant(identity: Any, tenant_id: str) -> dict[str, int]:
    """Delete every voice vector and voice row of the tenant, then sweep the index."""
    rows = identity.list_tenant_evidence(tenant_id, VOICE)
    by_rows = voice_vectors.delete_keys(voice_vectors.pointers_of(rows))
    for row in rows:
        identity.delete_evidence_row(tenant_id, row)
    leftovers = voice_vectors.delete_tenant_vectors(tenant_id)
    # The registry: its vectors first, then exactly its prefixes. Never
    # VOICESETTINGS#: the purge runs right after the new switch was stored, and deleting
    # it would turn hour_only into an unset row that reads as off.
    cluster_vectors = voice_cluster_vectors.delete_tenant_vectors(tenant_id)
    # person-faces the open voice proposals' review items are closed BEFORE their
    # rows go, so no item is left pointing at a proposal that no longer exists. Raises
    # when a publish fails, so the purge's retry runs again with the rows still there.
    _close_open_proposals(tenant_id)
    registry_rows = _registry().delete_prefixes(tenant_id, keys.VOICE_REGISTRY_PREFIXES)
    logger.info(
        "Purged a tenant's voiceprints",
        extra={
            "tenant_id": tenant_id,
            "voice_rows_deleted": len(rows),
            "voice_vectors_deleted": by_rows,
            "voice_vectors_unbound_deleted": leftovers,
            "voice_cluster_vectors_deleted": cluster_vectors,
            "voice_registry_rows_deleted": registry_rows,
        },
    )
    return {
        "voice_rows_deleted": len(rows),
        "voice_vectors_deleted": by_rows,
        "voice_vectors_unbound_deleted": leftovers,
        "voice_cluster_vectors_deleted": cluster_vectors,
        "voice_registry_rows_deleted": registry_rows,
    }


def _close_open_proposals(tenant_id: str) -> int:
    """Publish ``IdentityProposalClosed`` (``purged``) for every open voice proposal.

    Raises :class:`proposal_outbox.ProposalPublishError` when any publish fails, before
    anything is deleted, so the purge's retry runs again with the rows still there.
    """
    rows = _registry().list_proposals(tenant_id) or []
    failed = sum(
        0 if proposal_outbox.publish_closed(tenant_id, row, "purged", decided_by="system") else 1
        for row in rows
    )
    if failed:
        raise proposal_outbox.ProposalPublishError(
            f"{failed} voice proposal close event(s) for tenant {tenant_id} were not published"
        )
    return len(rows)


def sweep_retention(identity: Any, tenant_id: str, *, retention_days: int, now: datetime) -> int:
    """Detach every voice binding older than the tenant's retention. Returns how many."""
    expired = expired_rows(
        identity.list_tenant_evidence(tenant_id, VOICE), retention_days=retention_days, now=now
    )
    by_entity: dict[str, list[dict[str, Any]]] = {}
    for row in expired:
        by_entity.setdefault(str(row.get("entity_id") or ""), []).append(row)
    detached = 0
    for entity_id, rows in by_entity.items():
        if entity_id:
            detached += detach(identity, tenant_id, entity_id, rows)
    return detached


# ---------------------------------------------------------------- the voice registry

_registry_repo: VoiceRegistryRepository | None = None

#: A cluster whose vector has been pending this long is repaired by the sweeper.
_PENDING_REPAIR_SECONDS = 600


def _registry() -> VoiceRegistryRepository:
    global _registry_repo  # noqa: PLW0603
    if _registry_repo is None:
        _registry_repo = VoiceRegistryRepository()
    return _registry_repo


def delete_cluster(tenant_id: str, cluster_id: str, *, keep_markers: bool) -> bool:
    """Delete one cluster: its vector, then its rows, then a ``deleted`` tombstone.

    Each member hour speaker's ``VOICEHOUR#`` row becomes a marker (``keep_markers``:
    windows dropped, ``status: deleted``) or is deleted; its asset pointers are deleted.
    Returns ``False`` when the cluster was already gone.
    """
    repo = _registry()
    row = repo.get_cluster(tenant_id, cluster_id)
    if row is None or str(row.get("status")) == "deleted":
        return False
    voice_cluster_vectors.delete_clusters(tenant_id, [cluster_id])
    members = repo.members(tenant_id, cluster_id)
    for contribution in repo.contributions(tenant_id, cluster_id):
        repo.delete_row(tenant_id, contribution["SK"])
    if row.get("person_id"):
        repo.delete_person(tenant_id, str(row["person_id"]), cluster_id)
    repo.delete_links(tenant_id, cluster_id)
    for member in members:
        hour, assignment, speaker = (
            str(member["hour_asset_id"]),
            str(member["assignment_id"]),
            str(member["hour_speaker_id"]),
        )
        if keep_markers:
            repo.mark_hour_deleted(tenant_id, hour, assignment, speaker)
        else:
            repo.delete_hour_row(tenant_id, hour, assignment, speaker)
        for asset_id in dict.fromkeys(
            a for a in (hour, str(member.get("source_asset_id") or "")) if a
        ):
            repo.delete_row(tenant_id, keys.voice_asset_sk(asset_id, hour, assignment, speaker))
        repo.delete_row(tenant_id, member["SK"])
    was_live = str(row.get("status")) in ops.LIVE_STATUSES

    def tombstone(current: dict[str, Any]) -> dict[str, Any]:
        for field in ("person_id", "bound_via", "bound_at", "merging_into", "merged_into"):
            current.pop(field, None)
        current.update(
            status="deleted",
            evidence_names=[],
            sentences=0,
            speech_ms=0,
            contribution_count=0,
            member_count=0,
            vector_pending=False,
        )
        return current

    repo.update_cluster(tenant_id, cluster_id, tombstone)
    if was_live:
        repo.add_active(tenant_id, -1)
    return True


def person_voice_assets(tenant_id: str, person_id: str) -> set[str]:
    """Hour and source assets of every hour speaker in the person's bound clusters."""
    repo = _registry()
    assets: set[str] = set()
    for cluster_id in repo.person_clusters(tenant_id, person_id):
        for member in repo.members(tenant_id, cluster_id):
            assets.add(str(member.get("hour_asset_id") or ""))
            assets.add(str(member.get("source_asset_id") or ""))
    assets.discard("")
    return assets


def delete_person_clusters(tenant_id: str, person_id: str) -> int:
    """Delete every cluster bound to the person, keeping hour-speaker markers."""
    deleted = 0
    for cluster_id in _registry().person_clusters(tenant_id, person_id):
        if delete_cluster(tenant_id, cluster_id, keep_markers=True):
            deleted += 1
        else:
            _registry().delete_person(tenant_id, person_id, cluster_id)
    return deleted


def rebind_person_clusters(tenant_id: str, loser_id: str, survivor_id: str) -> int:
    """``EntityMerged``: the loser's clusters are bound to the survivor.

    When both persons had clusters they stay separate (a merged person may keep two voice
    models), and one ``same_voice`` proposal asks a reviewer whether they are one voice.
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
        repo.put_proposal(tenant_id, kind="same_voice", a=ours[0], b=theirs[0])
    return len(theirs)


def purge_asset(tenant_id: str, asset_id: str) -> dict[str, int]:
    """``AssetPermanentlyDeleted``: drop the asset's hour speakers from the registry.

    Their contributions, memberships, hour rows and pointers go; each affected cluster's
    centroid is recomputed and re-put, and a cluster left with no member is deleted.
    Moving an asset to the trash does nothing, so a restore loses nothing.
    """
    repo = _registry()
    affected: set[str] = set()
    speakers = 0
    for pointer in repo.asset_pointers(tenant_id, asset_id):
        hour, assignment, speaker = (
            str(pointer["hour_asset_id"]),
            str(pointer["assignment_id"]),
            str(pointer["hour_speaker_id"]),
        )
        row = repo.get_hour_row(tenant_id, hour, assignment, speaker) or {}
        source = str(row.get("source_asset_id") or "")
        if row.get("cluster_id"):
            cluster_id, cluster = repo.resolve_chain(tenant_id, str(row["cluster_id"]))
            if cluster is not None:
                repo.delete_row(
                    tenant_id, keys.voice_contrib_sk(cluster_id, hour, assignment, speaker)
                )
                member = repo.get_member(tenant_id, cluster_id, hour, assignment, speaker)
                if member is not None:
                    source = source or str(member.get("source_asset_id") or "")
                    repo.delete_row(tenant_id, member["SK"])
                affected.add(cluster_id)
        repo.delete_hour_row(tenant_id, hour, assignment, speaker)
        for other in dict.fromkeys(a for a in (hour, source, asset_id) if a):
            repo.delete_row(tenant_id, keys.voice_asset_sk(other, hour, assignment, speaker))
        speakers += 1
    emptied = 0
    for cluster_id in sorted(affected):
        if not repo.members(tenant_id, cluster_id):
            if delete_cluster(tenant_id, cluster_id, keep_markers=False):
                emptied += 1
            continue

        def shrink(current: dict[str, Any], _id: str = cluster_id) -> dict[str, Any]:
            current["member_count"] = len(repo.members(tenant_id, _id))
            return current

        repo.update_cluster(tenant_id, cluster_id, shrink)
        ops.refresh_cluster(repo, tenant_id, cluster_id, heard=False)
    return {
        "voice_hour_speakers_purged": speakers,
        "voice_clusters_updated": len(affected) - emptied,
        "voice_clusters_deleted": emptied,
    }


def _older_than(value: Any, cutoff: datetime) -> bool:
    try:
        moment = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    return moment.tzinfo is not None and moment < cutoff


def sweep_registry(
    tenant_id: str, *, unbound_days: int | None, bound_days: int | None, now: datetime
) -> dict[str, int]:
    """Sweeper pass 6 for one tenant (record).

    Unbound clusters not heard for ``unbound_days`` are deleted with their hour rows;
    bound clusters whose binding is older than ``bound_days`` (when set) are deleted,
    keeping markers; contributions over the cap are dropped; pending vectors are
    repaired; interrupted merges are finished; long tombstone chains are compressed.
    """
    repo = _registry()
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
            ops.finish_merge(repo, tenant_id, cluster_id, str(row["merging_into"]))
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
        if not person and _older_than(row.get("last_heard_at"), unbound_cutoff):
            if delete_cluster(tenant_id, cluster_id, keep_markers=False):
                counts["unbound_deleted"] += 1
            continue
        if person and bound_cutoff is not None and _older_than(row.get("bound_at"), bound_cutoff):
            if delete_cluster(tenant_id, cluster_id, keep_markers=True):
                counts["bound_deleted"] += 1
            continue
        stale = row.get("vector_pending") and _older_than(row.get("updated_at"), pending_cutoff)
        if stale or int(row.get("contribution_count") or 0) > CONTRIB_CAP:
            ops.refresh_cluster(repo, tenant_id, cluster_id, heard=False)
            counts["repaired" if stale else "capped"] += 1
    return counts

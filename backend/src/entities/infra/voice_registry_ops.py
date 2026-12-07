"""Cluster operations shared by the voice registry routes and the lifecycle.

Each one keeps rows and vectors consistent in the order the record fixes:
vectors are deleted before rows, so a vector is never left with no row naming it; a
merge marks the loser ``merging`` before moving anything, so an interrupted merge is
found and finished; cluster rows change only through conditional ``revision`` updates.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.activity import ActivityContext
from domain.voice_registry import (
    cap_contributions,
    co_occurring,
    identity_conflict,
    survivor,
    weighted_centroid,
)

from . import identity_keys as keys
from . import voice_cluster_vectors as vectors
from .entity_writes import activity_item, transact
from .voice_registry_repository import VoiceRegistryRepository, now_iso, unpack_centroid

logger = Logger(child=True)

_SERVICE = "voice-registry"

#: Cluster states a merge or a resolve may still touch.
LIVE_STATUSES = frozenset({"active", "merging"})


class VoiceMergeRefused(ValueError):
    """A merge a safeguard refuses. ``code`` names the rule for the 409."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def cluster_id_for(number: int) -> str:
    return f"vs_{int(number)}"


def decoded(contributions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Contribution rows with ``centroid`` decoded to floats (``None`` when absent)."""
    return [{**row, "centroid": unpack_centroid(row.get("centroid"))} for row in contributions]


def cluster_centroid(repo: VoiceRegistryRepository, tenant_id: str, cluster_id: str):
    """The cluster's current centroid from its contributions, or ``None``."""
    return weighted_centroid(decoded(repo.contributions(tenant_id, cluster_id)))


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
    except Exception:  # noqa: BLE001 — the registry change is committed; see docstring
        logger.warning(
            "Voice registry Activity not recorded",
            extra={"kind": kind, "entity_id": person_id},
            exc_info=True,
        )


def refresh_cluster(
    repo: VoiceRegistryRepository,
    tenant_id: str,
    cluster_id: str,
    *,
    new_member: bool = False,
    heard: bool = True,
) -> dict[str, Any] | None:
    """Re-apply the 50 cap, recompute the centroid, re-put the vector, update the row.

    A contribution beyond the cap loses its row (its centroid); the member row stays, so
    deletion still finds the hour speaker. A cluster left with no centroid keeps its row
    and loses its vector until one of its hour speakers is heard again.
    """
    contributions = decoded(repo.contributions(tenant_id, cluster_id))
    kept, dropped = cap_contributions(contributions)
    for row in dropped:
        repo.delete_row(tenant_id, row["SK"])
    centroid = weighted_centroid(kept)
    row = repo.get_cluster(tenant_id, cluster_id)
    if row is None:
        return None
    pending = False
    try:
        if centroid is None:
            vectors.delete_clusters(tenant_id, [cluster_id])
        else:
            vectors.put(tenant_id, cluster_id, int(row.get("number") or 0), centroid)
    except Exception:  # noqa: BLE001 — the rows are right; the vector is repaired later
        pending = True
        logger.warning(
            "Cluster vector not written; left pending for repair",
            extra={"cluster_id": cluster_id, "tenant_id": tenant_id},
            exc_info=True,
        )

    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        current["sentences"] = sum(int(r.get("sentences") or 0) for r in kept)
        current["speech_ms"] = sum(int(r.get("speech_ms") or 0) for r in kept)
        current["contribution_count"] = len(kept)
        current["vector_pending"] = pending
        if new_member:
            current["member_count"] = int(current.get("member_count") or 0) + 1
        if heard:
            current["last_heard_at"] = now_iso()
        return current

    return repo.update_cluster(tenant_id, cluster_id, mutate)


def bind_cluster(
    repo: VoiceRegistryRepository,
    tenant_id: str,
    cluster_id: str,
    person_id: str | None,
    *,
    via: str,
    ctx: ActivityContext | None = None,
) -> dict[str, Any] | None:
    """Bind a cluster to a person (or unbind with ``None``) and keep ``VOICEPERSON#``."""
    previous: dict[str, str] = {}

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        old = str(current.get("person_id") or "")
        previous["person"] = old
        if old == (person_id or ""):
            return None
        if person_id:
            current.update(person_id=person_id, bound_via=via, bound_at=now_iso())
        else:
            for field in ("person_id", "bound_via", "bound_at"):
                current.pop(field, None)
        return current

    row = repo.update_cluster(tenant_id, cluster_id, mutate)
    old = previous.get("person", "")
    if old == (person_id or ""):
        return row
    if old:
        repo.delete_person(tenant_id, old, cluster_id)
    if person_id:
        repo.put_person(tenant_id, person_id, cluster_id)
        record_activity(
            tenant_id,
            person_id,
            "voice.bound",
            {"globalSpeakerId": cluster_id, "via": via},
            ctx,
        )
    return row


def new_cluster(
    repo: VoiceRegistryRepository, tenant_id: str, *, first_heard_at: str | None = None
) -> dict[str, Any]:
    """An empty active cluster row with the next tenant number (split targets)."""
    number = repo.next_number(tenant_id)
    cluster_id = cluster_id_for(number)
    now = now_iso()
    row = {
        "PK": f"TENANT#{tenant_id}",
        "SK": keys.voice_cluster_sk(cluster_id),
        "item_type": "voice_cluster",
        "tenant_id": tenant_id,
        "cluster_id": cluster_id,
        "number": number,
        "status": "active",
        "evidence_names": [],
        "sentences": 0,
        "speech_ms": 0,
        "contribution_count": 0,
        "member_count": 0,
        "first_heard_at": first_heard_at or now,
        "last_heard_at": now,
        "vector_pending": False,
        "revision": 1,
        "created_at": now,
    }
    repo.put_row(row)
    repo.add_active(tenant_id, 1)
    return row


def _rekey_to(
    target: str, builder: Any
) -> Any:  # a closure that re-homes a contribution or member row under ``target``
    def rekey(row: dict[str, Any]) -> dict[str, Any]:
        row["SK"] = builder(
            target,
            str(row["hour_asset_id"]),
            str(row["assignment_id"]),
            str(row["hour_speaker_id"]),
        )
        row["cluster_id"] = target
        return row

    return rekey


def merge_clusters(
    repo: VoiceRegistryRepository,
    tenant_id: str,
    cluster_a: str,
    cluster_b: str,
    *,
    ctx: ActivityContext | None = None,
    check: bool = True,
) -> tuple[str, str]:
    """Fold the newer of two clusters into the older one. Returns ``(survivor, loser)``.

    Refused (:class:`VoiceMergeRefused`) when a co-occurrence or "not the same" row joins
    them, or they are bound to different persons or carry card names that differ. The
    loser is marked ``merging`` first, its vector deleted, its contributions, members and
    cannot-link rows moved, and it becomes a tombstone pointing at the survivor.
    """
    rows = repo.get_clusters(tenant_id, [cluster_a, cluster_b])
    a, b = rows.get(cluster_a), rows.get(cluster_b)
    if a is None or b is None or cluster_a == cluster_b:
        raise VoiceMergeRefused("VOICE_NOT_FOUND", "both clusters must exist and differ")
    if str(a.get("status")) not in LIVE_STATUSES or str(b.get("status")) not in LIVE_STATUSES:
        raise VoiceMergeRefused("VOICE_NOT_ACTIVE", "only active clusters merge")
    if check:
        blocked = repo.blocked(tenant_id, cluster_a, cluster_b)
        if blocked == "cooccurred":
            raise VoiceMergeRefused(
                "VOICE_COOCCURRED", "the two voices were heard in the same window"
            )
        if blocked == "not_same":
            raise VoiceMergeRefused("VOICE_NOT_SAME", "the two voices were kept distinct")
        if identity_conflict(a, b):
            raise VoiceMergeRefused(
                "VOICE_PEOPLE_DIFFER", "the two voices are bound to or named as different people"
            )
    keep, gone = survivor(a, b)
    keep_id, gone_id = str(keep["cluster_id"]), str(gone["cluster_id"])

    def mark_merging(current: dict[str, Any]) -> dict[str, Any]:
        current["status"] = "merging"
        current["merging_into"] = keep_id
        return current

    repo.update_cluster(tenant_id, gone_id, mark_merging)
    finish_merge(repo, tenant_id, gone_id, keep_id, ctx=ctx)
    return keep_id, gone_id


def finish_merge(
    repo: VoiceRegistryRepository,
    tenant_id: str,
    gone_id: str,
    keep_id: str,
    *,
    ctx: ActivityContext | None = None,
) -> None:
    """Carry a ``merging`` loser into its survivor. Idempotent, so the sweeper can resume."""
    vectors.delete_clusters(tenant_id, [gone_id])
    repo.move_rows(
        repo.contributions(tenant_id, gone_id),
        _rekey_to(keep_id, keys.voice_contrib_sk),
    )
    repo.move_rows(repo.members(tenant_id, gone_id), _rekey_to(keep_id, keys.voice_member_sk))
    for link in repo.delete_links(tenant_id, gone_id):
        other = str(link.get("other_cluster_id") or "")
        if not other or other == keep_id:
            continue
        if link.get("item_type") == "voice_cooc":
            repo.put_cooc(tenant_id, keep_id, other, hour_id=str(link.get("hour") or ""))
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
    adopted: dict[str, str] = {}

    def absorb(current: dict[str, Any]) -> dict[str, Any]:
        current["evidence_names"] = sorted(
            set(current.get("evidence_names") or []) | set(gone_names)
        )
        current["member_count"] = int(current.get("member_count") or 0) + gone_members
        if gone.get("first_heard_at") and str(gone["first_heard_at"]) < str(
            current.get("first_heard_at") or "~"
        ):
            current["first_heard_at"] = gone["first_heard_at"]
        if gone_person and not current.get("person_id"):
            current.update(
                person_id=gone_person,
                bound_via=gone.get("bound_via") or "card",
                bound_at=gone.get("bound_at") or now_iso(),
            )
            adopted["person"] = gone_person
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
            sentences=0,
            speech_ms=0,
            contribution_count=0,
            vector_pending=False,
        )
        return current

    repo.update_cluster(tenant_id, gone_id, tombstone)
    repo.add_active(tenant_id, -1)
    refresh_cluster(repo, tenant_id, keep_id, heard=False)
    person = str(keep.get("person_id") or "")
    if person:
        record_activity(
            tenant_id,
            person,
            "voice.merged",
            {"globalSpeakerId": keep_id, "mergedFrom": gone_id},
            ctx,
        )
    logger.info(
        "Merged two voice clusters",
        extra={"tenant_id": tenant_id, "survivor": keep_id, "loser": gone_id},
    )


def move_hour_speaker(
    repo: VoiceRegistryRepository,
    tenant_id: str,
    member: dict[str, Any],
    from_id: str,
    to_id: str,
) -> None:
    """Move one hour speaker's contribution and membership between clusters.

    The receiving cluster then gets a ``VOICECOOC#`` row against every cluster whose hour
    speaker shared a window with the moved one (:func:`carry_cooccurrence`): the source
    cluster's rows name the source only, so without this a later merge pass could join
    the receiving cluster with a voice heard in the same window.
    """
    hour, assignment, speaker = (
        str(member["hour_asset_id"]),
        str(member["assignment_id"]),
        str(member["hour_speaker_id"]),
    )
    contribution = repo.get_contribution(tenant_id, from_id, hour, assignment, speaker)
    if contribution is not None:
        repo.move_rows([contribution], _rekey_to(to_id, keys.voice_contrib_sk))
    repo.move_rows([member], _rekey_to(to_id, keys.voice_member_sk))
    repo.set_hour_cluster(tenant_id, hour, assignment, speaker, to_id)
    carry_cooccurrence(repo, tenant_id, hour, assignment, speaker, to_id)


def carry_cooccurrence(
    repo: VoiceRegistryRepository,
    tenant_id: str,
    hour: str,
    assignment: str,
    speaker: str,
    cluster_id: str,
) -> int:
    """Cannot-link ``cluster_id`` to the clusters of the hour speaker's window partners.

    The partners come from the hour's ``VOICEHOUR#`` rows (every assignment, window
    ordinals per hour asset), each followed through merge tombstones. Returns how many
    partner clusters were linked.
    """
    rows = [
        r
        for r in repo.hour_rows(tenant_id, hour)
        if r.get("status") != "deleted" and r.get("cluster_id")
    ]
    by_key = {f"{r['assignment_id']}/{r['hour_speaker_id']}": r for r in rows}
    me = f"{assignment}/{speaker}"
    entries = [{"key": k, "windows": r.get("windows") or []} for k, r in by_key.items()]
    if me not in by_key:
        return 0
    cache: dict[str, dict[str, Any]] = {}
    linked = 0
    for a, b in co_occurring(entries):
        if me not in (a, b):
            continue
        partner = by_key[b if a == me else a]
        live, row = repo.resolve_chain(tenant_id, str(partner["cluster_id"]), cache)
        if row is None or str(row.get("status")) not in LIVE_STATUSES or live == cluster_id:
            continue
        repo.put_cooc(tenant_id, cluster_id, live, hour_id=hour)
        linked += 1
    return linked


def split_members(
    repo: VoiceRegistryRepository,
    tenant_id: str,
    cluster_id: str,
    members: list[tuple[str, str, str]],
    *,
    decided_by: str,
    reason: str,
) -> str:
    """Move the named hour speakers of a cluster to a new, unbound cluster.

    ``members``: ``(hour asset, assignment, H)``. Raises ``ValueError`` when one is not a
    member, or when the split would leave the cluster with no member. A ``not_same``
    row joins the two afterwards, so no merge pass rejoins them.
    """
    rows = {
        (str(r["hour_asset_id"]), str(r["assignment_id"]), str(r["hour_speaker_id"])): r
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
        move_hour_speaker(repo, tenant_id, rows[key], cluster_id, target_id)

    def shrink(current: dict[str, Any]) -> dict[str, Any]:
        current["member_count"] = max(0, int(current.get("member_count") or 0) - len(wanted))
        return current

    repo.update_cluster(tenant_id, cluster_id, shrink)

    def grow(current: dict[str, Any]) -> dict[str, Any]:
        current["member_count"] = len(wanted)
        return current

    repo.update_cluster(tenant_id, target_id, grow)
    repo.put_notsame(tenant_id, cluster_id, target_id, decided_by=decided_by, reason=reason)
    refresh_cluster(repo, tenant_id, cluster_id, heard=False)
    refresh_cluster(repo, tenant_id, target_id, heard=False)
    return target_id

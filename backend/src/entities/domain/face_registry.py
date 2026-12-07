"""The tenant face-cluster registry — the pure rules (person-faces).

A **global face** is one face cluster in one tenant (``fc_{n}``, shown "Face {n}"). Hour
faces of live hours and asset faces of VoD assets (``F{n}``, keyed by scope asset,
assignment id and ``F``) are resolved against the clusters, so one unnamed guest seen in
many hours, sources or assets keeps one id until a name card, a reviewer or a matching
voice binds the cluster to a person. Every write is made by the entities API, which
applies the rules here; nothing in this module does I/O.

**Thresholds**. Similarities are Rekognition's 0–100. They are stricter than
``face-cluster``'s in-run 75 / 90 because a wrong cross-scope join spreads one person's
name onto another everywhere:

* match an existing cluster when it scores at least :data:`MATCH` on at least
  :data:`MATCH_MIN_CROPS` crops and its median leads the runner-up's by :data:`LEAD`;
* mint and propose when the best scores in [:data:`MINT_BAND_LOW`, :data:`MATCH`), or at
  least :data:`MATCH` without the agreement or the lead; mint below it;
* keep an already resolved face's contribution when CompareFaces of the new best crop
  against the stored best crop scores at least :data:`KEEP`, else defer (``face_drift``);
* auto-merge two clusters at :data:`MERGE_AUTO` on at least :data:`MATCH_MIN_CROPS` crops
  with the lead and :data:`MERGE_MIN_VECTORS` vectors between them; propose in
  [:data:`MERGE_BAND_LOW`, :data:`MERGE_AUTO`) or when a safeguard blocks the pair.

**Safeguards**: two faces in one frame never share a cluster; two clusters bound
to different persons, or carrying card names that fold differently, never merge or
match; an explicit keep-distinct or "not this person" stands; a face match never binds a
person; when unsure, a proposal is raised and the faces stay apart.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "ACTIVE_CEILING",
    "CROPS_PER_CONTRIBUTION",
    "KEEP",
    "LEAD",
    "MATCH",
    "MATCH_MIN_CROPS",
    "MAX_BOX_YAW",
    "MAX_MINTS_PER_CALL",
    "MAX_OPEN_PROPOSALS",
    "MERGE_AUTO",
    "MERGE_BAND_LOW",
    "MERGE_MIN_VECTORS",
    "MIN_BOX_HEIGHT_PX",
    "MIN_SCREEN_MS",
    "MIN_SHARPNESS",
    "MIN_USABLE_CROPS",
    "MINT_BAND_LOW",
    "SEARCH_MAX_FACES",
    "SEARCH_THRESHOLD",
    "TOMBSTONE_HOPS",
    "UNBOUND_RETENTION_DAYS_DEFAULT",
    "VECTOR_CAP",
    "VOICE_BIND_SCOPES",
    "Decision",
    "MergeVerdict",
    "assign_one_to_one",
    "cap_vectors",
    "cluster_id_for",
    "decide",
    "enough_evidence",
    "follow",
    "fold_name",
    "identity_conflict",
    "is_cluster_id",
    "merge_candidates",
    "pair_key",
    "record_voice_scope",
    "survivor",
    "usable_crop",
]

#: Join an existing cluster at this similarity on at least MATCH_MIN_CROPS crops.
MATCH: Final[float] = 95.0
#: Crops that must agree on the match.
MATCH_MIN_CROPS: Final[int] = 2
#: The best cluster's median must lead the runner-up's by this much.
LEAD: Final[float] = 3.0
#: Below this the best candidate is a different face: mint without a proposal.
MINT_BAND_LOW: Final[float] = 90.0
#: A resolved face keeps its cluster when CompareFaces of its new best crop against the
#: stored best crop scores at least this.
KEEP: Final[float] = 90.0
#: Two clusters merge automatically at this similarity.
MERGE_AUTO: Final[float] = 97.0
#: Two clusters in [MERGE_BAND_LOW, MERGE_AUTO) are proposed as the same face.
MERGE_BAND_LOW: Final[float] = 90.0
#: Vectors two clusters need together before they may merge automatically.
MERGE_MIN_VECTORS: Final[int] = 6
#: Vectors kept per cluster, newest contributions first.
VECTOR_CAP: Final[int] = 12
#: Crops (and so vectors) one contribution holds.
CROPS_PER_CONTRIBUTION: Final[int] = 3
#: Usable crops a face needs before it is resolved.
MIN_USABLE_CROPS: Final[int] = 3
#: Screen time a face needs before it is resolved.
MIN_SCREEN_MS: Final[int] = 4000
#: A usable crop's face box is at least this tall in the source frame.
MIN_BOX_HEIGHT_PX: Final[float] = 80.0
#: A usable crop's yaw is within ±this many degrees.
MAX_BOX_YAW: Final[float] = 35.0
#: A usable crop's Rekognition sharpness is at least this.
MIN_SHARPNESS: Final[float] = 40.0
#: SearchFacesByImage per crop on the registry collection.
SEARCH_MAX_FACES: Final[int] = 20
SEARCH_THRESHOLD: Final[float] = 80.0
#: Mints one resolve call may make; the rest defer to the next run (``mint_budget``).
MAX_MINTS_PER_CALL: Final[int] = 10
#: Active clusters a tenant may hold; past it new faces answer ``registry_full``.
ACTIVE_CEILING: Final[int] = 100_000
#: Open face proposals a tenant may hold; past it the oldest ``same_face`` ones expire.
MAX_OPEN_PROPOSALS: Final[int] = 500
#: Merge tombstones followed before giving up (the sweeper compresses longer chains).
TOMBSTONE_HOPS: Final[int] = 10
#: Days an unbound cluster lives without being seen (tenant-settable, 1–365).
UNBOUND_RETENTION_DAYS_DEFAULT: Final[int] = 30
#: Distinct scopes in which a face must pass the co-occurrence rule for a bound voice
#: before the registry binds its cluster ``via: voice``.
VOICE_BIND_SCOPES: Final[int] = 2


def cluster_id_for(number: int) -> str:
    return f"fc_{int(number)}"


def is_cluster_id(value: str) -> bool:
    return value.startswith("fc_") and value[3:].isdigit()


def pair_key(a: str, b: str) -> tuple[str, str]:
    low, high = sorted((str(a), str(b)))
    return (low, high)


def fold_name(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


# ---------------------------------------------------------------- evidence


def usable_crop(crop: dict[str, Any]) -> bool:
    """Whether a crop is good enough to resolve with (step 2).

    A crop without a measured quality is taken as usable: the node already ranked its
    best frames, and a missing measurement is not a failed one.
    """
    quality = crop.get("quality") or {}
    height = quality.get("height_px")
    if height is not None and float(height) < MIN_BOX_HEIGHT_PX:
        return False
    yaw = quality.get("yaw")
    if yaw is not None and abs(float(yaw)) > MAX_BOX_YAW:
        return False
    sharpness = quality.get("sharpness")
    return not (sharpness is not None and float(sharpness) < MIN_SHARPNESS)


def enough_evidence(crops: list[dict[str, Any]], screen_ms: int) -> bool:
    """At least :data:`MIN_USABLE_CROPS` usable crops and :data:`MIN_SCREEN_MS` on screen."""
    usable = sum(1 for crop in crops if usable_crop(crop))
    return usable >= MIN_USABLE_CROPS and int(screen_ms or 0) >= MIN_SCREEN_MS


# ---------------------------------------------------------------- matching


@dataclass(frozen=True)
class Decision:
    """What to do with one face: ``match`` a cluster, ``mint_propose`` or ``mint``."""

    action: str
    cluster: str = ""
    score: float = 0.0
    runner_up: float = 0.0


def _median(values: list[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


def decide(
    scores: dict[str, list[float]], crops: int, excluded: set[str] | None = None
) -> Decision:
    """The decision for one face from its per-crop best scores per cluster (step 4).

    ``scores``: per cluster, the best similarity of each crop that hit it (a crop that
    found nothing of the cluster is absent). ``crops``: how many crops were searched, so a
    cluster hit by one crop of three is ranked on a median that counts the misses as 0.
    ``excluded``: clusters a safeguard removed, taken out before ranking.
    """
    total = max(1, int(crops))
    ranked: list[tuple[str, float, list[float]]] = []
    for cluster, hits in scores.items():
        if excluded and cluster in excluded:
            continue
        padded = sorted([float(h) for h in hits], reverse=True)[:total]
        padded += [0.0] * (total - len(padded))
        ranked.append((cluster, _median(padded), padded))
    ranked.sort(key=lambda item: (-item[1], -max(item[2] or [0.0]), item[0]))
    if not ranked:
        return Decision("mint")
    top, median, hits = ranked[0]
    runner = ranked[1][1] if len(ranked) > 1 else 0.0
    best = max(hits) if hits else 0.0
    agreeing = sum(1 for h in hits if h >= MATCH)
    if agreeing >= MATCH_MIN_CROPS and median - runner >= LEAD:
        return Decision("match", top, median, runner)
    if best >= MINT_BAND_LOW:
        return Decision("mint_propose", top, best, runner)
    return Decision("mint", top, best, runner)


def assign_one_to_one(
    entries: list[dict[str, Any]],
    scored: dict[str, dict[str, list[float]]],
    crops: dict[str, int],
    blocked: dict[str, set[str]],
    cooc_pairs: set[tuple[str, str]],
) -> dict[str, Decision]:
    """Decide every entry, one-to-one against the scope's co-occurrence set.

    ``entries``: ``{key, screen_ms}`` to resolve, decided in order of descending screen
    time. A cluster taken here by one entry is closed to every entry seen in the same
    frame as it (``cooc_pairs``), so two faces of one frame never share a cluster.
    """
    decisions: dict[str, Decision] = {}
    taken_by: dict[str, list[str]] = {}
    ordered = sorted(entries, key=lambda e: (-int(e.get("screen_ms") or 0), str(e["key"])))
    for entry in ordered:
        key = str(entry["key"])
        excluded = set(blocked.get(key) or set())
        for cluster, holders in taken_by.items():
            if any(pair_key(key, other) in cooc_pairs for other in holders):
                excluded.add(cluster)
        decision = decide(scored.get(key) or {}, crops.get(key, 1), excluded)
        decisions[key] = decision
        if decision.action == "match":
            taken_by.setdefault(decision.cluster, []).append(key)
    return decisions


# ---------------------------------------------------------------- identity


def identity_conflict(a: dict[str, Any] | None, b: dict[str, Any] | None) -> str:
    """Why two identities are known to be different people, or ``""``.

    Each side is a cluster row or a face's identity: ``person_id`` (a bound person) and
    ``evidence_names`` (card or confirmed names). ``people_differ`` when both are bound to
    different persons; ``names_differ`` when both carry names and none folds equal.
    """
    a, b = a or {}, b or {}
    pa, pb = str(a.get("person_id") or ""), str(b.get("person_id") or "")
    if pa and pb and pa != pb:
        return "people_differ"
    na = {fold_name(n) for n in a.get("evidence_names") or [] if fold_name(n)}
    nb = {fold_name(n) for n in b.get("evidence_names") or [] if fold_name(n)}
    if na and nb and not na & nb:
        return "names_differ"
    return ""


@dataclass(frozen=True)
class MergeVerdict:
    """The merge pass's answer for one cluster: ``merge``, ``propose`` or ``none``."""

    action: str
    other: str = ""
    score: float = 0.0
    kind: str = ""


def merge_candidates(
    cluster: dict[str, Any],
    neighbours: list[tuple[dict[str, Any], list[float]]],
    cannot_link: set[str],
) -> MergeVerdict:
    """The merge pass for one cluster (step 5).

    ``neighbours``: ``(cluster row, per-crop best similarities)`` of the active clusters
    the face's crops found, the cluster itself excluded. A cannot-linked neighbour (two
    faces in one frame, a keep-distinct) gives a proposal only when it would otherwise
    auto-merge, so a reviewer sees the blocked pair; an identity conflict gives a
    ``name_conflict`` proposal.
    """
    ranked = sorted(
        (
            (row, _median(sorted(scores, reverse=True)), scores)
            for row, scores in neighbours
            if row.get("cluster_id") and scores
        ),
        key=lambda item: (-item[1], str(item[0]["cluster_id"])),
    )
    if not ranked:
        return MergeVerdict("none")
    top, median, scores = ranked[0]
    other = str(top["cluster_id"])
    best = max(scores)
    if best < MERGE_BAND_LOW:
        return MergeVerdict("none")
    if identity_conflict(cluster, top):
        return MergeVerdict("propose", other, best, "name_conflict")
    runner = ranked[1][1] if len(ranked) > 1 else 0.0
    agreeing = sum(1 for s in scores if s >= MERGE_AUTO)
    vectors = int(cluster.get("vector_count") or 0) + int(top.get("vector_count") or 0)
    clear = agreeing >= MATCH_MIN_CROPS and median - runner >= LEAD
    if clear and vectors >= MERGE_MIN_VECTORS:
        if other in cannot_link:
            return MergeVerdict("propose", other, best, "same_face")
        return MergeVerdict("merge", other, best)
    if other in cannot_link:
        return MergeVerdict("none")
    return MergeVerdict("propose", other, best, "same_face")


def survivor(a: dict[str, Any], b: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(survivor, loser)``: the older cluster survives (first seen, then number)."""

    def rank(row: dict[str, Any]) -> tuple[str, int, str]:
        return (
            str(row.get("first_seen_at") or ""),
            int(row.get("number") or 0),
            str(row.get("cluster_id") or ""),
        )

    return (a, b) if rank(a) <= rank(b) else (b, a)


def follow(
    cluster_id: str, rows: dict[str, dict[str, Any]], hops: int = TOMBSTONE_HOPS
) -> tuple[str, dict[str, Any] | None]:
    """The cluster a (possibly merged-away) id stands for now, and its row.

    A missing row, a cycle or a chain longer than ``hops`` answers ``(last id, None)``.
    """
    current = cluster_id
    seen: set[str] = set()
    for _ in range(hops + 1):
        row = rows.get(current)
        if row is None or current in seen:
            return current, None
        seen.add(current)
        if str(row.get("status") or "") != "merged":
            return current, row
        current = str(row.get("merged_into") or "")
        if not current:
            return cluster_id, None
    return current, None


def cap_vectors(
    contributions: list[dict[str, Any]], cap: int = VECTOR_CAP
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(kept, dropped)`` contributions so at most ``cap`` vectors remain.

    Newest ``seen_at`` first (ties on the key). A contribution that would cross the cap is
    dropped whole: its vectors go, its membership and pointer rows stay.
    """
    ordered = sorted(
        contributions,
        key=lambda r: (str(r.get("seen_at") or ""), str(r.get("SK") or "")),
        reverse=True,
    )
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    total = 0
    for row in ordered:
        count = len(row.get("face_ids") or [])
        if count and total + count <= cap:
            kept.append(row)
            total += count
        elif count:
            dropped.append(row)
        else:
            kept.append(row)
    return kept, dropped


def record_voice_scope(
    evidence: dict[str, list[str]] | None, person_id: str, scope: str
) -> tuple[dict[str, list[str]], bool]:
    """Add *scope* to the cluster's voice-bind evidence for *person_id*.

    Returns the new evidence map and whether the person now has
    :data:`VOICE_BIND_SCOPES` distinct scopes, which is when the registry binds.
    """
    current = {str(k): sorted({str(s) for s in v or []}) for k, v in (evidence or {}).items()}
    scopes = set(current.get(person_id) or [])
    scopes.add(scope)
    current[person_id] = sorted(scopes)
    return current, len(scopes) >= VOICE_BIND_SCOPES

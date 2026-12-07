"""The tenant voice registry — the pure rules (extending).

A **global speaker** is one voice cluster in one tenant (``vs_{n}``). Hour speakers of
live hours (``assign-hour-speakers``' ``H{k}``, keyed by hour asset, assignment id and
``H``) are resolved against the clusters, so one voice heard in many hours, sessions or
sources carries one id. Every write is made by the entities API, which applies the rules
here; nothing in this module does I/O, so each threshold and safeguard is testable on
its own.

**Thresholds** (decision record). Across hours the channel varies and a wrong join
spreads a name onto another person's turns everywhere, so they are stricter than the
in-hour ones (0.6 to assign, 0.75 to merge):

* match an existing cluster at :data:`MATCH` with a lead of :data:`LEAD`;
* mint and propose in the band [:data:`MINT_BAND_LOW`, :data:`MATCH`), or above it
  without the lead; mint below it;
* keep an already resolved hour speaker's contribution at :data:`KEEP`, else defer it
  (``centroid_drift``);
* auto-merge two clusters at :data:`MERGE_AUTO` (with the lead and
  :data:`MERGE_MIN_SENTENCES`), propose in [:data:`MERGE_BAND_LOW`, :data:`MERGE_AUTO`).

**Safeguards** (record): two hour speakers heard in one window never share a
cluster; two clusters bound to different persons, or carrying card names that fold
differently, never merge; an explicit "not the same" stands; a voice match never binds a
person; when unsure, a proposal is raised and the two stay apart.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "ACTIVE_CEILING",
    "CONTRIB_CAP",
    "DIM",
    "KEEP",
    "LEAD",
    "MATCH",
    "MAX_MINTS_PER_CALL",
    "MAX_OPEN_PROPOSALS",
    "MERGE_AUTO",
    "MERGE_BAND_LOW",
    "MERGE_MIN_SENTENCES",
    "MIN_SENTENCES",
    "MIN_SPEECH_S",
    "MINT_BAND_LOW",
    "TOMBSTONE_HOPS",
    "UNBOUND_RETENTION_DAYS_DEFAULT",
    "CentroidError",
    "Decision",
    "MergeVerdict",
    "assign_one_to_one",
    "cap_contributions",
    "co_occurring",
    "cosine",
    "decide",
    "enough_speech",
    "follow",
    "identity_conflict",
    "merge_candidates",
    "name_source_for",
    "normalize",
    "survivor",
    "validate_centroid",
    "weighted_centroid",
]

#: Join an existing cluster at this cosine, with :data:`LEAD` over the runner-up.
MATCH: Final[float] = 0.80
#: Below this the best candidate is a different voice: mint without a proposal.
MINT_BAND_LOW: Final[float] = 0.70
#: The best candidate must lead the runner-up by this much to be taken.
LEAD: Final[float] = 0.05
#: An already resolved hour speaker keeps its cluster when its new centroid scores this
#: against its stored contribution. Below it the voice drifted: two voices, not one.
KEEP: Final[float] = 0.75
#: Two established clusters merge automatically at this cosine.
MERGE_AUTO: Final[float] = 0.85
#: Two clusters in [MERGE_BAND_LOW, MERGE_AUTO) are proposed as the same voice.
MERGE_BAND_LOW: Final[float] = 0.75
#: Clean sentences an hour speaker needs before it is resolved (``PROBES_PER_SPEAKER``).
MIN_SENTENCES: Final[int] = 3
#: Speech an hour speaker needs before it is resolved, in seconds.
MIN_SPEECH_S: Final[float] = 6.0
#: Clean sentences two clusters need together before they may merge automatically.
MERGE_MIN_SENTENCES: Final[int] = 6
#: Contributions kept per cluster, newest heard first.
CONTRIB_CAP: Final[int] = 50
#: Mints one resolve call may make; the rest defer to the next run (``mint_budget``).
MAX_MINTS_PER_CALL: Final[int] = 10
#: Active clusters a tenant may hold; past it new voices stay hour-scoped.
ACTIVE_CEILING: Final[int] = 200_000
#: Open proposals a tenant may hold; past it the oldest ``same_voice`` ones expire.
MAX_OPEN_PROPOSALS: Final[int] = 500
#: Merge tombstones followed before giving up (the sweeper compresses longer chains).
TOMBSTONE_HOPS: Final[int] = 10
#: Days an unbound cluster lives without being heard (tenant-settable, 1–365).
UNBOUND_RETENTION_DAYS_DEFAULT: Final[int] = 30
#: The voiceprint model's dimension (``voice-embed``).
DIM: Final[int] = 256

#: The hour document's ``name_source`` → the turn row's ``nameSource`` (record).
_NAME_SOURCES: Final[dict[str, str]] = {
    "confirmed": "human",
    "own_turn": "name_card",
    "voice_match": "voice_match",
    "transcript": "transcript_inference",
}


class CentroidError(ValueError):
    """A centroid the registry refuses (wrong width, a non-finite value, a bad norm)."""


# ---------------------------------------------------------------- vectors


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm > 0 else list(vector)


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


def validate_centroid(values: Any) -> list[float]:
    """The centroid as 256 finite floats, renormalised; raise :class:`CentroidError`.

    The norm must be in [0.5, 1.5]: an L2-normalised mean is near 1, so anything far
    from it is a caller defect (an unnormalised sum, a truncated list) rather than a voice.
    """
    if not isinstance(values, list) or len(values) != DIM:
        raise CentroidError(f"a centroid has exactly {DIM} values")
    out: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CentroidError("a centroid holds numbers only")
        number = float(value)
        if not math.isfinite(number):
            raise CentroidError("a centroid holds finite numbers only")
        out.append(number)
    norm = math.sqrt(sum(x * x for x in out))
    if not 0.5 <= norm <= 1.5:
        raise CentroidError(f"a centroid's L2 norm must be in [0.5, 1.5]; got {norm:.3f}")
    return [x / norm for x in out]


def weighted_centroid(contributions: list[dict[str, Any]]) -> list[float] | None:
    """The count-weighted, L2-normalised mean of contributions with a centroid.

    ``contributions``: ``{centroid: [float], sentences: int}``. ``None`` when none
    carries a centroid (a cluster whose every contribution was capped out).
    """
    total: list[float] | None = None
    weight = 0
    for row in contributions:
        centroid = row.get("centroid")
        count = int(row.get("sentences") or 0)
        if not centroid or count <= 0:
            continue
        if total is None:
            total = [0.0] * len(centroid)
        if len(centroid) != len(total):
            continue
        for i, value in enumerate(centroid):
            total[i] += float(value) * count
        weight += count
    if total is None or weight == 0:
        return None
    return normalize([x / weight for x in total])


def cap_contributions(
    contributions: list[dict[str, Any]], cap: int = CONTRIB_CAP
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(kept, dropped)``: the newest ``cap`` by ``heard_at``, the rest.

    Ties break on the contribution key so the choice is deterministic. A dropped
    contribution loses its centroid only; its membership and pointers stay.
    """
    ordered = sorted(
        contributions,
        key=lambda r: (str(r.get("heard_at") or ""), str(r.get("SK") or r.get("key") or "")),
        reverse=True,
    )
    return ordered[:cap], ordered[cap:]


def enough_speech(sentences: int, speech_seconds: float) -> bool:
    """Whether an hour speaker has spoken enough to be resolved (record step 2)."""
    return int(sentences) >= MIN_SENTENCES and float(speech_seconds) >= MIN_SPEECH_S


# ---------------------------------------------------------------- co-occurrence


def co_occurring(entries: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Pairs of entry keys whose window ordinals intersect (``key`` sorted per pair).

    ``entries``: ``{key, windows: [int]}`` — every hour speaker of one hour asset, this
    request's and earlier assignments'. Window ordinals are per hour asset, so they are
    comparable across assignments of one hour and never across hours.
    """
    pairs: set[tuple[str, str]] = set()
    for i, a in enumerate(entries):
        wa = {int(w) for w in a.get("windows") or []}
        if not wa:
            continue
        for b in entries[i + 1 :]:
            if a["key"] == b["key"]:
                continue
            if wa & {int(w) for w in b.get("windows") or []}:
                low, high = sorted((str(a["key"]), str(b["key"])))
                pairs.add((low, high))
    return pairs


# ---------------------------------------------------------------- matching


@dataclass(frozen=True)
class Decision:
    """What to do with one hour speaker: ``match`` a cluster, ``mint_propose`` or ``mint``."""

    action: str
    cluster: str = ""
    score: float = 0.0
    runner_up: float = 0.0


def decide(candidates: list[tuple[str, float]], excluded: set[str] | None = None) -> Decision:
    """The decision for one hour speaker from its scored candidates (record step 4).

    ``candidates``: ``(cluster, score)``; a cluster listed twice keeps its best score.
    ``excluded``: clusters a safeguard removed, taken out before ranking.
    """
    best: dict[str, float] = {}
    for cluster, score in candidates:
        if excluded and cluster in excluded:
            continue
        best[cluster] = max(float(score), best.get(cluster, -1.0))
    ranked = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))
    if not ranked:
        return Decision("mint")
    top, score = ranked[0]
    runner = ranked[1][1] if len(ranked) > 1 else 0.0
    if score >= MATCH and score - runner >= LEAD:
        return Decision("match", top, score, runner)
    if score >= MINT_BAND_LOW:
        return Decision("mint_propose", top, score, runner)
    return Decision("mint", top, score, runner)


def assign_one_to_one(
    entries: list[dict[str, Any]],
    scored: dict[str, list[tuple[str, float]]],
    blocked: dict[str, set[str]],
    cooc_pairs: set[tuple[str, str]],
) -> dict[str, Decision]:
    """Decide every entry, one-to-one against the hour's co-occurrence set.

    ``entries``: ``{key, sentences}`` to resolve, decided in order of descending
    ``sentences``. ``scored``: per key, its candidates. ``blocked``: per key, clusters a
    safeguard already removed — held by an hour speaker of the same hour that shares a
    window with it (from earlier runs or assignments), or bound to someone else.
    ``cooc_pairs``: :func:`co_occurring` over the whole set, so a cluster taken here by
    one entry is closed to every entry that shares a window with it. The second-best
    candidate is then tried, else a mint.
    """
    decisions: dict[str, Decision] = {}
    taken_by: dict[str, list[str]] = {}
    ordered = sorted(entries, key=lambda e: (-int(e.get("sentences") or 0), str(e["key"])))
    for entry in ordered:
        key = str(entry["key"])
        excluded = set(blocked.get(key) or set())
        for cluster, holders in taken_by.items():
            if any(tuple(sorted((key, other))) in cooc_pairs for other in holders):
                excluded.add(cluster)
        decision = decide(scored.get(key) or [], excluded)
        decisions[key] = decision
        if decision.action == "match":
            taken_by.setdefault(decision.cluster, []).append(key)
    return decisions


# ---------------------------------------------------------------- identity


def _fold(name: Any) -> str:
    return str(name or "").strip().casefold()


def identity_conflict(a: dict[str, Any] | None, b: dict[str, Any] | None) -> str:
    """Why two identities are known to be different people, or ``""``.

    Each side is a cluster row or an hour speaker's identity: ``person_id`` (a bound
    person) and ``evidence_names`` (card or confirmed names). ``people_differ`` when both
    are bound to different persons; ``names_differ`` when both carry names and no name
    of one folds to a name of the other. Spoken names never reach either field.
    """
    a, b = a or {}, b or {}
    pa, pb = str(a.get("person_id") or ""), str(b.get("person_id") or "")
    if pa and pb and pa != pb:
        return "people_differ"
    na = {_fold(n) for n in a.get("evidence_names") or [] if _fold(n)}
    nb = {_fold(n) for n in b.get("evidence_names") or [] if _fold(n)}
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
    neighbours: list[tuple[dict[str, Any], float]],
    cannot_link: set[str],
) -> MergeVerdict:
    """The merge pass for one cluster (record step 5).

    ``neighbours``: ``(cluster row, score)`` of the cluster's nearest active clusters, the
    cluster itself excluded. ``cannot_link``: neighbours joined to it by a co-occurrence or
    a "not the same" row (including one this call is about to write). Auto-merges only a
    clear leader at :data:`MERGE_AUTO` with enough clean sentences between them; a
    neighbour in the band, without the lead, or blocked by an identity conflict gives a
    proposal; a cannot-linked neighbour gives nothing.
    """
    ranked = sorted(
        ((row, float(score)) for row, score in neighbours if row.get("cluster_id")),
        key=lambda item: (-item[1], str(item[0]["cluster_id"])),
    )
    ranked = [(row, s) for row, s in ranked if str(row["cluster_id"]) not in cannot_link]
    if not ranked:
        return MergeVerdict("none")
    top, score = ranked[0]
    other = str(top["cluster_id"])
    if score < MERGE_BAND_LOW:
        return MergeVerdict("none")
    conflict = identity_conflict(cluster, top)
    if conflict:
        return MergeVerdict("propose", other, score, "name_conflict")
    runner = ranked[1][1] if len(ranked) > 1 else 0.0
    sentences = int(cluster.get("sentences") or 0) + int(top.get("sentences") or 0)
    if score >= MERGE_AUTO and score - runner >= LEAD and sentences >= MERGE_MIN_SENTENCES:
        return MergeVerdict("merge", other, score)
    return MergeVerdict("propose", other, score, "same_voice")


def survivor(a: dict[str, Any], b: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(survivor, loser)``: the older cluster survives (first heard, then number)."""

    def rank(row: dict[str, Any]) -> tuple[str, int, str]:
        return (
            str(row.get("first_heard_at") or ""),
            int(row.get("number") or 0),
            str(row.get("cluster_id") or ""),
        )

    return (a, b) if rank(a) <= rank(b) else (b, a)


def follow(
    cluster_id: str, rows: dict[str, dict[str, Any]], hops: int = TOMBSTONE_HOPS
) -> tuple[str, dict[str, Any] | None]:
    """The cluster a (possibly merged-away) id stands for now, and its row.

    Follows ``merged_into`` tombstones at most ``hops`` times. A missing row, a cycle or a
    chain longer than ``hops`` answers ``(last id, None)``: the caller treats it as
    unknown rather than guessing.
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


def name_source_for(hour_source: str | None) -> str | None:
    """The turn row's ``nameSource`` for the hour document's ``name_source``."""
    return _NAME_SOURCES.get(str(hour_source or ""))

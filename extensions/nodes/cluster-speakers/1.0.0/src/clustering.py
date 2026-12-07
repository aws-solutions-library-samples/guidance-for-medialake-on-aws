"""Global speaker clustering — agglomerative, in m2cv6's pipeline order.

This is the algorithm the external Media2Cloud V6 diarization workflow runs. Earlier
revisions of this module were ported from the ``clu_cfg`` that m2cv6 LOGS on every
execution; this one is ported from ``lib/cluster_pipeline.py``, ``lib/cluster_sweep.py``
and ``lib/cluster_score.py`` in the deployed image itself. That distinction found four
real divergences, because m2cv6's own schema calls several of these parameters "hidden"
and never logs them:

* **Single-speaker detection needs TWO criteria, not one.** m2cv6 requires the final
  dendrogram height ``Z[-1,2] < 0.20`` *and* the mean pairwise distance ``< 0.12``. This
  module previously tested mean pairwise distance alone against ``0.20`` — the wrong
  statistic against the wrong threshold, and far too eager. A real two-speaker
  conversation whose mean pairwise distance sits between 0.12 and 0.20 was collapsed to
  one speaker. Measured: the 608 s Brandon asset reported 1 speaker against m2cv6's 2.
* **Outliers are removed BEFORE clustering, on a different statistic.** m2cv6 flags a
  turn by its mean distance to every OTHER turn, before the dendrogram exists. This
  module trimmed by distance to a turn's own centroid, after labelling.
* **A removed outlier is reassigned, not abandoned.** m2cv6 maps it back to the nearest
  speaker centroid. Leaving it unlabelled loses a speaker attribution for a turn whose
  words are still in the transcript.
* **k selection is a dual method.** ``combined`` (min-max normalised silhouette and CH,
  minus a ``k_penalty``) and ``elbow`` (lowest k on the silhouette plateau) are computed
  independently; when they disagree, ``k_selection_method`` breaks the tie.

THREE EMBEDDING TIERS. A sentence too short for a reliable voiceprint is not simply
unclusterable — m2cv6 grades it, and every tier still receives a speaker:

* ``high`` (segment ≥ ``min_embedding_duration_sec``, 0.75 s) — clustered by AHC.
* ``low`` (≥ ``soft_embedding_min_sec``, 0.30 s) — EXCLUDED from clustering, then
  assigned to the nearest speaker centroid. Short replies and back-channels live here.
* no embedding at all — assigned by DIARIZATION OVERLAP against the labelled turns.

That is why m2cv6 reports zero unattributed sentences on every asset while this pipeline
reported 5 of 23, 18 of 45 and 10 of 48 before the tiers existed.

WHY NOT A THRESHOLD. A fixed distance threshold answers "are these two turns the same
voice"; it does not answer "how many voices are in this programme". Speaker count varies
per asset (a two-person interview vs a six-person panel) and the threshold that separates
two speakers over-splits six. So k is CHOSEN per asset.

Pure functions over plain lists. No numpy, no sklearn, no I/O: this module is the part of
diarization worth testing exhaustively, and it must stay runnable in a unit test without a
model, an AWS client or a 1.2 GB download.

"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Final

__all__ = [
    "ClusterConfig",
    "ClusterResult",
    "Turn",
    "QUALITY_HIGH",
    "QUALITY_LOW",
    "cluster_speakers",
]

#: Clustered. A voiceprint from enough clean audio to characterise a voice.
QUALITY_HIGH: Final = "high"
#: Not clustered; assigned to the nearest centroid afterwards. m2cv6's "soft" embedding.
QUALITY_LOW: Final = "low"

#: Below this many turns m2cv6 does not attempt outlier removal at all, and it never
#: leaves fewer than this many behind. A distance distribution over three turns does not
#: have a meaningful 97th percentile.
_MIN_TURNS_FOR_OUTLIER_REMOVAL: Final = 4


@dataclass(frozen=True)
class ClusterConfig:
    """m2cv6's ``clu_cfg``, field-for-field, including the keys it never logs.

    Defaults are the values in the deployed image's ``lib/input_schema.py``, so an
    unconfigured call reproduces the external workflow rather than something merely
    reasonable.
    """

    #: Explicit speaker count. ``None`` means enumerate and score (the normal path).
    num_speakers: int | None = None
    #: Upper bound on enumerated k. Guards the scoring loop on long programmes.
    max_k: int = 50
    #: A cluster smaller than this is not a speaker. 2, not pyannote's static 15 —
    #: 15 would erase a genuine speaker who only says two things.
    #:
    #: **This only binds when set ABOVE ``min_turns_per_speaker``.** The two are ANDed at one
    #: point (step 6), so the effective floor is ``max(min_cluster_size, min_turns_per_speaker)``
    #: and at the shipped defaults — 2 and 3 — this field decides nothing. An operator lowering it
    #: to rescue a small speaker sees no change, which is why ``__post_init__`` now says so.
    min_cluster_size: int = 2
    #: A speaker must own at least this many turns to survive relabelling.
    min_turns_per_speaker: int = 3
    #: Score blend. Silhouette measures separation, Calinski-Harabasz measures
    #: dispersion ratio; neither alone picks k reliably on conversational audio.
    sil_weight: float = 0.6
    ch_weight: float = 0.4
    #: Turns whose MEAN DISTANCE TO EVERY OTHER TURN exceeds this percentile are
    #: dropped before clustering — then reassigned to the nearest centroid after it.
    outlier_global_percentile: float = 97.0
    #: Hard cap on outlier removal, as a fraction of turns. The percentile alone is
    #: disproportionate on a small asset: at p97 with 6 turns the interpolated cutoff
    #: sits between the 4th and 5th value, so the largest is always trimmed — 17% of
    #: the asset when the configuration asked for 3%.
    max_outlier_fraction: float = 0.03
    #: FIRST single-speaker criterion: the final dendrogram merge height. Everything
    #: merging at a low cosine distance means there was only ever one voice.
    single_speaker_threshold: float = 0.20
    #: SECOND single-speaker criterion, and BOTH must hold. Without this one the check
    #: fires on genuine two-speaker conversations.
    single_speaker_mean_dist: float = 0.12
    #: ``"elbow"`` or ``"combined"`` — only consulted when the two DISAGREE.
    k_selection_method: str = "elbow"
    #: Penalty on large k in the combined score, as a fraction of ``k / max_k``.
    k_penalty: float = 0.02
    #: A selected silhouette below this is flagged unreliable in ``method``. Advisory:
    #: it does not change the labels, because there is nothing better to fall back to.
    unreliable_silhouette: float = 0.20
    #: The elbow is the LOWEST k whose silhouette is within this fraction of the best.
    elbow_plateau_pct: float = 0.03
    #: Centroids are computed twice: a draft mean, then a mean over the turns within
    #: this percentile of distance to the draft. Keeps one atypical turn from dragging
    #: a speaker's centroid toward another speaker.
    centroid_trim_percentile: float = 90.0
    #: Below this many turns in a cluster, the trim is skipped — trimming 10% of 3
    #: turns removes a turn that is not periphery, it is a third of the evidence.
    min_turns_for_trim: int = 5
    #: Score normalisation across k. Off in m2cv6.
    #:
    #: **Not implemented.** The field was kept "so enabling it is a config change and not a code
    #: change", but nothing reads it, so enabling it was a silent no-op — a knob that lies is worse
    #: than an absent one. Setting it true now raises rather than pretending.
    apply_snorm: bool = False

    def __post_init__(self) -> None:
        if self.num_speakers is not None and self.num_speakers < 1:
            raise ValueError("num_speakers must be >= 1 when set")
        if self.max_k < 2:
            raise ValueError("max_k must be >= 2")
        if self.min_cluster_size < 1:
            raise ValueError("min_cluster_size must be >= 1")
        if self.apply_snorm:
            # Refusing beats ignoring: the field was plumbed end to end and read by nothing, so
            # a run with it set true scored exactly as one with it false and said nothing.
            raise ValueError(
                "apply_snorm is declared but not implemented — setting it true would change "
                "nothing. Leave it false, or implement score normalisation across k first."
            )
        if not 0.0 <= self.outlier_global_percentile <= 100.0:
            raise ValueError("outlier_global_percentile must be a percentile")
        if not 0.0 <= self.max_outlier_fraction <= 1.0:
            raise ValueError("max_outlier_fraction must be a fraction of turns")
        if not 0.0 <= self.centroid_trim_percentile <= 100.0:
            raise ValueError("centroid_trim_percentile must be a percentile")
        if self.k_selection_method not in ("elbow", "combined"):
            raise ValueError(
                f"k_selection_method must be 'elbow' or 'combined', got "
                f"{self.k_selection_method!r} — m2cv6 validates the same two values"
            )


@dataclass
class Turn:
    """One diarized speech turn and its voiceprint.

    ``embedding`` is a 256-d WeSpeaker vector (see
    ``wespeaker-voxceleb-resnet34-lm-onnx``). It may be ``None``: a turn with too little
    clean audio for any embedding must still survive to the transcript, and it now still
    receives a speaker — by diarization overlap rather than by clustering.

    ``quality`` grades an embedding that EXISTS. ``QUALITY_LOW`` means "real, but from
    less audio than clustering should trust", so it is assigned to a centroid instead of
    voting on where the centroids are.
    """

    turn_id: str
    start: float
    end: float
    embedding: list[float] | None = None
    quality: str = QUALITY_HIGH

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def is_clusterable(self) -> bool:
        """Only HIGH-quality embeddings decide where the speakers are."""
        return bool(self.embedding) and self.quality == QUALITY_HIGH

    @property
    def is_soft(self) -> bool:
        """Has an embedding, but one that is assigned rather than clustered."""
        return bool(self.embedding) and self.quality == QUALITY_LOW


@dataclass
class ClusterResult:
    """Labels plus the provenance needed to explain them.

    ``method`` mirrors m2cv6's ``clustering_method`` string (e.g. ``"ahc(k_enum  k=6)"``)
    because that value is surfaced in the transcript document and is the quickest way to
    tell an enumerated run from a forced-k or single-speaker one.

    The three ``assigned_*`` counts exist so a run can state HOW each turn got its label.
    A transcript where every sentence has a speaker is not evidence of good clustering if
    most of them were placed by temporal overlap.
    """

    labels: dict[str, str] = field(default_factory=dict)
    num_speakers: int = 0
    method: str = ""
    k_selected: int = 0
    outliers_removed: int = 0
    single_speaker_detected: bool = False
    unclusterable: list[str] = field(default_factory=list)
    scores: dict[int, float] = field(default_factory=dict)
    #: Turns labelled by their own cluster membership.
    assigned_by_cluster: int = 0
    #: HIGH turns removed as outliers, then mapped back to the nearest centroid.
    assigned_outlier_by_centroid: int = 0
    #: HIGH turns whose cluster was DISSOLVED for being below the speaker floor. They keep no
    #: label — see step 6b for why relabelling them is refused — but they are reported so a
    #: consumer can tell "clustered away from every surviving speaker" from "had no vector at
    #: all". Those two are not the same evidence and must not be filled the same way.
    dissolved: list[str] = field(default_factory=list)
    #: LOW-quality (soft) turns mapped to the nearest centroid.
    assigned_soft_by_centroid: int = 0
    #: Embedding-less turns placed by overlap against the labelled diarization.
    assigned_by_overlap: int = 0
    #: True when the winning silhouette was below ``unreliable_silhouette``.
    unreliable: bool = False
    #: m2cv6 keeps the k-selection narrative in a DIAGNOSTIC field, not in
    #: ``clustering_method`` — the method string is compared across runs and a
    #: changing suffix would make two identical clusterings look different.
    selection_reason: str = ""


# ---------------------------------------------------------------------------
# Geometry. Cosine DISTANCE throughout (1 - similarity), matching the index's
# cosine metric so a clustering decision and a later S3 Vectors query agree.
# ---------------------------------------------------------------------------


def _cosine_distance(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError(f"embedding width mismatch: {len(a)} vs {len(b)}")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        # A zero vector has no direction, so it has no cosine relationship to
        # anything. Returning the maximum distance keeps it from silently
        # attracting neighbours the way a 0.0 would.
        return 1.0
    return max(0.0, min(2.0, 1.0 - dot / (na * nb)))


def _centroid(vectors: list[list[float]]) -> list[float]:
    n = len(vectors)
    if n == 0:
        raise ValueError("centroid of an empty cluster")
    width = len(vectors[0])
    return [sum(v[i] for v in vectors) / n for i in range(width)]


def _normalise(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    if norm <= 1e-10:
        return list(vector)
    return [x / norm for x in vector]


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile, matching ``numpy.percentile``'s default.

    Written out rather than imported: this module is deliberately numpy-free, and the
    interpolation method is part of the behaviour being reproduced — a nearest-rank
    percentile would trim a different set of turns.
    """
    if not values:
        raise ValueError("percentile of no values")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[int(position)]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _trimmed_centroid(
    vectors: list[list[float]], *, trim_percentile: float, min_turns_for_trim: int
) -> list[float]:
    """m2cv6's two-pass robust centroid.

    Pass 1 is the L2-normalised mean. Pass 2 re-means over only the vectors within
    ``trim_percentile`` of cosine distance to that draft. One atypical turn — a cough, a
    crosstalk fragment that survived overlap removal — otherwise drags a speaker's
    centroid toward whoever it resembles, and every later assignment inherits the error.
    """
    draft = _normalise(_centroid(vectors))
    if len(vectors) < min_turns_for_trim:
        return draft
    distances = [_cosine_distance(v, draft) for v in vectors]
    cutoff = _percentile(distances, trim_percentile)
    inliers = [v for v, d in zip(vectors, distances, strict=True) if d <= cutoff]
    if not inliers:
        # Every distance above the cutoff is only possible through floating-point
        # edges; keep the single closest so a cluster never loses its centroid.
        closest = min(range(len(vectors)), key=lambda i: distances[i])
        inliers = [vectors[closest]]
    return _normalise(_centroid(inliers))


# ---------------------------------------------------------------------------
# Average-linkage agglomeration. ONE pass, snapshotting the labels at every k and
# recording every merge height, because both the k sweep and the single-speaker
# check need them and re-running the agglomeration per k is the same work 49 times.
# ---------------------------------------------------------------------------


def _distance_matrix(vectors: list[list[float]]) -> list[list[float]]:
    """The full pairwise cosine matrix, computed ONCE per run.

    Every consumer below used to recompute these. ``_silhouette`` in particular calls
    ``_cosine_distance`` for each point against every member of its own cluster and of every
    other cluster — an O(n²) sweep of 256-dimension pure-Python dot products — and the k sweep
    calls it once per candidate k, up to 49 times.

    Measured on 435 utterances (the 61-minute asset), before this existed:

        agglomerate 4.71s   silhouette 122.86s   CH 0.56s

    So 96% of the cost was recomputing distances that had already been computed — the matrix was
    built inside ``_agglomerate_all`` and thrown away. That is what timed the node out at 269 s
    of its 300 s budget on a 61-minute asset while using 176 MB of 1024 MB: it was never a memory
    problem and never really the O(n³) agglomeration either.

    Memoisation only. Every value is the same ``_cosine_distance`` call it always was, so the
    merge decisions, the heights and the silhouettes are bitwise unchanged — pinned by
    ``tests/test_golden_clustering.py`` against outputs captured before this was introduced.
    """
    n = len(vectors)
    dist = [[0.0] * n for _ in range(n)]
    for i in range(n):
        vi = vectors[i]
        row = dist[i]
        for j in range(i + 1, n):
            d = _cosine_distance(vi, vectors[j])
            row[j] = d
            dist[j][i] = d
    return dist


def _agglomerate_all(
    vectors: list[list[float]],
    *,
    dist: list[list[float]] | None = None,
) -> tuple[dict[int, list[int]], list[float]]:
    """``(labels_by_k, merge_heights)`` for average-linkage AHC all the way to k=1.

    Average linkage, not single or complete: single linkage chains two speakers together
    through one ambiguous turn, and complete linkage splits a speaker whose turns vary in
    channel or loudness. Average is what pyannote-family pipelines use.

    ``merge_heights[-1]`` is scipy's ``Z[-1, 2]`` — the distance at which the last two
    clusters merged, which is the first of m2cv6's two single-speaker criteria.

    ``dist`` is the shared pairwise matrix. Passing it lets one matrix serve the agglomeration
    and the whole k sweep; omitting it builds one, so this stays callable on its own.
    """
    n = len(vectors)
    if dist is None:
        dist = _distance_matrix(vectors)

    # Clusters are identified by a stable KEY: the leaf index of their first member. A merge
    # keeps the lower-positioned cluster (its first member, so its key) and removes the other,
    # and removal preserves the relative order of the rest, so ascending key order IS position
    # order at every step. That is what lets the cache below reproduce the original scan's
    # tie-breaking (first pair in position order) exactly.
    members: dict[int, list[int]] = {i: [i] for i in range(n)}
    order: list[int] = list(range(n))

    def labels_now() -> list[int]:
        labels = [0] * n
        for cid, key in enumerate(order):
            for i in members[key]:
                labels[i] = cid
        return labels

    labels_by_k: dict[int, list[int]] = {n: labels_now()}
    heights: list[float] = []

    def linkage(a: list[int], b: list[int]) -> float:
        return sum(dist[i][j] for i in a for j in b) / (len(a) * len(b))

    # Pairwise linkage, keyed (lower key, higher key) and always computed as
    # linkage(lower, higher) — the argument order the original all-pairs scan used, so the
    # summation order and therefore every float is bitwise the same. A pair whose clusters
    # did not change in a merge has the same members in the same order, so its value is
    # reused rather than recomputed: the original recomputed all O(C²) pairs on every one
    # of the n merges, which is what timed the node out on long assets (1366 voiceprints:
    # ~1.3e9 pure-Python additions against a 300 s budget, test deployment, 2026-11-05).
    pair: dict[int, dict[int, float]] = {
        a: {b: linkage(members[a], members[b]) for b in order[pos + 1 :]}
        for pos, a in enumerate(order)
    }

    # Row minimum: for each key, the closest later cluster — strict `<` over ascending keys,
    # so equal distances keep the earliest partner, exactly like the original inner loop.
    def row_min(a: int) -> tuple[float, int | None]:
        best_d, best_b = math.inf, None
        for b, d in pair[a].items():
            if d < best_d:
                best_d, best_b = d, b
        return best_d, best_b

    rowmin: dict[int, tuple[float, int | None]] = {a: row_min(a) for a in order}

    while len(order) > 1:
        # The original's selection: scan rows in position order, keep the first strictly
        # smaller distance. Its fallback when nothing beats infinity was the first two
        # clusters; kept for parity.
        best_d = math.inf
        best = (order[0], order[1])
        for a in order:
            d, b = rowmin[a]
            if b is not None and d < best_d:
                best_d, best = d, (a, b)
        x, y = best
        members[x].extend(members[y])
        del members[y]
        order.remove(y)
        del pair[y]
        del rowmin[y]
        for z in order:
            if z < x:
                pair[z].pop(y, None)
                pair[z][x] = linkage(members[z], members[x])
            elif z < y:
                pair[z].pop(y, None)
        pair[x] = {z: linkage(members[x], members[z]) for z in order if z > x}
        heights.append(best_d)
        labels_by_k[len(order)] = labels_now()

        rowmin[x] = row_min(x)
        for z in order:
            if z == x:
                continue
            target = rowmin[z][1]
            if target in (x, y):
                # The partner changed or vanished: its distance may have grown.
                rowmin[z] = row_min(z)
            elif z < x:
                # Only the (z, x) entry changed, and it may now be the closest; on a tie
                # the earlier key wins, as in the scan. Rows after x hold no entry for x
                # (that pair lives in x's row) and lost only y, which was not their minimum.
                d_new = pair[z][x]
                d_cur, b_cur = rowmin[z]
                if d_new < d_cur or (d_new == d_cur and b_cur is not None and x < b_cur):
                    rowmin[z] = (d_new, x)

    return labels_by_k, heights


def _silhouette(
    vectors: list[list[float]],
    labels: list[int],
    *,
    dist: list[list[float]] | None = None,
) -> float:
    """Mean silhouette over all points. 0.0 when undefined (one cluster).

    ``dist`` is the shared pairwise matrix — see :func:`_distance_matrix`. This function was
    96% of the node's runtime because it recomputed every distance, once per candidate k.
    """
    if dist is None:
        dist = _distance_matrix(vectors)
    groups: dict[int, list[int]] = {}
    for i, lab in enumerate(labels):
        groups.setdefault(lab, []).append(i)
    if len(groups) < 2:
        return 0.0
    total = 0.0
    for i, lab in enumerate(labels):
        own = [j for j in groups[lab] if j != i]
        if not own:
            # A SINGLETON scores 0, not 1. With `a` undefined, treating it as 0.0
            # gives s = (b-0)/b = 1 — a perfect score for a cluster of one, which
            # makes the enumeration below maximise k by splitting every turn into
            # its own speaker. Observed doing exactly that: k=7 on 8 turns scored
            # 0.99999. Zero is the standard definition and it is what penalises
            # over-splitting.
            continue
        row = dist[i]
        a = sum(row[j] for j in own) / len(own)
        b = min(
            sum(row[j] for j in members) / len(members)
            for other, members in groups.items()
            if other != lab
        )
        denom = max(a, b)
        total += 0.0 if denom == 0.0 else (b - a) / denom
    return total / len(labels)


def _calinski_harabasz(vectors: list[list[float]], labels: list[int]) -> float:
    """Between/within dispersion ratio, normalised to 0..1 for blending.

    Raw CH is unbounded and grows with n, so blending it against silhouette (which
    is -1..1) would let CH dominate purely by scale. Squashed with x/(1+x).
    """
    groups: dict[int, list[int]] = {}
    for i, lab in enumerate(labels):
        groups.setdefault(lab, []).append(i)
    k = len(groups)
    n = len(vectors)
    if k < 2 or k >= n:
        return 0.0
    overall = _centroid(vectors)
    between = 0.0
    within = 0.0
    for members in groups.values():
        cvecs = [vectors[i] for i in members]
        c = _centroid(cvecs)
        between += len(members) * _cosine_distance(c, overall) ** 2
        within += sum(_cosine_distance(vectors[i], c) ** 2 for i in members)
    if within <= 0.0:
        # Zero within-cluster dispersion at k < n means every cluster collapsed to a
        # point. That is degenerate rather than perfect — it happens when k is large
        # enough that clusters are singletons or duplicates — so it scores 0, not 1.
        # Returning 1.0 here would reward the same over-splitting the silhouette fix
        # above exists to penalise.
        return 0.0
    raw = (between / (k - 1)) / (within / (n - k))
    return raw / (1.0 + raw)


def _minmax(values: list[float]) -> list[float]:
    """Min-max to 0..1; all-ones when the range is degenerate, as m2cv6 does.

    Normalising BEFORE blending is the point: silhouette is -1..1 and the squashed CH is
    0..1, so an unnormalised blend weights them by their incidental scales rather than by
    ``sil_weight`` and ``ch_weight``.
    """
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi - lo < 1e-10:
        return [1.0] * len(values)
    return [(v - lo) / (hi - lo) for v in values]


# ---------------------------------------------------------------------------
# Outlier removal, single-speaker detection, k selection.
# ---------------------------------------------------------------------------


def _outlier_mask(
    vectors: list[list[float]],
    *,
    percentile: float,
    max_fraction: float,
    dist: list[list[float]] | None = None,
) -> tuple[list[bool], int]:
    """``(keep_mask, n_removed)`` by MEAN DISTANCE TO EVERY OTHER TURN.

    Run BEFORE the dendrogram, and on a different statistic than distance-to-own-centroid
    — a turn cannot be far from its own centroid until there are clusters, and by then it
    has already pulled that centroid toward itself.

    Two guards, both from m2cv6: never remove more than ``floor(n * max_fraction)``, and
    never leave fewer than four turns. At the reference scale the cap is the binding
    constraint — ``floor(263 * 0.03) = 7``, and the observed run reported
    ``n_outliers_removed: 7`` on 263 sentences.

    ``dist`` is the shared pairwise matrix over the SAME ``vectors`` — see
    :func:`_distance_matrix`. Passing it is what stops this function repeating the whole
    O(n²·256) sweep the memoisation exists to avoid; the values are identical either way, so
    the mask is unchanged.
    """
    n = len(vectors)
    if n < _MIN_TURNS_FOR_OUTLIER_REMOVAL:
        return [True] * n, 0

    if dist is None:
        dist = _distance_matrix(vectors)
    mean_dist = [sum(dist[i][j] for j in range(n) if j != i) / (n - 1) for i in range(n)]
    cutoff = _percentile(mean_dist, percentile)
    flagged = [d > cutoff for d in mean_dist]

    # Rank worst-first, ties by index, so two runs of one asset trim the same turns.
    ranked = sorted(range(n), key=lambda i: (-mean_dist[i], i))

    max_remove = max(0, int(n * max_fraction))
    if sum(flagged) > max_remove:
        flagged = [False] * n
        for i in ranked[:max_remove]:
            flagged[i] = True

    if (n - sum(flagged)) < _MIN_TURNS_FOR_OUTLIER_REMOVAL:
        allow = max(0, n - _MIN_TURNS_FOR_OUTLIER_REMOVAL)
        flagged = [False] * n
        for i in ranked[:allow]:
            flagged[i] = True

    return [not f for f in flagged], sum(flagged)


def _detect_single_speaker(
    heights: list[float],
    vectors: list[list[float]],
    cfg: ClusterConfig,
    *,
    dist: list[list[float]] | None = None,
) -> tuple[bool, float, float]:
    """``(is_single, final_height, mean_pairwise)`` — BOTH criteria must hold.

    m2cv6's ``_detect_single_speaker``: the final dendrogram height must be below
    ``single_speaker_threshold`` AND the mean pairwise distance below
    ``single_speaker_mean_dist``. Requiring only the mean — which this module did — fires
    on genuine multi-speaker conversations, because a two-speaker mean sits well below
    either speaker's separation from the other.
    """
    n = len(vectors)
    if dist is None:
        dist = _distance_matrix(vectors)
    final_height = heights[-1] if heights else 0.0
    pairs = [dist[i][j] for i in range(n) for j in range(i + 1, n)]
    mean_pairwise = sum(pairs) / len(pairs) if pairs else 0.0
    is_single = (
        final_height < cfg.single_speaker_threshold and mean_pairwise < cfg.single_speaker_mean_dist
    )
    return is_single, final_height, mean_pairwise


def _select_k(
    vectors: list[list[float]],
    labels_by_k: dict[int, list[int]],
    cfg: ClusterConfig,
    *,
    dist: list[list[float]] | None = None,
) -> tuple[int, str, dict[int, float], bool]:
    """``(k, reason, combined_scores, unreliable)`` from m2cv6's DUAL selection.

    Two independent answers:

    * ``combined`` — argmax of ``sil_weight * minmax(sil) + ch_weight * minmax(ch)
      - k_penalty * (k / max_k)``. The penalty is what stops a marginal gain in
      separation from buying an extra speaker.
    * ``elbow`` — the LOWEST k whose silhouette is within ``elbow_plateau_pct`` of the
      best silhouette. Once adding a speaker stops improving separation materially, the
      smaller answer is the right one.

    When they agree, that k is used and the configured method never matters. When they
    disagree, ``k_selection_method`` decides. This is m2cv6's structure exactly, and it
    matters because the two disagree often on conversational audio.
    """
    candidates = sorted(k for k in labels_by_k if 2 <= k <= min(cfg.max_k, len(vectors)))
    if not candidates:
        return 1, "no_candidates", {}, False

    if dist is None:
        dist = _distance_matrix(vectors)
    sils = {k: _silhouette(vectors, labels_by_k[k], dist=dist) for k in candidates}
    chs = {k: _calinski_harabasz(vectors, labels_by_k[k]) for k in candidates}

    k_max = max(candidates)
    sil_norm = dict(zip(candidates, _minmax([sils[k] for k in candidates]), strict=True))
    ch_norm = dict(zip(candidates, _minmax([chs[k] for k in candidates]), strict=True))
    combined = {
        k: cfg.sil_weight * sil_norm[k] + cfg.ch_weight * ch_norm[k] - cfg.k_penalty * (k / k_max)
        for k in candidates
    }

    # Ties by lower k: fewer speakers is the conservative reading of equal evidence.
    k_combined = min(candidates, key=lambda k: (-combined[k], k))

    sil_best = max(sils[k] for k in candidates)
    plateau = sil_best * (1.0 - cfg.elbow_plateau_pct)
    in_plateau = [k for k in candidates if sils[k] >= plateau]
    k_elbow = min(in_plateau) if in_plateau else max(candidates, key=lambda k: (sils[k], -k))

    # The three reason strings are m2cv6's LITERALS, `ch=` at two decimals and the double
    # spaces included, because this string is published as `selection_reason` and diffed
    # against m2cv6's `clustering_diagnostics`. Ours previously omitted the `sil=`/`ch=`
    # terms, which made a diff of the two read as a disagreement about k.
    if k_combined == k_elbow:
        k_selected = k_combined
        reason = (
            f"combined+elbow agree  k={k_selected}  "
            f"sil={sils[k_selected]:.4f}  ch={chs[k_selected]:.2f}"
        )
    elif cfg.k_selection_method == "elbow":
        k_selected = k_elbow
        reason = (
            f"elbow selected (disagreement)  k_elbow={k_elbow}  "
            f"k_combined={k_combined}  sil={sils[k_elbow]:.4f}"
        )
    else:
        k_selected = k_combined
        reason = (
            f"combined selected (disagreement)  k_combined={k_combined}  "
            f"k_elbow={k_elbow}  "
            f"sil={sils[k_combined]:.4f}  ch={chs[k_combined]:.2f}"
        )

    unreliable = sils[k_selected] < cfg.unreliable_silhouette
    if unreliable:
        reason += "  ⚠unreliable"
    return k_selected, reason, combined, unreliable


def _build_diarization(
    labelled: list[tuple[Turn, str]], *, merge_gap: float = 0.5
) -> list[dict[str, object]]:
    """Labelled turns collapsed into speaker segments, adjacent same-speaker merged.

    The merge is what makes overlap assignment useful: without it a sentence falling in
    the pause between two turns of the SAME speaker overlaps neither, and the fallback
    would have to guess. ``merge_gap`` is m2cv6's 0.5 s.
    """
    segments = [
        {"start": float(turn.start), "end": float(turn.end), "speaker": speaker}
        for turn, speaker in labelled
    ]
    if not segments:
        return []
    segments.sort(key=lambda s: (s["start"], s["end"]))
    merged = [dict(segments[0])]
    for seg in segments[1:]:
        prev = merged[-1]
        if seg["speaker"] == prev["speaker"] and seg["start"] - prev["end"] <= merge_gap:
            prev["end"] = max(prev["end"], seg["end"])
        else:
            merged.append(dict(seg))
    return merged


def _speaker_by_overlap(
    start: float, end: float, diarization: list[dict[str, object]]
) -> str | None:
    """The speaker whose segment overlaps ``[start, end]`` most, else the nearest.

    m2cv6's ``_find_speaker_by_overlap``. The midpoint fallback is not a nicety: a
    sentence entirely inside a silence overlaps nothing, and it still has words that
    belong to whoever was speaking around it.
    """
    best_speaker: str | None = None
    best_overlap = 0.0
    for seg in diarization:
        overlap = max(0.0, min(end, float(seg["end"])) - max(start, float(seg["start"])))
        if overlap > best_overlap:
            best_overlap = overlap
            best_speaker = str(seg["speaker"])
    if best_speaker is not None:
        return best_speaker

    centre = (start + end) / 2.0
    best_distance = math.inf
    for seg in diarization:
        midpoint = (float(seg["start"]) + float(seg["end"])) / 2.0
        distance = abs(midpoint - centre)
        if distance < best_distance:
            best_distance = distance
            best_speaker = str(seg["speaker"])
    return best_speaker


def _nearest_centroid(embedding: list[float], centroids: dict[str, list[float]]) -> str | None:
    """Nearest speaker centroid by cosine distance, ties by speaker name for stability."""
    if not centroids:
        return None
    return min(
        centroids,
        key=lambda name: (_cosine_distance(embedding, centroids[name]), name),
    )


# ---------------------------------------------------------------------------
# The pipeline.
# ---------------------------------------------------------------------------


def cluster_speakers(turns: list[Turn], cfg: ClusterConfig | None = None) -> ClusterResult:
    """Assign a global speaker label to EVERY turn.

    m2cv6's ``_select_optimal_clustering`` order, which is load-bearing:

    1. Partition by tier — HIGH clusters, LOW is assigned later, no-embedding later still.
    2. Remove outliers from the HIGH set, before any dendrogram exists.
    3. One average-linkage agglomeration over the clean HIGH set.
    4. Single-speaker check on BOTH the final merge height and the mean pairwise distance.
    5. Forced k, or dual combined/elbow selection.
    6. Relabel, dissolving clusters too small to be a speaker; order by first utterance.
    6b. Record which turns were dissolved — they keep no label, but "clustered away from every
        surviving speaker" is different evidence from "had no vector", and only 6b can tell
        them apart.
    7. Reassign the removed outliers to the nearest trimmed centroid.
    8. Assign LOW-quality turns to the nearest trimmed centroid.
    9. Assign embedding-less turns by diarization overlap.

    Steps 7–9 are why almost no turn is unattributed. Doing them before step 6 would let an
    assigned turn influence the labelling that placed it. A dissolved turn is the deliberate
    exception: ``build-diarization-output`` records the programme where the dissolved cluster
    was a 4.98 s continuity announcer, and attributing him to a surviving speaker would be a
    confident wrong answer rather than an honest gap.

    **Step 9 is unreachable in the shipped wiring.** ``cluster-speakers`` reads only
    ``embeddings_artifact``, and ``voice-embed`` writes only its ``embedded`` list into that
    artifact — its ``unembeddable`` list is emitted inline and consumed by nothing. So ``absent``
    is always empty, ``assigned_by_overlap`` is structurally always 0, and ``_speaker_by_overlap``
    / ``_build_diarization`` are dead. The turns step 9 exists for arrive downstream unlabelled and
    are handled by ``build-diarization-output``'s short-unlabelled fill instead. Making it
    reachable is a pipeline-wiring change, not a change here, so it is recorded rather than
    silently maintained.
    """
    cfg = cfg or ClusterConfig()
    result = ClusterResult()

    high = [t for t in turns if t.is_clusterable]
    soft = [t for t in turns if t.is_soft]
    absent = [t for t in turns if not t.embedding]
    # Reported for continuity: every turn that did not vote on the speaker set. NOT the same
    # as "ended up with no label" — the soft and absent tiers are both assigned below, and
    # `dissolved` carries the turns that genuinely keep none.
    result.unclusterable = [t.turn_id for t in soft + absent]

    if not high:
        # Nothing can be clustered, so nothing can be assigned either — there are no
        # centroids and no labelled diarization to overlap against. Say so rather than
        # inventing SPEAKER_00 for turns that were never compared to anything.
        result.method = "none(no-embeddings)"
        return result

    def finish(labelled: dict[str, str], centroids: dict[str, list[float]]) -> ClusterResult:
        """Steps 7–9, shared by every exit that produced at least one label."""
        result.labels = dict(labelled)
        result.assigned_by_cluster = len(labelled)

        for turn in soft:
            name = _nearest_centroid(turn.embedding or [], centroids)
            if name is not None:
                result.labels[turn.turn_id] = name
                result.assigned_soft_by_centroid += 1

        if absent:
            diarization = _build_diarization(
                [(t, result.labels[t.turn_id]) for t in turns if t.turn_id in result.labels]
            )
            for turn in absent:
                name = _speaker_by_overlap(turn.start, turn.end, diarization)
                if name is not None:
                    result.labels[turn.turn_id] = name
                    result.assigned_by_overlap += 1

        # What actually ended up with no label is the handler's `unattributed` count.
        # `unclusterable` deliberately means something else — "took no part in DECIDING the
        # speaker set" — and is set before assignment for exactly that reason.
        result.num_speakers = len(set(result.labels.values()))
        return result

    vectors = [t.embedding or [] for t in high]

    if len(high) == 1:
        centroids = {"SPEAKER_00": _normalise(vectors[0])}
        result.num_speakers = 1
        result.k_selected = 1
        result.method = "single(n=1)"
        result.single_speaker_detected = True
        return finish({high[0].turn_id: "SPEAKER_00"}, centroids)

    # 2. ONE distance matrix over the FULL high set, shared by everything below — including
    #    outlier removal, which used to run its own identical O(n²·256) sweep here.
    #
    #    `_distance_matrix` was introduced to stop the k sweep recomputing distances, but
    #    `_outlier_mask` was left out of it because it runs first and over a different set: the
    #    matrix at step 3 was built over `clean_vectors`, which does not exist yet. Building over
    #    `vectors` and SLICING for the clean set gives both consumers the same numbers from one
    #    sweep. Measured at n=400, the duplicate sweep was 2.16 s of a 6.45 s run — a third of
    #    the time, and more than the shared matrix itself.
    full_dist = _distance_matrix(vectors)

    #    Outliers out BEFORE the dendrogram, then back in at step 7.
    keep_mask, n_removed = _outlier_mask(
        vectors,
        percentile=cfg.outlier_global_percentile,
        max_fraction=cfg.max_outlier_fraction,
        dist=full_dist,
    )
    result.outliers_removed = n_removed
    clean_idx = [i for i, keep in enumerate(keep_mask) if keep]
    outlier_idx = [i for i, keep in enumerate(keep_mask) if not keep]
    clean_vectors = [vectors[i] for i in clean_idx]

    # 3. The clean set's matrix is a SLICE of the one above, not a second sweep. The
    #    agglomeration, the single-speaker mean and all 49 candidate silhouettes read these
    #    same numbers, so each pair's cosine is computed once per run instead of ~50 times.
    #    That is what took the node from 269 s (timing out on a 61-minute asset) to seconds;
    #    see _distance_matrix.
    dist = [[full_dist[i][j] for j in clean_idx] for i in clean_idx]

    #    One agglomeration; every k and every merge height come from it.
    labels_by_k, heights = _agglomerate_all(clean_vectors, dist=dist)

    # 4. Single speaker? Decide before enumerating, or scoring invents structure.
    is_single, final_height, mean_pairwise = _detect_single_speaker(
        heights, clean_vectors, cfg, dist=dist
    )
    if is_single:
        centroids = {
            "SPEAKER_00": _trimmed_centroid(
                clean_vectors,
                trim_percentile=cfg.centroid_trim_percentile,
                min_turns_for_trim=cfg.min_turns_for_trim,
            )
        }
        result.num_speakers = 1
        result.k_selected = 1
        result.method = "single_speaker(auto)"
        result.selection_reason = (
            f"single_speaker_auto  Z={final_height:.4f}  mean_d={mean_pairwise:.4f}"
        )
        result.single_speaker_detected = True
        labelled = {high[i].turn_id: "SPEAKER_00" for i in clean_idx}
        result.assigned_outlier_by_centroid = len(outlier_idx)
        labelled.update({high[i].turn_id: "SPEAKER_00" for i in outlier_idx})
        return finish(labelled, centroids)

    # 5. Forced k, or the dual selection.
    if cfg.num_speakers is not None:
        k_best = max(1, min(cfg.num_speakers, len(clean_vectors)))
        method = f"ahc(maxclust={k_best},user_override)"
        result.selection_reason = "user_override"
        labels = labels_by_k[k_best]
    else:
        k_best, reason, scores, unreliable = _select_k(clean_vectors, labels_by_k, cfg, dist=dist)
        result.scores = scores
        result.unreliable = unreliable
        result.selection_reason = reason
        # m2cv6's literal, two spaces included: it is surfaced as
        # `clustering_method` in the transcript and diffed against m2cv6's.
        method = f"ahc(k_enum  k={k_best})"
        labels = labels_by_k[k_best]

    # 6. Relabel, dissolving clusters too small to be a speaker.
    surviving: dict[int, list[int]] = {}
    for position, label in enumerate(labels):
        surviving.setdefault(label, []).append(position)
    real = {
        label: members
        for label, members in surviving.items()
        # ANDed, so the effective floor is max(min_cluster_size, min_turns_per_speaker) — see
        # `min_cluster_size`. Kept as two names because they come from m2cv6's config, not because
        # they do two different things here.
        if len(members) >= cfg.min_cluster_size and len(members) >= cfg.min_turns_per_speaker
    }
    if not real:
        # Every candidate cluster was too small to be a speaker. Falling through would
        # return zero labels for an asset that demonstrably contains speech, so treat the
        # whole clean set as one speaker and say so in `method`.
        real = {0: list(range(len(clean_vectors)))}
        method += " → 1(all clusters below floor)"

    # Stable, deterministic naming: earliest start time first, so SPEAKER_00 is whoever
    # spoke first. An arbitrary label order would make two runs of the same asset
    # disagree for no reason — `collect-entities` keys personas on {assetId}:{speaker_id},
    # so a label that moved would mint a second persona for one voice.
    ordered = sorted(real.items(), key=lambda kv: min(high[clean_idx[p]].start for p in kv[1]))

    labelled: dict[str, str] = {}
    centroids: dict[str, list[float]] = {}
    for new_id, (_label, members) in enumerate(ordered):
        name = f"SPEAKER_{new_id:02d}"
        for position in members:
            labelled[high[clean_idx[position]].turn_id] = name
        centroids[name] = _trimmed_centroid(
            [clean_vectors[p] for p in members],
            trim_percentile=cfg.centroid_trim_percentile,
            min_turns_for_trim=cfg.min_turns_for_trim,
        )

    # 6b. Record the members of a DISSOLVED cluster, so downstream can tell them apart from
    # turns that were never clustered at all.
    #
    # Derived from what actually got labelled rather than from the label sets: the
    # "all clusters below floor" fallback above replaces `real` with a synthetic `{0: ...}`,
    # whose key can collide with a genuine cluster label. Comparing label sets reported two
    # turns dissolved on that path when the fallback had in fact labelled every one of them.
    #
    # They are deliberately NOT relabelled here. `build-diarization-output` documents the case
    # that forbids it: on one programme the dissolved cluster was a 4.98 s continuity announcer,
    # a genuinely different person, and attributing him to a surviving centroid would be "a
    # confident wrong answer where blank was merely incomplete". That judgement stands.
    #
    # What was wrong is that the distinction was not *reported*. A dissolved member is not a
    # turn with no evidence — it has a real embedding and it clustered AWAY from every speaker
    # that survived the floor. A turn with no embedding carries no such evidence. Collapsing
    # both into "unlabelled" let `_fill_short_unlabelled` treat a dissolved turn as a
    # backchannel and hand it the time-adjacent speaker's identity, which is the one outcome
    # the duration bound exists to prevent — it just never fired for a SHORT dissolved turn,
    # and a minor speaker's interjections are short by definition.
    result.dissolved = [
        high[clean_idx[position]].turn_id
        for position in range(len(clean_vectors))
        if high[clean_idx[position]].turn_id not in labelled
    ]

    # 7. The removed outliers come back, to the nearest centroid.
    for i in outlier_idx:
        name = _nearest_centroid(vectors[i], centroids)
        if name is not None:
            labelled[high[i].turn_id] = name
            result.assigned_outlier_by_centroid += 1

    result.k_selected = k_best
    result.method = method
    return finish(labelled, centroids)

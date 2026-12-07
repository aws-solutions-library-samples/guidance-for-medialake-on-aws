"""``face-cluster`` — two-tier merge through a transient per-run collection.

Groups tracks that are the same person, and emits cluster ids that are **stable within
the run**. That stability is load-bearing: the cluster id is the join key across
``face-cluster`` → ``face-name`` → ``face-suggest`` → ``face-resolve``, and it is what
makes the mint idempotency key work — a retried ``face-resolve`` chunk converges on the
same entity only because the cluster it derives from has the same id.

**It writes no DynamoDB rows, and it has nowhere to write them.** A pipeline node's
only ``dynamodb:*`` grant is the pending-jobs table, which holds Step Functions task
tokens. That constraint happens to be correct here: a cluster id is run-scoped
workflow state with no meaning once the run ends, so it belongs in the run
artifact and nowhere else.

**The transient collection is a sandbox, and it is the only place a pipeline role may
write vectors.** It is ``{prefix}-{env}-ft-run-{tenant_hash8}-{run}``, opened
through ``POST /entities/faces/transient-collections {scope: run}`` (the entities domain
creates it and registers it for teardown), indexed with one crop per track best-frame,
searched, then deleted through ``DELETE /entities/faces/transient-collections/{id}`` in
this node's own terminal step. The ``ft-run-`` infix and the tenant hash keep the
pipeline's grant on its own tenant's sandboxes and off every persistent collection. A
killed run's open collection is reaped by the entities sweeper after 24 hours. A tenant
whose face switch is ``off`` gets ``skipped: faces_off`` and an empty clusters artifact.

**Two tiers, because one is not enough.** A single strong similarity is trustworthy and
a single weak one is not — but several weak observations of the same pair are, and a
one-tier design has to choose between losing those (one person becomes several clusters)
and merging on noise (two people become one).

**And a third requirement, on the GROUPS rather than the pair (1.1.2).** Both tiers ask
about one pair of tracks, and nothing asked whether the group the merge produces is
coherent — so one strong-but-wrong similarity fused two identities permanently. Measured
on 2118 real tracks of a 55-minute drama, labelled at crop level by
``RecognizeCelebrities``, exactly three groups each held two actors: 570 tracks that were
440 of the lead plus 47 of a second actor, 142 that were 99 of one actress plus 36 of
another, and 111 that were two more. The consequence was not a cosmetic one — the
142-track group was named after its MINORITY, so an actress with 98 s of screen time went
unnamed for the whole programme.

``cohesion_coverage`` requires qualifying edges to reach half of the smaller group's
tracks before two groups become one. All three mixed groups separate: weighted purity
goes from 91.2% to 99.9% and the contaminated-group count from three to one. The
threshold is swept and calibrated in ``tracking/scene-ops/calib_linkage.py``; nothing
below 50% separates anything, because the wrong merges are densely bridged rather than
hanging off a single edge.

What it does NOT do: a LONE track still joins any group on one edge, since one track can
supply only one bridge. At 50% the requirement exceeds a single edge only once the
smaller group holds three tracks. A stray background face with one strong match is
therefore still absorbed.

**The same graph now gives the same groups on every run (1.1.3).** 1.1.2 tried the
qualifying pairs in the order its observations were sorted, which is by Rekognition
``FaceId`` — fresh random uuids on every run. The guard compares groups, and in an
unlucky order one actor's tracks join another's group one at a time, as singletons that
need a single edge, before their own group exists to be compared. Two live runs of the
same episode came out one each way: one kept every actor apart, the next fused the second
actor into the lead (63 tracks) and one actress into another (37 tracks), so neither of
them was named anywhere. Replayed over the captured graph, 17 of 30 random orders fused
each pair.

So the merge now asks the layer for ``cohesion_order="shared_neighbours"`` — pairs are
tried by how many neighbours their two tracks share, which lets each person's group form
before a cross edge is tried, and depends on the graph alone — and for
``cohesion_both_sides=True``, which asks the larger group for the same coverage, so one
track holding crops of two people cannot bridge two whole groups from one side. Replayed
over three captured graphs of the episode (two runs at MaxFaces 20, one of them again at
MaxFaces 60), 10 shuffled orders each, every graph gave one result regardless of order:
743 groups, none holding two actors. At MaxFaces 20 purity is 1.000 and completeness
0.998, against 0.999 and 0.997 for the one lucky order 1.1.2 was calibrated on. The
groups 1.1.3 adds are unnamed background faces of 3-8 tracks.

**A crop must be shown to hold its own subject, not assumed to (1.1.1).**
``IndexFaces`` is called with ``MaxFaces=1``, so it stores whichever face in the crop is
largest. 1.1.0 claimed to discard crops holding a second comparable face; it did not, and
could not — its gate searched the SAME track's best frames for a rival detection, and a
track is a temporal chain of one face holding at most one detection per frame. Measured
on a 53-minute drama, it fired on **0 of 2118** tracks while **1431 of 2118 (68%)** had a
best frame on a frame shared with another track, the busiest holding 93 of them. The
result was one cluster with **1410 of 2118 tracks** — 46% of the programme's runtime
attributed to a single person — because a neighbour's vector enrolled under this track's
id matches its real owner's other tracks at genuinely high similarity, and a strong edge
chains two people together permanently.

Three layers now stand where one assumption did:

1. **Before the call**, a frame is refused when another TRACK's detection on it both
   intersects the padded rectangle this crop will be cut with and reaches
   :data:`CROP_SECONDARY_FACE_AREA_RATIO` of this face's area — 339 of 4189 frames
   (8.1%) on that material.
2. **After the call**, the box ``IndexFaces`` returns must be the subject's: centred
   inside where this face is known to sit in its own crop, and large enough that it
   cannot be background whose real subject went undetected. A crop that fails is
   counted and left unattributed.
3. **``QualityFilter="MEDIUM"``** on the index itself, as the reference's sandbox uses.

No layer may empty the pool. The gate alone would leave 179 tracks with no crop at all,
and an unindexed track cannot be clustered — trading the blob for 179 more singletons.
Such a track keeps its least contaminated frame instead, and layer 2 is what makes that
safe: those crops' intruders run to 71x the subject's area, so some will index the wrong
face, and refusing to ATTRIBUTE it is what keeps the error out of the merge.

**Index everything, then search by face id — not search-by-image, crop by crop.** The
first version of this node walked the tracks once, and for each crop searched the
collection with the crop's BYTES and then indexed it. That ordering was forced: the
search had to precede the index or the crop would match itself at 100%. Being forced, it
was also strictly sequential, and the work is ~2 Rekognition round-trips per crop —
so the invocation's wall time was ``2 × 3 × track_count × latency`` with nothing able to
overlap.

That is not a tuning problem, it is a ceiling. The original cost model assumed 15–40 clusters
per broadcast hour; a 53-minute drama sampled at 1 fps produced **1,773 tracks**, because
fast cutting (1,026 cuts) bounds a track to two or three frames. 2,958 crops at ~1.6 s
each is ~79 minutes of sequential work against Lambda's 15-minute hard ceiling — the node
timed out three times having got through under a fifth of the crops. `face-resolve` was
split out and chunked for exactly this reason; clustering cannot be chunked the
same way, because comparing tracks against each other is the entire point and a chunk
boundary would hide the pairs that straddle it.

So the dependency is removed instead of parallelised around:

1. **Index** every crop, concurrently. Order is irrelevant — a collection is a set.
2. **Search** by ``FaceId``, concurrently, against the now-complete collection.

``SearchFaces`` (by face id), not ``SearchFacesByImage``. It needs no image bytes, so
crops are freed as soon as they are indexed instead of being held for a second pass; it
re-uses the vector ``IndexFaces`` already computed instead of paying for a second face
detection per crop; and it cannot fail on detectability, which was the failure mode that
made the by-image search unreliable here in the first place. ``IndexFaces`` becomes the
single detectability gate — a crop it will not accept is never searched, rather than
being searched and rejected one call later.

Self-matches need no ordering trick: ``merge_clusters`` refuses any observation whose two
tracks are the same, which covers both "the query found itself" and "two crops of one
track found each other". That rule was always there — the sequential ordering was
belt-and-braces on top of it.

"""

from __future__ import annotations

import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import (  # noqa: E402
    ArtifactReference,
    read_artifact,
    write_artifact,
)
from node_middleware.faces import (  # noqa: E402
    COHESION_ORDER_SHARED_NEIGHBOURS,
    CROP_SECONDARY_FACE_AREA_RATIO,
    SANDBOX_MERGE_COHESION,
    SANDBOX_MERGE_SIMILARITY,
    SANDBOX_SEARCH_THRESHOLD,
    SANDBOX_WEAK_CORROBORATION,
    cluster_is_recurring,
    config_int,
    config_number,
    merge_clusters,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_CLUSTERS_BUILT = "FACE_CLUSTER_CLUSTERS_BUILT"

#: How the cohesion guard tries pairs and whom it asks (1.1.3). Constants rather than
#: parameters for the reason 1.1.2 gives for the coverage: a new parameter is a minor.
COHESION_ORDER = COHESION_ORDER_SHARED_NEIGHBOURS
COHESION_BOTH_SIDES = True

#: Crops indexed per track. More than one because a single crop of a person turning
#: their head is a poor probe for the same person facing the other way; a small number
#: because each is a billable IndexFaces plus a SearchFaces.
CROPS_PER_TRACK = 3

#: Fixed crop padding. Fixed rather than adaptive so two crops of the same
#: person from different frames are framed comparably — a variable margin changes the
#: vector, which is the one thing this step is comparing.
CROP_PADDING = 0.25

#: Rekognition round-trips in flight at once. The workload is entirely latency-bound —
#: 346 MB of a 4096 MB profile was in use when this node was still timing out — so
#: concurrency, not memory or CPU, is what brings ~79 minutes of serial calls inside the
#: 15-minute ceiling.
#:
#: 16 rather than "as many as possible": at ~600 ms per call this offers ~27 TPS against
#: default per-account limits of 50 TPS for both ``IndexFaces`` and ``SearchFaces``, so
#: the node stays a well-behaved single tenant of an account-wide quota it shares with
#: every other concurrent execution. Adaptive retry (see :func:`_rekognition`) absorbs
#: what throttling remains.
CLUSTER_CONCURRENCY = 16

#: Matches returned per search. Above the ~10 of the by-image design because a lead
#: actor in a fast-cut drama has hundreds of mutually-matching crops and a few of these
#: slots go to their own track, which is filtered out. Union-find only needs the pairs to
#: be CONNECTED, not enumerated, so this is a sampling width rather than a limit on
#: recall.
SEARCH_MAX_FACES = 20

#: Minimum share of a crop's area the indexed face must cover to be accepted as that
#: crop's subject (1.1.1). The crop gives its subject ``1 / (1 + 2 * CROP_PADDING)`` of
#: each edge — 44.4% of the area at padding 0.25 — so this allows a 2x dilution for a
#: tighter re-detection box and another 2x of margin on top. A "largest face" below it
#: is crop BACKGROUND whose real subject Rekognition did not detect; attributing it
#: would put a stranger's vector behind this track's id.
MIN_SUBJECT_CROP_SHARE = (1.0 / (1.0 + 2 * CROP_PADDING)) ** 2 / 4

#: There is deliberately no tolerance on the centre check below.
#:
#: The subject occupies ``1 / (1 + 2 * CROP_PADDING)`` of each edge of its crop — two
#: thirds at padding 0.25 — so any tolerance expressed as a fraction of that rectangle
#: reaches the crop's edge almost immediately: 0.25 of it expands the box to the whole
#: crop and the check can then never refuse anything. Position is the only positional
#: discriminator available (``MaxFaces=1`` returns one face, so there is nothing to
#: compare its area against), and a slack one is not a check.
#:
#: Nor is tolerance needed. Two detectors disagree about a face's EXTENT, not about
#: where the face is: a box drawn tighter or looser around the same face still has its
#: centre inside the face. If a systematic offset does push a subject's centre outside
#: its tracked box, the crop is refused rather than misattributed, the track keeps its
#: other crops, and ``foreign_subject_crop_count`` is where that shows up.


@dataclass(frozen=True)
class _Crop:
    """Crop bytes plus where its subject sits inside them, in crop coordinates."""

    data: bytes
    subject: tuple[float, float, float, float]


@dataclass(frozen=True)
class _CropCounts:
    """What happened to a track's crops (1.1.1).

    Every one of these is a crop that did NOT become clustering evidence, and the
    reason differs: ``contaminated`` was refused before the call and cost nothing,
    ``foreign`` was indexed and then not attributed, ``unsearchable`` Rekognition would
    not accept at all, and ``fallbacks`` is how often the gate would have starved a
    track. A run whose clusters look thin or thick is explained by these four numbers.
    Three of them reach the journal event only; see the note at the handler's return.
    """

    contaminated: int
    fallbacks: int
    unsearchable: int
    foreign: int


@dataclass(frozen=True)
class _IndexedCrop:
    """A crop that Rekognition accepted, and the track it came from."""

    face_id: str
    track_id: str


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Cluster tracks through a transient collection and write the ``cluster`` artifact.

    Returns:
        NodeOutput with ``clusters`` (the artifact reference), ``cluster_count``,
        ``recurring_cluster_count``, ``track_count``, ``transient_collection_id`` and
        ``unsearchable_crop_count``. The crop gate's own tallies go to the journal
        event, not the output — see the note at the return statement.

    Raises:
        ValueError: on a missing asset id or track artifact.
        RuntimeError: when the imaging layer is absent.
    """
    log = ctx.logger or logger
    config = ctx.config
    data = inputs.data or {}

    asset_id = _resolve_asset_id(config, data)
    tracks_reference = _resolve_reference(config.get("tracksArtifact") or data.get("tracks"))
    frames_reference = _resolve_reference(config.get("framesArtifact") or data.get("frames"))

    tracks = list(read_artifact(ctx.s3.client, tracks_reference))
    if not tracks:
        # A real artifact with zero tracks is "this asset has no faces in it", which is
        # a legitimate result — not an error. Downstream stages see zero clusters.
        return _empty_output(ctx, asset_id, log=log)

    frame_keys = _frame_key_index(ctx, frames_reference)
    imaging = _load_imaging()
    rekognition = _rekognition(ctx)

    # 1.2.0: the per-run collection is opened (created and registered for teardown) by
    # the entities domain, never by this node (person-faces, AGENTS.md rule 17).
    try:
        collection_id = _open_collection(ctx)
    except FacesOff:
        log.info(
            "face-cluster: the tenant's face switch is off; nothing is clustered",
            extra={"asset_id": asset_id, "tenant_id": ctx.tenant_id},
        )
        return _empty_output(ctx, asset_id, log=log, skipped=SKIPPED_FACES_OFF)
    frames_bucket = str(config.get("framesBucket") or data.get("bucket") or ctx.data_bucket)

    observations: list[tuple[str, str, float]] = []
    crop_counts = _CropCounts(contaminated=0, fallbacks=0, unsearchable=0, foreign=0)
    crops_per_track = config_int(config, "cropsPerTrack", CROPS_PER_TRACK, minimum=1)
    concurrency = config_int(config, "concurrency", CLUSTER_CONCURRENCY, minimum=1)
    # Resolved ONCE and used by both the SearchFaces call and merge_clusters. They must
    # agree: the search decides what the merge is even allowed to see.
    search_threshold = config_number(config, "searchThreshold", SANDBOX_SEARCH_THRESHOLD)

    try:
        indexed, crop_counts = _index_all_crops(
            ctx,
            tracks,
            frame_keys,
            frames_bucket,
            imaging,
            rekognition,
            collection_id,
            crops_per_track=crops_per_track,
            concurrency=concurrency,
            log=log,
        )
        observations = _search_all_crops(
            rekognition,
            collection_id,
            indexed,
            concurrency=concurrency,
            match_threshold=search_threshold,
        )
    finally:
        # The terminal step, and it runs on the failure path too: a leaked collection
        # holds face vectors, so it is a privacy liability rather than a cost one.
        #
        # 1.2.0: deleted (and deregistered) through the entities route. An invocation
        # KILLED by timeout or OOM skips this; the entities sweeper's hour-aware rule reaps
        # an open `scope: run` collection once it is 24 hours old (person-faces).
        _close_collection(ctx, collection_id, log=log)

    merges = merge_clusters(
        [str(track["track_id"]) for track in tracks],
        observations,
        strong_threshold=config_number(config, "mergeSimilarity", SANDBOX_MERGE_SIMILARITY),
        weak_threshold=search_threshold,
        weak_corroboration=config_int(
            config, "weakCorroboration", SANDBOX_WEAK_CORROBORATION, minimum=1
        ),
        # Opting into the cohesion guard, which the layer leaves OFF by default (1.1.2).
        # Deliberately not a config parameter: a new knob is a surface change, a minor,
        # and a minor obliges every shipped template to cut a release — three of which
        # carry a pin_reason that would hold them on this node's defective version
        # indefinitely. The value is calibrated rather than preferred, so there is
        # nothing for an operator to tune yet; a knob can be a later minor if there is.
        cohesion_coverage=SANDBOX_MERGE_COHESION,
        # 1.1.3: the result must not depend on the order the observations arrive in,
        # which follows random FaceIds, and a one-track bridge must not pass the guard.
        # Opted into here for the same reason the guard itself is: the layer's defaults
        # keep every earlier node version's output unchanged. See the module docstring.
        cohesion_order=COHESION_ORDER,
        cohesion_both_sides=COHESION_BOTH_SIDES,
    )

    by_track = {str(track["track_id"]): track for track in tracks}

    rows = []
    for index, group in enumerate(merges.groups):
        members = [by_track[track_id] for track_id in group]
        rows.append(
            {
                # Cluster ids are positional within the run and stable because
                # merge_clusters orders groups by first appearance. Anything derived
                # from iteration order would break the mint key on a retry.
                "cluster_id": f"cl-{index:04d}",
                "track_ids": list(group),
                "track_count": len(group),
                "total_screen_time_ms": sum(
                    int(track.get("screen_time_ms") or 0) for track in members
                ),
                "frame_start": min(int(track.get("frame_start") or 0) for track in members),
                "frame_end": max(int(track.get("frame_end") or 0) for track in members),
                # WHEN the person is actually on screen, not merely the span they are
                # somewhere inside (1.1.0).
                #
                # `frame_start`/`frame_end` above are a BOUNDING BOX over the member
                # tracks, and on real material they overstate presence badly: measured on
                # a 719 s programme, one cluster spanned 549 s while its tracks covered
                # 235 s (42.8%), and another spanned 349 s for 22 s of presence — 6.3%.
                # Anything that correlates this cluster to a timeline by the span alone
                # therefore claims the person is in footage they never appear in, and
                # claims it plausibly. On that same programme, correlating three named
                # actors to ten scenes gave 21 scene-person links by span against 13 by
                # real presence: 8 of 21 false.
                #
                # Computed HERE because this is the only place the member tracks are in
                # hand; a later node would have to be handed the tracks artifact a second
                # time to recover what was discarded on this line.
                "frame_intervals": _merge_frame_ranges(members),
                "recurring": cluster_is_recurring(len(group)),
                "best_frames": _cluster_best_frames(members),
            }
        )

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="cluster",
        items=rows,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
    )

    recurring = sum(1 for row in rows if row["recurring"])
    log.info(
        JOURNAL_CLUSTERS_BUILT,
        extra={
            "journal_event": JOURNAL_CLUSTERS_BUILT,
            "asset_id": asset_id,
            "cluster_count": len(rows),
            "recurring_cluster_count": recurring,
            "track_count": len(tracks),
            "observation_count": len(observations),
            "contaminated_crop_count": crop_counts.contaminated,
            "fallback_crop_count": crop_counts.fallbacks,
            "foreign_subject_crop_count": crop_counts.foreign,
            "unsearchable_crop_count": crop_counts.unsearchable,
            # 1.1.3, journal only (a patch adds no output field).
            "cohesion_order": COHESION_ORDER,
            "cohesion_both_sides": COHESION_BOTH_SIDES,
            "clusters_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "clusters": reference.to_payload()["artifact"],
            "cluster_count": len(rows),
            "recurring_cluster_count": recurring,
            "track_count": len(tracks),
            "transient_collection_id": collection_id,
            # Reported rather than only logged: a run where most crops were unsearchable
            # produced clusters from very little evidence, and that is a fact a reviewer
            # of the resulting identities should be able to see without reading logs.
            "unsearchable_crop_count": crop_counts.unsearchable,
            "skipped": "",
            # The crop gate's other three tallies are deliberately NOT here; they go to
            # the journal event only. Adding output fields would make this release a
            # MINOR, and a minor does not flow into a template until that template cuts
            # a release — which would leave the three pipelines whose newest release
            # carries an unrelated `pin_reason` running the defective clustering
            # indefinitely. As a patch inside every template's `~1.1.0`, the fix reaches
            # all of them. Nothing downstream reads these numbers; an operator reading
            # an execution reads the journal.
        }
    )


def _merge_frame_ranges(members: list[dict[str, Any]]) -> list[list[int]]:
    """The member tracks' frame ranges, merged into the cluster's presence (1.1.0).

    ``[[first_frame, last_frame], ...]`` in FRAMES, both ends INCLUSIVE, sorted and
    non-overlapping. Frames rather than seconds because that is the unit a track and a
    cluster already speak; the conversion belongs where the ``frameIntervalSec`` is
    known, which is the node that writes the lane.

    Two ranges merge when they overlap OR when they are merely ADJACENT
    (``next_start <= current_end + 1``). A track ends at the last frame the face was
    seen in, so a track ending at 20 and one starting at 21 are continuous presence
    interrupted only by a shot cut — reporting them as two intervals would be
    arithmetically defensible and would misdescribe the footage. Measured on real
    material this is also what does the work: 96 tracks collapse to 69 intervals, and
    the busiest cluster's 57 tracks to 31.

    No cap and no truncation. The length is proportional to how FRAGMENTED the presence
    genuinely is — 361 bytes for that busiest cluster — and silently dropping intervals
    would reintroduce exactly the overstated-presence defect this field exists to fix,
    in the one direction nobody would check.
    """
    ranges = sorted(
        [int(track.get("frame_start") or 0), int(track.get("frame_end") or 0)] for track in members
    )
    merged: list[list[int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _cluster_best_frames(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Best frames across a cluster's tracks, round-robin.

    Round-robin rather than "top N overall", because the top N of a cluster are usually
    all from its longest track — the same pose, the same second of video. A celebrity
    vote over ten near-identical frames is one datapoint wearing ten hats, so spreading
    across tracks is what makes the datapoint minimum mean anything.
    """
    per_track = [list(track.get("best_frames") or []) for track in members]
    picked: list[dict[str, Any]] = []
    depth = 0
    while True:
        added = False
        for track, frames in zip(members, per_track, strict=True):
            if depth < len(frames):
                picked.append({**frames[depth], "track_id": track["track_id"]})
                added = True
        if not added:
            break
        depth += 1
    return picked


def _track_crops(
    ctx: NodeContext,
    track: dict[str, Any],
    frame_keys: dict[int, str],
    bucket: str,
    imaging: Any,
    frame_tracks: dict[int, tuple[tuple[str, dict[str, Any]], ...]],
    *,
    limit: int,
    log: Any,
) -> tuple[list[_Crop], int, int]:
    """Crops from a track's best frames, contaminated ones skipped (1.1.1).

    Frames are tried in the order :func:`_ordered_frames` gives them: uncontaminated
    and frontal first, uncontaminated next, and only then — if the gate would otherwise
    leave this track with nothing to index — the least contaminated frame it has. Each
    crop carries the sub-rectangle its SUBJECT is expected to occupy, which is what
    :func:`_subject_is_dominant` checks the indexed face against.

    Returns the crops, how many frames were refused as contaminated, and how many
    crops came from the starvation fallback.
    """
    crops: list[_Crop] = []
    ordered, refused, fallbacks_available = _ordered_frames(track, frame_tracks)
    fallbacks_used = 0
    for frame, is_fallback in ordered:
        if len(crops) >= limit:
            break
        frame_index = int(frame.get("frame_index") or 0)
        key = frame_keys.get(frame_index)
        if not key:
            continue
        box = frame.get("box") or {}
        try:
            body = ctx.s3.client.get_object(Bucket=bucket, Key=key)["Body"].read()
            image = imaging.decode(body)
            crops.append(
                _Crop(
                    data=imaging.encode_jpeg(
                        imaging.crop(image, box, padding=CROP_PADDING),
                        quality=imaging.CROP_JPEG_QUALITY,
                    ),
                    subject=_subject_in_crop(box),
                )
            )
            if is_fallback:
                fallbacks_used += 1
        except Exception:  # a single unusable frame must not sink the track
            log.warning(
                "face-cluster: could not cut a crop; using the track's next-ranked frame",
                extra={"track_id": track.get("track_id"), "frame_index": frame_index},
            )
    if refused:
        log.info(
            "face-cluster: skipped crops containing a second comparable face. "
            "IndexFaces acts on the largest face in the image, so such a crop enrols "
            "whichever that is under this track's id",
            extra={
                "track_id": track.get("track_id"),
                "refused": refused,
                "used_fallback": fallbacks_used,
                "fallback_was_needed": fallbacks_available,
            },
        )
    return crops, refused, fallbacks_used


def _ordered_frames(
    track: dict[str, Any],
    frame_tracks: dict[int, tuple[tuple[str, dict[str, Any]], ...]],
) -> tuple[list[tuple[dict[str, Any], bool]], int, bool]:
    """A track's best frames in the order they should be cut, plus what was refused.

    The gate (the crop-isolation rule, and the first implementation that actually reaches
    it): a frame is
    CONTAMINATED when another track's detection on that same frame both intersects the
    padded rectangle this crop would be cut with and reaches
    :data:`CROP_SECONDARY_FACE_AREA_RATIO` of this face's area.

    Both halves are load-bearing. 1.1.0 compared sizes only — and against the wrong
    population, the same track's own best_frames, which hold at most one detection per
    frame, so it never fired once in 2118 real tracks. Fixing only the population and
    keeping a size-only test swaps one failure for another: measured on those tracks a
    size-only rule refuses 2548 of 4189 frames (60.8%) because a frame can hold 93
    distinct tracks and most of them are nowhere near this crop. Requiring intersection
    brings that to 339 (8.1%) — the crops where a second face is genuinely inside the
    rectangle.

    Frontal frames are preferred among the clean ones, as the reference's ``best_faces``
    does, because a 3/4 profile is a poor probe. The track's stored ``pose_ok`` is used
    rather than recomputed: it agreed with ``|yaw|,|pitch| <= 20`` on all 4189 frames.

    **Every gate falls back rather than emptying the pool.** The gate alone would leave
    179 of 2118 tracks with no crop at all, and a track that is never indexed cannot be
    clustered — which would trade the over-merge for 179 more singletons, the same defect
    seen from the other side. Such a track instead keeps its least contaminated frame,
    flagged, and :func:`_subject_is_dominant` is what makes that safe: the fallback crops'
    intruders run to 71x this face's area, so some of them WILL index the wrong face, and
    the post-index check is what refuses to attribute it to this track.
    """
    track_id = str(track.get("track_id"))
    clean: list[tuple[dict[str, Any], bool]] = []
    frontal: list[tuple[dict[str, Any], bool]] = []
    contaminated: list[tuple[float, dict[str, Any]]] = []
    for frame in track.get("best_frames") or []:
        ratio = _intruder_ratio(frame, track_id, frame_tracks)
        if ratio >= CROP_SECONDARY_FACE_AREA_RATIO:
            contaminated.append((ratio, frame))
        elif frame.get("pose_ok") is False:
            clean.append((frame, False))
        else:
            frontal.append((frame, False))
    ordered = frontal + clean
    if ordered:
        return ordered, len(contaminated), False
    # Least contaminated first: the ordering is the only thing that distinguishes a
    # usable fallback from an unusable one.
    return (
        [(frame, True) for _ratio, frame in sorted(contaminated, key=lambda it: it[0])],
        len(contaminated),
        True,
    )


def _intruder_ratio(
    frame: dict[str, Any],
    track_id: str,
    frame_tracks: dict[int, tuple[tuple[str, dict[str, Any]], ...]],
) -> float:
    """Area ratio of the largest FOREIGN face inside this crop's rectangle, 0 if none."""
    box = frame.get("box") or {}
    primary = _area(box)
    if primary <= 0:
        return 0.0
    rect = _padded_rect(box)
    worst = 0.0
    frame_index = int(frame.get("frame_index") or -1)
    for other_id, other_box in frame_tracks.get(frame_index) or ():
        if other_id == track_id:
            continue
        if _intersects(rect, other_box):
            worst = max(worst, _area(other_box) / primary)
    return worst


def _frame_track_boxes(
    tracks: list[dict[str, Any]],
) -> dict[int, tuple[tuple[str, dict[str, Any]], ...]]:
    """``frame_index -> ((track_id, box), ...)`` across EVERY track.

    This index is the whole correction. What else is in a frame is knowable only by
    looking at all the tracks that have a detection there; a single track cannot see its
    own neighbours, which is why 1.1.0's gate was unreachable.
    """
    by_frame: dict[int, list[tuple[str, dict[str, Any]]]] = {}
    for track in tracks:
        track_id = str(track.get("track_id"))
        for frame in track.get("best_frames") or []:
            by_frame.setdefault(int(frame.get("frame_index") or -1), []).append(
                (track_id, frame.get("box") or {})
            )
    return {index: tuple(entries) for index, entries in by_frame.items()}


def _padded_rect(box: dict[str, Any]) -> tuple[float, float, float, float]:
    """The normalised ``(x0, y0, x1, y1)`` rectangle ``imaging.crop`` will cut.

    Mirrors that function's padding and clamping in normalised coordinates, so the gate
    reasons about the rectangle that is actually cut rather than the detection box. The
    clamp matters at the frame edge, where the crop is not centred on the face and the
    expected subject rectangle shifts with it.
    """
    left = float(box.get("Left") or 0.0)
    top = float(box.get("Top") or 0.0)
    width = float(box.get("Width") or 0.0)
    height = float(box.get("Height") or 0.0)
    pad_x = width * CROP_PADDING
    pad_y = height * CROP_PADDING
    return (
        max(0.0, left - pad_x),
        max(0.0, top - pad_y),
        min(1.0, left + width + pad_x),
        min(1.0, top + height + pad_y),
    )


def _intersects(rect: tuple[float, float, float, float], box: dict[str, Any]) -> bool:
    x0, y0, x1, y1 = rect
    left = float(box.get("Left") or 0.0)
    top = float(box.get("Top") or 0.0)
    return (
        left < x1
        and left + float(box.get("Width") or 0.0) > x0
        and top < y1
        and top + float(box.get("Height") or 0.0) > y0
    )


def _subject_in_crop(box: dict[str, Any]) -> tuple[float, float, float, float]:
    """Where this face sits INSIDE its own crop, in crop-normalised coordinates.

    Derived from the clamped rectangle rather than assumed to be centred: a face near a
    frame edge loses padding on that side, so its crop-relative position is not the
    same as a face in open frame. Assuming centring there would reject the subject.
    """
    x0, y0, x1, y1 = _padded_rect(box)
    width = x1 - x0
    height = y1 - y0
    if width <= 0 or height <= 0:
        return (0.0, 0.0, 1.0, 1.0)
    left = float(box.get("Left") or 0.0)
    top = float(box.get("Top") or 0.0)
    return (
        (left - x0) / width,
        (top - y0) / height,
        (left + float(box.get("Width") or 0.0) - x0) / width,
        (top + float(box.get("Height") or 0.0) - y0) / height,
    )


def _subject_is_dominant(
    face_box: dict[str, Any], subject: tuple[float, float, float, float]
) -> bool:
    """Whether the face Rekognition indexed is this crop's SUBJECT.

    Two checks on the box ``IndexFaces`` returns, which is free — it comes back in the
    same response as the face id:

    * **Centre inside the subject's rectangle.** This is the reference's centre-in-cell
      rule applied to a one-cell grid: a re-detection may be tighter or looser than the
      tracker's box, but its CENTRE still falls inside it, while a neighbour's does not.
      Exactly inside — see the note above the constants for why no tolerance is allowed
      here.
    * **Area at least** :data:`MIN_SUBJECT_CROP_SHARE` **of the crop.** The crop
      guarantees its subject ``1 / (1 + 2 * CROP_PADDING)`` of each edge, so no real
      subject is this small. This is the case the centre check cannot see: when the
      subject is not detected at all (too soft, too oblique), the only face returned may
      be a small background one that happens to sit near the middle.

    A crop that fails is counted and left unattributed. Nothing is deleted from the
    collection: the vector is reachable only as a match, and ``_search_all_crops``
    already drops any match whose face id it cannot attribute to a track, so an
    unattributed face cannot influence a merge.
    """
    box = face_box or {}
    try:
        left = float(box.get("Left") or 0.0)
        top = float(box.get("Top") or 0.0)
        width = float(box.get("Width") or 0.0)
        height = float(box.get("Height") or 0.0)
    except (TypeError, ValueError):
        return False
    if width <= 0 or height <= 0:
        return False
    if width * height < MIN_SUBJECT_CROP_SHARE:
        return False
    x0, y0, x1, y1 = subject
    centre_x = left + width / 2
    centre_y = top + height / 2
    return x0 <= centre_x <= x1 and y0 <= centre_y <= y1


def _area(box: dict[str, Any]) -> float:
    try:
        return float(box.get("Width") or 0) * float(box.get("Height") or 0)
    except (TypeError, ValueError):
        return 0.0


def _frame_key_index(ctx: NodeContext, reference: ArtifactReference) -> dict[int, str]:
    return {
        int(row["frame_index"]): str(row["key"])
        for row in read_artifact(ctx.s3.client, reference)
        if "frame_index" in row and row.get("key")
    }


def _index_all_crops(
    ctx: NodeContext,
    tracks: list[dict[str, Any]],
    frame_keys: dict[int, str],
    bucket: str,
    imaging: Any,
    rekognition: Any,
    collection_id: str,
    *,
    crops_per_track: int,
    concurrency: int,
    log: Any,
) -> tuple[list[_IndexedCrop], _CropCounts]:
    """Phase one: cut every track's crops and index them, concurrently.

    One task per TRACK, not per crop. A track's crops are cut in quality-rank order and
    the ambiguous ones skipped, which is inherently sequential within the track — and
    fusing the cut with the index is what lets the crop bytes be freed as soon as they
    have been indexed. Peak crop memory is therefore ``concurrency × crops_per_track``
    crops rather than every crop in the asset, which is the difference between a bounded
    footprint and one that grows with the length of the programme.

    Returns the indexed crops and the crop-level tallies (1.1.1).
    """

    frame_tracks = _frame_track_boxes(tracks)

    def index_track(track: dict[str, Any]) -> tuple[list[_IndexedCrop], _CropCounts]:
        track_id = str(track["track_id"])
        accepted: list[_IndexedCrop] = []
        crops, contaminated, fallbacks = _track_crops(
            ctx,
            track,
            frame_keys,
            bucket,
            imaging,
            frame_tracks,
            limit=crops_per_track,
            log=log,
        )
        counts = _CropCounts(
            contaminated=contaminated, fallbacks=fallbacks, unsearchable=0, foreign=0
        )
        for crop in crops:
            result = _index_tolerant(rekognition, collection_id, crop.data, log=log)
            if result is None:
                counts = replace(counts, unsearchable=counts.unsearchable + 1)
                continue
            face_id, face_box = result
            if not face_id:
                continue
            if not _subject_is_dominant(face_box, crop.subject):
                # The crop's largest face is not this track's face. Counted, not
                # attributed — see `_subject_is_dominant` for why the vector can be
                # left in the collection.
                counts = replace(counts, foreign=counts.foreign + 1)
                log.info(
                    "face-cluster: refused to attribute a crop whose indexed face is "
                    "not its subject (a background face, or the subject went "
                    "undetected and a neighbour won by default)",
                    extra={"track_id": track_id},
                )
                continue
            accepted.append(_IndexedCrop(face_id=face_id, track_id=track_id))
        return accepted, counts

    indexed: list[_IndexedCrop] = []
    totals = _CropCounts(contaminated=0, fallbacks=0, unsearchable=0, foreign=0)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        # `map` rather than `as_completed` for no reason stronger than that it needs no
        # extra bookkeeping. The node's OUTPUT does not depend on this order and must not:
        # `_search_all_crops` keeps the higher similarity per crop pair and sorts what it
        # returns, and `merge_clusters` orders groups by the original track list with a
        # lowest-id-wins representative. Cluster ids are therefore positional in track
        # order however the threads interleave — which is what the mint idempotency key
        # needs, and what the concurrency-invariance test pins.
        for accepted, counts in pool.map(index_track, tracks):
            indexed.extend(accepted)
            totals = _CropCounts(
                contaminated=totals.contaminated + counts.contaminated,
                fallbacks=totals.fallbacks + counts.fallbacks,
                unsearchable=totals.unsearchable + counts.unsearchable,
                foreign=totals.foreign + counts.foreign,
            )
    return indexed, totals


def _search_all_crops(
    rekognition: Any,
    collection_id: str,
    indexed: list[_IndexedCrop],
    *,
    concurrency: int,
    match_threshold: float,
) -> list[tuple[str, str, float]]:
    """Phase two: search every indexed crop against the complete collection.

    One observation per unordered PAIR OF CROPS, keeping the higher similarity of the two
    directions. Searching a complete collection is symmetric — A's search finds B and B's
    finds A — so counting both would double every pair's weak-observation count and halve
    the corroboration bar :func:`merge_clusters` applies. Deduplicating restores exactly
    the one-per-crop-pair semantics the sequential design had, where the later crop of a
    pair was the only one that could see the earlier.

    Distinct crop pairs are still counted separately, which is what the corroboration tier
    needs: three crops of one track weakly matching three of another is up to nine
    observations, and that repetition is the evidence.
    """
    by_face = {crop.face_id: crop.track_id for crop in indexed}

    def search(crop: _IndexedCrop) -> list[tuple[str, str, float]]:
        response = rekognition.search_faces(
            CollectionId=collection_id,
            FaceId=crop.face_id,
            # The CONFIGURED threshold, not the sandbox default. `merge_clusters`
            # filters at `searchThreshold`, so a search pinned to the default silently
            # ignored an operator LOWERING it: matches between the configured floor and
            # the default were never returned, so the merge could not see them and the
            # setting did nothing. Raising it was merely wasteful; lowering it was inert.
            FaceMatchThreshold=match_threshold,
            MaxFaces=SEARCH_MAX_FACES,
        )
        return [
            (
                crop.face_id,
                str(match.get("Face", {}).get("FaceId") or ""),
                float(match.get("Similarity") or 0.0),
            )
            for match in response.get("FaceMatches") or []
        ]

    best: dict[tuple[str, str], tuple[str, str, float]] = {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for results in pool.map(search, indexed):
            for query_face, match_face, similarity in results:
                query_track = by_face.get(query_face)
                match_track = by_face.get(match_face)
                # An unknown face id is the only thing refused here. A crop matching
                # itself, or its own track's sibling crop, yields a same-track pair —
                # and `merge_clusters` already refuses those, so filtering them a second
                # time would just be a branch no test could distinguish.
                if not query_track or not match_track:
                    continue
                pair = (
                    (query_face, match_face)
                    if query_face <= match_face
                    else (match_face, query_face)
                )
                existing = best.get(pair)
                if existing is None or similarity > existing[2]:
                    best[pair] = (query_track, match_track, similarity)
    return [observation for _pair, observation in sorted(best.items())]


def _index_tolerant(
    rekognition: Any, collection_id: str, crop: bytes, *, log: Any = None
) -> tuple[str, dict[str, Any]] | None:
    """Index this crop, or return ``None`` if Rekognition sees no face in it.

    Returns the face id and the BOX Rekognition detected it at (1.1.1) — the box is what
    :func:`_subject_is_dominant` needs, and it arrives in this same response, so getting
    it costs no extra call.

    ``None`` is distinct from ``("", {})``: ``None`` means Rekognition refused the image,
    which is a crop worth counting and reporting; an empty id means the call succeeded
    but returned no face record. Neither is searchable, and the caller separates them so
    ``unsearchable_crop_count`` means what it says.

    Why this happens at all: ``DetectFaces`` on the packed grid and the detection inside
    ``IndexFaces`` are different calls on different images and need not agree. A face
    found at grid scale can be too small, too soft or too oblique to re-detect once cut
    out on its own, and the API answers
    ``InvalidParameterException: There are no faces in the image``.

    Unhandled, that ended a 30-minute execution after detection and tracking had already
    succeeded — the most expensive possible way to discover that one frame of one track
    was unusable. This is the gate for the whole pipeline stage now: a crop that fails
    here is never searched, where the earlier by-image design paid for a search first and
    discovered the same thing one call later.

    Everything else re-raises. A throttle, a permissions failure or a missing collection
    is the RUN's outcome, not one crop's; swallowing those would produce clusters built
    from almost no evidence with nothing to show why.
    """
    try:
        return _index(rekognition, collection_id, crop)
    except Exception as exc:  # noqa: BLE001 - narrowed immediately below
        # botocore synthesises these exception classes at runtime, so the node cannot
        # import the type to catch it. The NAME is the available check; matching on the
        # message would break the first time AWS reworded it.
        if type(exc).__name__ != "InvalidParameterException":
            raise
        if log is not None:
            log.info(
                "face-cluster: skipped a crop Rekognition does not accept as a face. "
                "The grid detection and the per-crop detection are different calls and "
                "need not agree; this costs one crop, not the track.",
                extra={"reason": str(exc)[:200]},
            )
        return None


def _index(rekognition: Any, collection_id: str, crop: bytes) -> tuple[str, dict[str, Any]]:
    """Enrol one crop, returning its face id and detected box (``""`` if no record).

    ``QualityFilter="MEDIUM"``, matching the reference's sandbox (1.1.1). 1.1.0 passed
    ``NONE`` on the reasoning that the crop is single-face by construction, so a filter
    could only reject a legitimate vector. That premise was false: nothing was enforcing
    single-face-ness — the gate meant to do it never fired — and ``NONE`` therefore
    admitted the blurred, oblique, low-confidence crops whose vectors match everything
    weakly, which is what the corroboration tier then treats as evidence.

    This is NOT one of the absolute quality windows removed because they penalised
    some skin tones. Those were brightness and sharpness thresholds measured in the pipeline's own units
    and found to correlate with skin tone. ``QualityFilter`` is Rekognition's own
    detectability judgement on the image it is about to store, applied to every crop
    alike, and the reference keeps it at MEDIUM for the sandbox for this reason.

    ``MaxFaces=1`` still means the LARGEST face wins, which is why the caller checks the
    returned box rather than trusting the crop.
    """
    response = rekognition.index_faces(
        CollectionId=collection_id,
        Image={"Bytes": crop},
        MaxFaces=1,
        QualityFilter="MEDIUM",
        DetectionAttributes=[],
    )
    records = response.get("FaceRecords") or []
    if not records:
        return "", {}
    face = records[0].get("Face") or {}
    return str(face.get("FaceId") or ""), dict(face.get("BoundingBox") or {})


#: ``skipped`` when the tenant's face switch is ``off`` (1.2.0).
SKIPPED_FACES_OFF = "faces_off"

#: The authorizing policy recorded on the transient-collection calls (1.2.0).
POLICY_REF = "faces/transient-cluster@v1"

#: How many times a busy transient collection (being deleted) is asked for again.
_OPEN_ATTEMPTS = 4
_OPEN_BACKOFF_SECONDS = (1.0, 2.0, 4.0)
_sleep = time.sleep


class FacesOff(Exception):  # noqa: N818 - a refusal, not a bug
    """The tenant's face switch is ``off``: the node clusters nothing."""


def _entities_url() -> str:
    url = os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get("ASSET_SERVICE_URL")
    if not url:
        raise RuntimeError(
            "ENTITIES_SERVICE_URL is required: since 1.2.0 the per-run collection is "
            "opened and deleted by the entities domain, which registers it for teardown"
        )
    return url.rstrip("/")


def _run_key(ctx: NodeContext) -> str:
    """The transient key: the node run id in the route's ``[A-Za-z0-9_-]{1,128}``."""
    key = "".join(c for c in str(ctx.node_run_id) if c.isalnum() or c in "-_")[:128]
    if not key:
        raise ValueError(
            "node_run_id yields no usable key characters; two concurrent runs would "
            "cluster into each other's vectors"
        )
    return key


def _error_code(response: Any) -> str:
    try:
        body = response.json() or {}
    except Exception:  # noqa: BLE001 - an unreadable body has no code
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    source = error if isinstance(error, dict) else body
    return str(source.get("code") or source.get("errorCode") or "")


def _open_collection(ctx: NodeContext) -> str:
    """``POST /entities/faces/transient-collections {scope: run}`` → the collection id.

    A 409 ``FACES_OFF`` raises :class:`FacesOff` (the node skips). A 409
    ``TRANSIENT_COLLECTION_BUSY`` (the row is being deleted) is retried. Anything else
    non-2xx raises.
    """
    body = {
        "scope": "run",
        "key": _run_key(ctx),
        "authorization": {"policyRef": POLICY_REF, "runId": ctx.node_run_id},
    }
    url = f"{_entities_url()}/v1/entities/faces/transient-collections"
    for attempt in range(1, _OPEN_ATTEMPTS + 1):
        response = ctx.http.post(url, json=body)
        status = getattr(response, "status_code", 500)
        if status < 300:
            payload = response.json() or {}
            data = payload.get("data") or payload
            collection_id = str(data.get("collectionId") or "")
            if not collection_id:
                raise RuntimeError("the transient-collections route returned no collectionId")
            return collection_id
        code = _error_code(response)
        if status == 409 and code in ("FACES_OFF", "FACES_NOT_PERSISTENT"):
            raise FacesOff(code)
        if status == 409 and code == "TRANSIENT_COLLECTION_BUSY" and attempt < _OPEN_ATTEMPTS:
            _sleep(_OPEN_BACKOFF_SECONDS[min(attempt - 1, len(_OPEN_BACKOFF_SECONDS) - 1)])
            continue
        raise RuntimeError(f"could not open the transient collection (HTTP {status}, {code})")
    raise RuntimeError("could not open the transient collection")


def _close_collection(ctx: NodeContext, collection_id: str, *, log: Any) -> None:
    """``DELETE /entities/faces/transient-collections/{id}``; never masks the run's outcome."""
    try:
        response = ctx.http.delete(
            f"{_entities_url()}/v1/entities/faces/transient-collections/{collection_id}"
        )
        status = getattr(response, "status_code", 500)
        if status >= 300 and status != 404:
            raise RuntimeError(f"HTTP {status} {_error_code(response)}")
    except Exception:  # noqa: BLE001 - never mask the run's real outcome
        log.error(
            "face-cluster: could not delete the transient collection. It holds face "
            "vectors; the entities sweeper reaps an open run collection after 24 hours.",
            extra={"collection_id": collection_id},
        )


def _empty_output(
    ctx: NodeContext, asset_id: str, *, log: Any, skipped: str = ""
) -> NodeOutput:
    """Zero tracks is a real result: this asset has no faces in it (or, ``skipped``, the
    tenant's face switch is off and nothing was clustered)."""
    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="cluster",
        items=[],
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
    )
    log.info(
        "face-cluster: no tracks to cluster — the asset contains no detected faces",
        extra={"asset_id": asset_id, "tenant_id": ctx.tenant_id},
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "clusters": reference.to_payload()["artifact"],
            "cluster_count": 0,
            "recurring_cluster_count": 0,
            "track_count": 0,
            "transient_collection_id": "",
            # Emitted on this branch too (1.1.0), so the output has ONE shape. Zero
            # tracks really is zero unsearchable crops, and a consumer branching on the
            # key's presence should not have to know which branch produced the row.
            "unsearchable_crop_count": 0,
            "skipped": skipped,
        }
    )


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "Missing asset_id: provide 'assetId' in config or wire face-track's output"
        )
    return str(asset_id)


def _resolve_reference(value: Any) -> ArtifactReference:
    if isinstance(value, ArtifactReference):
        return value
    if isinstance(value, dict):
        return ArtifactReference.from_payload(value)
    if isinstance(value, str) and value.strip():
        return ArtifactReference(uri=value.strip())
    raise ValueError(
        "an artifact reference is required (the {uri, sha256, ...} block or a manifest "
        f"s3:// URI); got {type(value).__name__}"
    )


def _rekognition(ctx: NodeContext) -> Any:
    import boto3
    from botocore.config import Config

    injected = getattr(ctx, "rekognition", None)
    if injected is not None:
        return injected
    return boto3.client(
        "rekognition",
        config=Config(
            # Must match the thread count or the connection pool becomes the bottleneck:
            # botocore's default is 10, so 16 threads would spend their time opening and
            # discarding connections beyond the pool rather than making calls.
            max_pool_connections=CLUSTER_CONCURRENCY,
            # Adaptive, not standard: `IndexFaces` and `SearchFaces` share one
            # account-wide TPS quota with every other execution running at the same time,
            # so throttling here is expected rather than exceptional. Adaptive mode
            # rate-limits the client itself on the way in instead of only retrying after
            # the fact, which is what keeps a second concurrent asset from turning both
            # runs into retry storms.
            retries={"max_attempts": 8, "mode": "adaptive"},
        ),
    )


def _load_imaging() -> Any:
    try:
        import imaging  # noqa: PLC0415 - sibling module

        return imaging
    except ImportError as exc:  # pragma: no cover - layer presence is a deploy concern
        raise RuntimeError(
            "face-cluster requires the 'imaging-python' layer (pyvips + numpy) to cut "
            f"single-face crops. A missing layer is a deploy fault. ({exc})"
        ) from exc

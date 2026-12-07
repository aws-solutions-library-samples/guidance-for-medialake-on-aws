"""``face-name`` — celebrity plurality vote, and the lane-ready appearance rows.

**No persistent collection access.** This is the capability boundary that matters: a
deployment can run everything up to and including this node and never touch a tenant's
stored biometrics. ``RecognizeCelebrities`` takes no collection — it is a managed model
over public figures — so appearance analysis is separately authorizable from identity
lookup, which is what makes the three-step deployment posture real rather than a
flag inside one node.

Output is the ``appearance`` artifact: **lane-ready rows without ``personId``**. The
absence is deliberate and it is the ``personId`` correction. ``personId`` is the canonical entity
id, and a cluster id is never one — so this node, which has no way to resolve an
identity, writes no ``personId`` at all rather than writing a run-local cluster id into a
field whose meaning erasure and rollups both depend on. The sparse ``personId``
assignments arrive later, from ``face-suggest``'s identity-overlay artifact.

**The vote has two ways to decide, and both are needed.** A single match at or above
``NAME_VOTE_INSTANT_SCORE`` decides outright — an unambiguous public figure should not
need ten frames, and demanding them would leave a plainly recognisable person unnamed on
short content. Otherwise a plurality needs ``NAME_VOTE_MIN_DATAPOINTS`` counted votes,
which is what stops one lucky frame naming somebody. A tie decides nothing: a tie is
precisely where a person should look, and picking either name would fabricate confidence.

**Until 1.3.1 only one of those two ways could ever run.** ``voteFrames`` was capped at
``NAME_VOTE_MIN_DATAPOINTS``, and reaching that many COUNTED votes out of that many
ASKED frames requires every frame to return a celebrity on the cluster's own face box —
which frames routinely do not. So the plurality tier was unreachable rather than strict,
and the instant tier decided everything: whichever single match scored highest won,
however unrepresentative it was. Measured on a 53-minute drama, a 556-track cluster of
Billy Bob Thornton was named *Juan Gabriel Pareja* because 3 of its first 10 frames
matched Pareja at 97.48, 94.91 and 91.33 and the other 7 matched nobody. Those 10 frames
are the cluster's 10 lowest-id member tracks, so the name of a cluster was effectively
decided by its earliest members. Asked 24 frames it counts 15 matches, 12 Thornton
against 3 Pareja, and both tiers answer Thornton at 99.98.

**And until 1.3.2 the frames it voted on were a biased sample.** 1.3.1 diagnosed the
head bias above — "those 10 frames are the cluster's 10 lowest-id member tracks" — and
answered it by asking more of them. But best frames run in TRACK order, which is
chronological, so any prefix samples a cluster's opening seconds rather than the
cluster; a longer prefix is still a prefix. It was enough where the majority was
overwhelming and not enough where it was merely clear: cl-0074 holds 81 Marta Bellamy
tracks against 25 Maisie Pryor, its first 24 frames run 8 Parker to 4 Bellamy, and the
cluster was named *Maisie Pryor* — leaving an actor with 98 s of screen time unnamed for
the whole programme and adding a cast member to 12 scenes she is not in.
:func:`_spread` now draws the same ``voteFrames`` at an even stride across the whole
list, which costs nothing and makes the sample represent the cluster.

**Two guards stand between one confident frame and a name** (see
:func:`_vote_rules_for`): the instant tier is suppressed when too few of the asked
frames resolved to any public figure, and when a majority is computable and the
strongest match is not in it. Both leave the plurality tier as the only path, so a
thinly-covered or internally-contradicted cluster goes unnamed rather than wrongly
named. Neither changes the shared ``celebrity_vote``.

**In review-gated modes a name here pre-fills the review; it does not skip it**.
``verificationState`` records the difference either way — ``machine_named`` until a human
confirms, and ``human_confirmed`` is unreachable without one.

**A vote counts only the celebrity whose face IS the cluster's face.**
``RecognizeCelebrities`` takes the whole frame and names every public figure in it. A
news frame with a candidate on the screen behind the anchor used to hand the ANCHOR's
cluster a 100-score vote for the candidate, frame after frame — ten "datapoints" that
all agreed and were all about somebody else. Measured on test footage: four clusters voted
for the same public figure at 100 with 10-11 datapoints each; on one of them 29 of its 30
celebrity matches had zero overlap with the cluster's own face box, and another — a
different public figure, correctly recognised on his own face every frame — tied with the
figure standing beside him. So
each frame contributes at most ONE match — the celebrity whose bounding box overlaps the
cluster's box on that frame at ``VOTE_BOX_MIN_IOU`` or better — and a frame with no
usable box contributes none.

**The celebrity calls run concurrently, under a wall-clock budget.** One call per best
frame per cluster is ~2,400 calls on a 244-cluster asset; made one at a time that is
~11 minutes against a 300 s Lambda, and the timeout failed the whole pipeline with no
appearance rows at all. The calls now run on a bounded pool (``voteConcurrency``, sized
well under Rekognition's per-account TPS quota, with adaptive client-side throttling) in
priority order — recurring clusters first, since only those mint identities. When
``voteBudgetSeconds`` runs out no NEW call starts: the clusters already voted keep their
votes, the rest get ``nameSource: none``, and the rows are still written. An unnamed
cluster is still an appearance; a missing artifact is a failed run.

**A face on a screen is not a person in the room (1.4.0).** A named cluster's presence
covers every track of that face, including the ones where the face is shown on a laptop,
a television, a courtroom monitor or a phone. A scene correlated on that presence lists
the person as a participant of a scene they only appear in as a picture — measured on a
53-minute drama, a news reporter seen only on a laptop and an actor seen only on a
courtroom monitor were both listed as cast of scenes they are not in. So when the
``face-track`` artifact is wired (``tracksArtifact``), every member track of a NAMED
cluster is probed once with ``DetectLabels`` on that track's best frame, and a track is
on a screen when :data:`SCREEN_MIN_INSIDE` of its face box lies inside a screen-like
instance (:data:`SCREEN_LABELS`) detected at :data:`SCREEN_MIN_CONFIDENCE` or better.
One frame per track suffices because a track is spatially continuous by IoU: a face that
is inside a screen on its best frame is inside it for the track.

The result is ADDED, never substituted: ``intervals`` keeps its meaning (when the face is
visible) for every consumer that pins it, and each named cluster gains
``intervals_excluding_screens`` and ``screen_track_ids`` beside it. The appearance rows
are unchanged — a face on a screen IS visible, and the lane says when a face is visible.
Both new fields are OMITTED when the check did not run for that cluster, rather than set
equal to ``intervals``: an absent measurement must not look like a taken one. The probe
runs under its own budget after the vote, and a track it never reached counts as NOT on a
screen, so running out of time can only keep a person in a scene, never remove one.

"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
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
    DEFAULT_FRAME_INTERVAL_SEC,
    NAME_VOTE_INSTANT_SCORE,
    NAME_VOTE_MIN_DATAPOINTS,
    NAME_VOTE_MIN_SCORE,
    TRACK_IOU_THRESHOLD,
    BoundingBox,
    celebrity_vote,
    config_int,
    config_number,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_APPEARANCES_BUILT = "FACE_NAME_APPEARANCES_BUILT"

#: Env var gating public-figure naming. Absent reads FALSE everywhere in this
#: codebase, so a deployment that missed the wiring does not silently call a naming API.
ENV_CELEBRITY_NAMING_ENABLED = "FACES_CELEBRITY_NAMING_ENABLED"

#: The segment-grain namespace these rows are written into, by a downstream
#: ``update-asset-metadata`` step at ``grain=segments``. Named here only so the output
#: can say where it is going; this node performs no metadata write of its own — that is
#:, and it is why the write is a node you can see in the DAG.
APPEARANCES_NAMESPACE = "appearances.people"

#: Minimum IoU between a returned celebrity face and the cluster's own face box on that
#: frame for the match to count as a vote for THIS cluster. The same bar face-track uses
#: to say "this detection is the same face as that one" — both boxes are Rekognition
#: detections of one face on one frame, so a true match overlaps far above it (0.82-0.99
#: measured) and a bystander overlaps not at all.
VOTE_BOX_MIN_IOU = TRACK_IOU_THRESHOLD

#: Concurrent celebrity calls. Each call is an S3 read plus ``RecognizeCelebrities``
#: at ~0.25-0.3 s measured, so 8 workers is ~30 TPS — comfortably inside the default
#: 50 TPS account quota with headroom for a second run sharing the account. It also
#: stays within botocore's default 10-connection pool on the shared S3 client.
DEFAULT_VOTE_CONCURRENCY = 8

#: Upper bound on ``voteConcurrency``. Past this the pool outruns both the account TPS
#: quota and the S3 client's connection pool, so more workers only add throttling.
MAX_VOTE_CONCURRENCY = 16

#: Wall-clock seconds, measured from handler entry, after which no new celebrity call
#: starts. Sized for the BACKGROUND profile's 300 s: the middleware's SIGALRM guard
#: fires 30 s before the Lambda deadline, and this leaves the in-flight calls, the
#: artifact write and the output persist ~90 s inside that. A pipeline that shortens the
#: node's timeout must shorten this with it.
DEFAULT_VOTE_BUDGET_SECONDS = 180.0

#: Best frames asked per cluster (1.3.1). It MUST exceed
#: :data:`NAME_VOTE_MIN_DATAPOINTS`, and until 1.3.1 it was equal to it — which made the
#: plurality tier unreachable rather than merely strict. Reaching ``min_datapoints``
#: counted votes out of ``min_datapoints`` asked frames requires EVERY frame to return a
#: celebrity on the cluster's own face box, and frames routinely return none. So the
#: two-tier vote was a one-tier vote in practice: whichever single match scored highest
#: decided, however unrepresentative it was.
#:
#: The version before 1.3.1 named a 556-track cluster of Billy Bob Thornton
#: "Juan Gabriel Pareja". Its first 10 best frames come from its 10 lowest-id member
#: tracks, which were the foreign ones; 3 of those 10 returned a match, all Pareja, and
#: the instant tier took the highest at 97.48. Asked 24 frames the same cluster counts
#: 15 matches — 12 Thornton against 3 Pareja — and BOTH tiers answer Thornton at 99.98.
#:
#: 24 and not 40, measured rather than chosen: the plan is served in priority order
#: under :data:`DEFAULT_VOTE_BUDGET_SECONDS`, and on that asset the budget covers ~750
#: calls. At 24 all 57 recurring clusters are served; at 40 the largest clusters eat the
#: budget and only 39 of 57 are, which trades one wrong name for 18 missing ones.
#:
#: THE COUNT IS NOT WHAT FIXED THE BIAS, AND 1.3.2 IS WHERE THAT IS ADMITTED. "Its
#: first 10 best frames come from its 10 lowest-id member tracks" is a description of a
#: biased SAMPLE, and raising the count only widens the prefix. It sufficed for cl-0002,
#: whose majority is 91% of the cluster, and it did not for cl-0074, whose majority is
#: 76%: asked its first 24 frames that cluster still answered Maisie Pryor over the
#: Marta Bellamy who holds 81 of its 106 labelled tracks. :func:`_spread` draws the same
#: 24 frames across the cluster's span instead, so this number stays a budget decision
#: and stops doubling as a bias remedy it was never able to be.
#:
#: It costs no extra budget. The calls come OUT of the 653-singleton tail, which was
#: absorbing 1183 of 1623 planned calls to produce exactly the one-datapoint instant
#: names the vote's own docstring warns about.
DEFAULT_VOTE_FRAMES = 24

#: Fraction of a cluster's ASKED frames that must return a counted match before the
#: instant tier is allowed to decide (1.3.1).
#:
#: The structural guard behind the frame count. ``voteFrames`` is a calibration; this is
#: the rule that holds when the calibration does not. A cluster most of whose frames
#: resolve to no public figure has not been identified, and the few that did are not
#: evidence about the cluster — they are evidence about whichever faces happened to be
#: recognisable. The misnaming above sat at 3 of 10 = 30% coverage; the same cluster
#: asked 24 frames sits at 62%, and asked 40 at 70%.
#:
#: Below the floor the instant tier is suppressed and the plurality tier is the only way
#: to decide, so a thinly-covered cluster goes unnamed rather than wrongly named.
VOTE_INSTANT_MIN_COVERAGE = 0.5

#: Asked-frame count below which the coverage floor does not apply (1.3.1). Short
#: content is the instant tier's entire reason for existing: a cluster with one or two
#: usable frames and one confident match must still be nameable, and a coverage ratio
#: over so few frames is noise rather than a measurement.
VOTE_COVERAGE_MIN_FRAMES = 4

#: Extra seconds the handler waits for calls already in flight when the budget runs
#: out. Bounded by the client's own read timeout; anything still running after it is
#: abandoned rather than allowed to push the run into the Lambda timeout.
_IN_FLIGHT_GRACE_SECONDS = 15.0

#: ``DetectLabels`` labels whose instances are a screen a face can be shown on (1.4.0).
#: Calibrated on 1,106 named tracks of a 53-minute drama: every true on-screen face there
#: sat inside a ``Monitor`` (a courtroom monitor at 81-84, a news laptop at 97), and the
#: rest of the set covers the same surface under the names Rekognition also uses for it.
#: Both phone spellings are listed because the taxonomy returns either.
SCREEN_LABELS: frozenset[str] = frozenset(
    {
        "Monitor",
        "Screen",
        "TV",
        "Television",
        "Laptop",
        "Computer",
        "Tablet Computer",
        "Mobile Phone",
        "Phone",
        "Cell Phone",
        "Projection Screen",
        "Display",
    }
)

#: Fraction of the FACE box's area that must lie inside a screen instance (1.4.0). Of the
#: face, not of the screen: a face shown on a television fills a small part of it, so a
#: ratio over the screen's area would be small for exactly the true case. 0.8 rather
#: than "any overlap" because a person standing in front of a monitor overlaps it too —
#: their head occludes part of the screen and the two boxes intersect without the face
#: being inside it.
SCREEN_MIN_INSIDE = 0.8

#: Minimum confidence of the screen INSTANCE (not of the label) for it to count (1.4.0).
#: Measured: the two false screens on the calibration asset — a boat's window read as a
#: ``Monitor`` behind two actors, and a ``Mobile Phone`` held up beside a face — scored 59
#: and 57; the four true ones scored 81-97. 75 separates them with margin on both sides.
SCREEN_MIN_CONFIDENCE = 75.0

#: The request shape the calibration above was measured with. ``MinConfidence`` is the
#: LABEL floor the API applies before returning anything and sits below
#: :data:`SCREEN_MIN_CONFIDENCE` so the instance decides, not the label; ``MaxLabels``
#: bounds the response on a cluttered frame without dropping a confident screen, which
#: ranks above the long tail by construction.
SCREEN_DETECT_MIN_CONFIDENCE = 50.0
SCREEN_DETECT_MAX_LABELS = 60

#: Concurrent ``DetectLabels`` calls. The account quota is 50 TPS per operation, the
#: same as ``RecognizeCelebrities``, and the two phases never overlap, so this mirrors
#: :data:`DEFAULT_VOTE_CONCURRENCY` for the same reasons.
DEFAULT_SCREEN_PROBE_CONCURRENCY = 8

#: Wall-clock seconds for the screen probe, measured from when the probe STARTS (1.4.0).
#: The vote already spends up to :data:`DEFAULT_VOTE_BUDGET_SECONDS` plus the in-flight
#: grace, so the two budgets plus their graces stay ~330 s against the node's 450 s
#: timeout. 120 s covers ~1,100 named tracks at the default concurrency with room to
#: spare. A pipeline that shortens the node's timeout must shorten this with it.
DEFAULT_SCREEN_PROBE_BUDGET_SECONDS = 120.0

#: Monotonic clock, a module attribute so a test can drive the budget deterministically.
_clock = time.monotonic

#: Returned by a frame task that never ran because the budget was already spent —
#: distinct from ``None`` (the call ran and failed), because a skipped frame is not a
#: datapoint the vote lost, it is one it was never given.
_SKIPPED = object()


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Vote on each cluster's name and write the ``appearance`` artifact.

    Returns:
        NodeOutput with ``appearances`` (the artifact reference), ``segments_namespace``,
        ``cluster_count``, ``named_count``, ``celebrity_naming_enabled``, the budget
        accounting (``voted_cluster_count``, ``unvoted_cluster_count``,
        ``celebrity_calls``, ``vote_budget_exhausted``), since 1.2.0 the named
        clusters inline as ``named_clusters`` with its ``named_cluster_count``, and
        since 1.4.0 the on-screen check's accounting (``screen_check_ran``,
        ``screen_probe_calls``, ``screen_track_count``,
        ``screen_probe_budget_exhausted``).
    """
    log = ctx.logger or logger
    config = ctx.config
    data = inputs.data or {}
    deadline = _clock() + _vote_budget_seconds(config)

    asset_id = _resolve_asset_id(config, data)
    clusters_reference = _resolve_reference(config.get("clustersArtifact") or data.get("clusters"))
    frames_reference = _resolve_reference(config.get("framesArtifact") or data.get("frames"))
    interval = config_number(
        config,
        "frameIntervalSec",
        config_number(data, "frame_interval_sec", DEFAULT_FRAME_INTERVAL_SEC),
    )

    clusters = list(read_artifact(ctx.s3.client, clusters_reference))
    naming_enabled = _celebrity_naming_enabled(config)

    # Read unconditionally when there are clusters, not just when naming runs (1.3.3):
    # the appearance rows carry TIMES, and they are written whether or not a name was
    # voted — "unnamed clusters are still appearances". Loading the artifact only on the
    # naming path would leave the rows timed by the index-as-seconds guess exactly when
    # celebrity naming is switched off.
    frame_keys: dict[int, str] = {}
    frame_times: dict[int, float] = {}
    if clusters:
        frame_keys, frame_times = _frame_index(ctx, frames_reference)

    # Parsed before any call, like the vote's own settings: a malformed screen setting
    # should fail the run in milliseconds, not after the vote has been paid for.
    screen_enabled = _screen_exclusion_enabled(config)
    screen_concurrency = _screen_probe_concurrency(config)
    screen_budget = _screen_probe_budget_seconds(config)
    tracks_raw = config.get("tracksArtifact")

    tally = _VoteTally()
    screen = _ScreenCheck()
    if clusters and naming_enabled:
        bucket = str(config.get("framesBucket") or data.get("bucket") or ctx.data_bucket)
        concurrency = _vote_concurrency(config)
        # ONE client for both phases. They never overlap, so its pool is sized for the
        # larger of the two, and its adaptive token bucket throttles whichever runs.
        rekognition = _rekognition(ctx, max(concurrency, screen_concurrency))
        tally = _vote_all(
            ctx,
            clusters,
            frame_keys,
            bucket,
            rekognition,
            config,
            concurrency=concurrency,
            deadline=deadline,
            log=log,
        )
        decided = [
            cluster
            for _index, cluster in sorted(enumerate(clusters), key=_cluster_priority)
            if getattr(tally.votes.get(str(cluster["cluster_id"])), "decided", False)
        ]
        if decided and screen_enabled and tracks_raw:
            screen = _check_screens(
                ctx,
                decided,
                _track_index(ctx, _resolve_reference(tracks_raw)),
                frame_keys,
                bucket,
                rekognition,
                concurrency=screen_concurrency,
                deadline=_clock() + screen_budget,
                log=log,
            )

    rows: list[dict[str, Any]] = []
    named = 0
    for cluster in clusters:
        cluster_id = str(cluster["cluster_id"])
        vote = tally.votes.get(cluster_id)
        if vote is not None and vote.decided:
            named += 1
        rows.append(
            _appearance_row(
                cluster,
                vote,
                interval=interval,
                times=frame_times,
                wikidata_qid=tally.wikidata_by_celebrity.get(
                    getattr(vote, "celebrity_id", "") or "", ""
                ),
            )
        )

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="appearance",
        items=rows,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
        model_versions={"rekognition_recognize_celebrities": "aws-managed"},
    )

    voted = len(tally.votes)
    unvoted = len(clusters) - voted if naming_enabled else 0
    log.info(
        JOURNAL_APPEARANCES_BUILT,
        extra={
            "journal_event": JOURNAL_APPEARANCES_BUILT,
            "asset_id": asset_id,
            "cluster_count": len(clusters),
            "named_count": named,
            "voted_cluster_count": voted,
            "unvoted_cluster_count": unvoted,
            "celebrity_calls": tally.calls,
            "vote_budget_exhausted": tally.budget_exhausted,
            "celebrity_naming_enabled": naming_enabled,
            "screen_check_ran": screen.ran,
            "screen_probe_calls": screen.calls,
            "screen_probe_failures": screen.failures,
            "screen_track_count": len(screen.screen_tracks),
            "screen_probe_budget_exhausted": screen.budget_exhausted,
            # Which tracks, and on what: the audit trail for a person who disappears
            # from a scene. Bounded by the tracks actually judged on a screen.
            "screen_tracks": screen.screen_tracks,
            "appearances_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    # Deliberately NOT named `named`: that name already holds the integer count this
    # output also reports as `named_count`, and shadowing it here silently turned a
    # declared integer into a list.
    named_rows = named_clusters(
        clusters, tally, interval=interval, times=frame_times, screen=screen
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "appearances": reference.to_payload()["artifact"],
            # The named clusters INLINE (1.2.0), so `collect-entities` can find-or-create
            # the Person entities: it reads a list from its input and cannot open an
            # artifact. Only the ones a vote decided, so an unidentified recurring face
            # never becomes a Person.
            "named_clusters": named_rows,
            "named_cluster_count": len(named_rows),
            # The namespace a downstream update-asset-metadata step writes these into.
            # This node does not write metadata: exactly two nodes may, and the
            # point is that the write is visible in the DAG.
            "segments_namespace": APPEARANCES_NAMESPACE,
            "cluster_count": len(clusters),
            "named_count": named,
            "celebrity_naming_enabled": naming_enabled,
            # A cluster the budget never reached has nameSource "none" exactly like one
            # the vote declined, so the count is the only place the difference shows.
            "voted_cluster_count": voted,
            "unvoted_cluster_count": unvoted,
            "celebrity_calls": tally.calls,
            "vote_budget_exhausted": tally.budget_exhausted,
            # 1.4.0. Whether the on-screen check ran at all — it needs a decided
            # cluster, the `tracksArtifact` wiring and the per-node switch — so a
            # consumer can tell "nobody was on a screen" from "nobody looked".
            "screen_check_ran": screen.ran,
            "screen_probe_calls": screen.calls,
            "screen_track_count": len(screen.screen_tracks),
            "screen_probe_budget_exhausted": screen.budget_exhausted,
        }
    )


def _appearance_row(
    cluster: dict[str, Any],
    vote: Any,
    *,
    interval: float,
    times: dict[int, float] | None = None,
    wikidata_qid: str = "",
) -> dict[str, Any]:
    """One lane-ready segment row — WITHOUT ``personId``.

    The omission is the ``personId`` correction. ``personId`` means the canonical entity id, and
    a cluster id is never one; writing a run-local cluster id into that field would break
    both erasure (which enumerates by entity) and the rollups (which fold by entity).
    ``clusterId`` is carried instead, as the join key the identity overlay uses to supply
    a real ``personId`` later.
    """
    start_ms, end_ms = _span_ms(cluster, interval=interval, times=times or {})
    payload: dict[str, Any] = {
        "clusterId": cluster["cluster_id"],
        "trackCount": int(cluster.get("track_count") or 0),
        "screenTimeMs": int(cluster.get("total_screen_time_ms") or 0),
        "recurring": bool(cluster.get("recurring")),
        # No personId key at all, rather than an explicit null: the schema treats the
        # field as absent-or-a-real-id, and a null would have to be special-cased by
        # every consumer that reads the lane.
        "nameSource": "none",
    }
    if vote is not None and vote.decided:
        payload["label"] = vote.name
        payload["nameSource"] = "celebrity_vote"
        payload["confidence"] = round(vote.score / 100.0, 4)
        payload["celebrityVote"] = {
            "name": vote.name,
            "score": vote.score,
            "datapoints": vote.datapoints,
            "instant": vote.instant,
            # 1.1.0: the provider's stable id, when the winning match carried one.
            # A NAME is a display string; the ID is the lookup key that lets a
            # naming decision bind durable evidence.
            # Conditional so an id-less vote keeps the exact 1.0.0 payload shape.
            **({"celebrityId": vote.celebrity_id} if vote.celebrity_id else {}),
            # 1.3.0: the provider's own Wikidata item for this figure. Same
            # justification as `celebrityId` above and the same conditional shape:
            # a vote with no Wikidata link keeps the exact 1.2.0 payload. This is a
            # STATED identity a reviewer can check, which a display name is not.
            **({"wikidataQid": wikidata_qid} if wikidata_qid else {}),
        }
    # WHEN the person is on screen, as distinct from the window they are somewhere
    # inside (1.2.0). `timeRange` below is the cluster's BOUNDING span and always has
    # been; on real material it overstates presence by up to 16x (349 s declared for
    # 22 s of footage), so a consumer correlating this row to a timeline by the range
    # alone attributes the person to footage they never appear in.
    #
    # Omitted, never derived from the span, when the upstream cluster carries no
    # `frame_intervals` — i.e. a `face-cluster` older than 1.1.0. Synthesising one
    # interval equal to the span would make an absent measurement look like a taken
    # one, which is the failure this field exists to end.
    intervals = _presence_intervals(cluster, interval=interval, times=times or {})
    if intervals:
        payload["presenceIntervals"] = intervals
    return {
        "timeRange": {
            "start_time": {"value": start_ms / 1000.0, "rate": 1.0},
            "duration": {"value": max(0.0, (end_ms - start_ms) / 1000.0), "rate": 1.0},
        },
        "payload": payload,
    }


def _frame_seconds(index: int, *, interval: float, times: dict[int, float]) -> float:
    """When frame ``index`` was actually shown, in seconds (1.3.3).

    **A frame index is not a frame number, and multiplying it by the sampling interval
    is the bug this function exists to end.** The extractor numbers frames per 300 s
    window and the numbering JUMPS at every window boundary — measured on a 55-minute
    asset, 3280 extracted frames occupy indices 1..3360 with ten 8-wide gaps, so
    ``index x 1 s`` ran up to **80 seconds late** by the end of the programme, drifting
    further the longer the asset:

        index   real timestamp   index x 1 s
            1           0.0 s            0      aligned
          300         299.0 s          299      aligned
          309         300.0 s          308      -8 s
         1795        1754.0 s         1794     -40 s
         3360        3279.0 s         3359     -80 s

    The shot branch is unaffected — it indexes frames POSITIONALLY over the sorted
    listing, so the scene timeline is right and only the face timeline slid. That is
    why the symptom looked like bad identity: a face was attributed to whichever scene
    sat 40 seconds later, so the opening scenes were correct and the closing ones put
    the wrong actors in the wrong rooms. Scored against a reference extraction of the
    same asset, correcting it moved per-scene cast precision from 54.2% to 90.9% and
    recall from 79.3% to 97.6% — more than every clustering and voting fix before it
    combined.

    ``interval`` is still used, for the half-open END of a span: the last frame is on
    screen for one sampling interval. It is no longer used to LOCATE a frame.

    Falls back to ``index * interval`` only when the artifact carried no timestamp for
    that index, which on a well-formed run never happens; the fallback keeps a frame
    timed approximately rather than dropping it.
    """
    stamp = times.get(index)
    return float(stamp) if stamp is not None else index * interval


def _span_ms(
    cluster: dict[str, Any], *, interval: float, times: dict[int, float]
) -> tuple[float, float]:
    """``(start_ms, end_ms)`` for a cluster's outer span, on real timestamps."""
    start = _frame_seconds(int(cluster.get("frame_start") or 0), interval=interval, times=times)
    end = _frame_seconds(int(cluster.get("frame_end") or 0), interval=interval, times=times)
    return start * 1000, (end + interval) * 1000


def _presence_intervals(
    cluster: dict[str, Any], *, interval: float, times: dict[int, float] | None = None
) -> list[list[float]]:
    """``[[start_s, end_s], ...]`` from the cluster's merged frame ranges, or ``[]``.

    Seconds here because the lane is read in seconds, and the conversion belongs where
    the frames artifact is known. Half-open on the end — the last frame's timestamp plus
    one sampling interval — so a one-frame presence is one interval long rather than
    zero.

    The index-to-time mapping comes from the artifact, NOT from arithmetic on the index:
    see :func:`_frame_seconds` for the 80-second drift that cost.
    """
    times = times or {}
    out: list[list[float]] = []
    for entry in cluster.get("frame_intervals") or []:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        start = _frame_seconds(int(entry[0]), interval=interval, times=times)
        end = _frame_seconds(int(entry[1]), interval=interval, times=times)
        out.append([round(start, 3), round(end + interval, 3)])
    return out


def named_clusters(
    clusters: list[dict[str, Any]],
    tally: Any,
    *,
    interval: float,
    times: dict[int, float] | None = None,
    screen: _ScreenCheck | None = None,
) -> list[dict]:
    """The clusters a celebrity vote DECIDED, inline, for `collect-entities` (1.2.0).

    `collect-entities` is the sanctioned find-or-create node and it reads an INLINE list
    from its input — it cannot open an artifact. So the handful of clusters that earned
    a name travel on the output beside the artifact reference, and the artifact stays
    the record of all of them.

    Bounded by how many public figures the vote actually recognised, which is a handful:
    3 of 12 clusters on the reference programme. The unnamed ones are deliberately
    absent rather than included with a null name — `collect-entities` would mint an
    entity for every one of them, and a recurring unnamed face is exactly the thing that
    must NOT become a Person until something identifies it.

    `celebrity_id` is Rekognition's own stable id, and it is the whole point of this
    list: it is a global handle, so a package can declare
    `externalIdTemplate: "{celebrity_id}"` WITHOUT the asset id and converge on one
    Person entity per public figure across the entire library. The name is a display
    string and never the key — two spellings of one actor would otherwise be two people.
    """
    out: list[dict[str, Any]] = []
    for cluster in clusters:
        vote = tally.votes.get(str(cluster["cluster_id"]))
        if vote is None or not getattr(vote, "decided", False):
            continue
        celebrity_id = getattr(vote, "celebrity_id", "") or ""
        out.append(
            {
                "cluster_id": cluster["cluster_id"],
                "celebrity_id": celebrity_id,
                # 1.3.0. Always present so the row has ONE shape, empty when the
                # provider returned no Wikidata link. A template binding it to an
                # external id must therefore treat the empty string as "do not write
                # one" rather than minting `wikidata:`.
                "wikidata_qid": getattr(tally, "wikidata_by_celebrity", {}).get(celebrity_id, ""),
                "name": vote.name,
                "confidence": round(vote.score / 100.0, 4),
                "datapoints": vote.datapoints,
                "screen_time_ms": int(cluster.get("total_screen_time_ms") or 0),
                "recurring": bool(cluster.get("recurring")),
                "intervals": _presence_intervals(cluster, interval=interval, times=times),
                # 1.4.0, and only where the on-screen check covered this cluster.
                # Omitted otherwise rather than copied from `intervals`, so a consumer
                # can tell "no screen found" from "nobody looked" — see
                # `_ScreenCheck.excluding`.
                **(
                    screen.excluding(cluster, interval=interval, times=times or {})
                    if screen is not None
                    else {}
                ),
            }
        )
    return out


@dataclass
class _VoteTally:
    """What the vote reached: per-cluster outcomes plus the budget accounting.

    ``votes`` holds only the clusters the vote actually REACHED. A cluster whose every
    frame was skipped by the budget is absent, not an undecided vote, so the caller can
    count it separately — both render ``nameSource: none``, and the output count is the
    only place the difference between "declined" and "never asked" is visible.
    """

    votes: dict[str, Any] = field(default_factory=dict)
    calls: int = 0
    budget_exhausted: bool = False
    #: ``celebrity_id`` → Wikidata QID, from the provider's own ``Urls`` (1.3.0). Keyed
    #: by the FIGURE rather than by the cluster, because that is what it is a property
    #: of: two clusters that turn out to be the same person resolve to one QID, and a
    #: cluster is not an input to the mapping at all.
    wikidata_by_celebrity: dict[str, str] = field(default_factory=dict)


def _vote_all(
    ctx: NodeContext,
    clusters: list[dict[str, Any]],
    frame_keys: dict[int, str],
    bucket: str,
    rekognition: Any,
    config: dict[str, Any],
    *,
    concurrency: int,
    deadline: float,
    log: Any,
) -> _VoteTally:
    """``RecognizeCelebrities`` over a SAMPLE of every cluster's best frames, then one
    vote each.

    Calls are capped at ``voteFrames`` per cluster, and which frames those are is as
    load-bearing as how many: :func:`_spread` draws them at an even stride across the
    cluster's whole frame list rather than taking the first ``voteFrames`` (1.3.2).
    Best frames run in track order, which is chronological, so a prefix is a sample of
    the cluster's opening and not of the cluster — see :func:`_spread` for the cluster
    that was misnamed by it. The cap is NOT cut short by an instant decision, because
    the datapoint count rides the vote and ``face-resolve`` only trusts a name with
    enough of them.

    Frames are scheduled in cluster-priority order (recurring first, then by track count
    and screen time), so when the budget runs out it is the clusters least likely to
    become identities that go unasked.
    """
    limit = config_int(config, "voteFrames", DEFAULT_VOTE_FRAMES, minimum=1)
    # Parsed before the first call: a malformed threshold should fail the run in
    # milliseconds, not after it has paid for every celebrity call.
    rules = {
        "min_datapoints": config_int(
            config, "voteMinDatapoints", NAME_VOTE_MIN_DATAPOINTS, minimum=1
        ),
        "min_score": config_number(config, "voteMinScore", NAME_VOTE_MIN_SCORE),
        "instant_score": config_number(config, "voteInstantScore", NAME_VOTE_INSTANT_SCORE),
    }

    plan: list[tuple[str, str, Any]] = []
    planned: dict[str, int] = {}
    for _index, cluster in sorted(enumerate(clusters), key=_cluster_priority):
        cluster_id = str(cluster["cluster_id"])
        # A frame whose face box is missing or degenerate is not asked at all: its
        # matches could not be bound to this cluster, so the call would be pure cost.
        # Filtered BEFORE the sample is drawn, so an unusable frame costs the cluster
        # a worse sample rather than a smaller one.
        usable = [
            (key, frame.get("box"))
            for frame in (cluster.get("best_frames") or [])
            if (key := frame_keys.get(int(frame.get("frame_index") or 0)))
            and _box(frame.get("box")) is not None
        ]
        sample = _spread(usable, limit)
        planned[cluster_id] = len(sample)
        plan.extend((cluster_id, key, box) for key, box in sample)

    tally = _VoteTally()
    matches: dict[str, list[tuple[str, float, str]]] = {cid: [] for cid in planned}
    reached: set[str] = set()
    #: Calls that actually RAN per cluster, including the ones that found no celebrity
    #: on the cluster's own face box (1.3.1). The denominator of the coverage floor: a
    #: frame the budget never reached is not evidence of poor coverage, it is an absence
    #: of evidence, so `planned` would be the wrong denominator.
    asked: dict[str, int] = dict.fromkeys(planned, 0)

    pool = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="face-name")
    try:
        futures: list[tuple[str, Future]] = [
            (
                cluster_id,
                pool.submit(
                    _recognize_frame,
                    ctx,
                    rekognition,
                    bucket,
                    key,
                    box=box,
                    deadline=deadline,
                    cluster_id=cluster_id,
                    log=log,
                ),
            )
            for cluster_id, key, box in plan
        ]
        done, _not_done = wait(
            [future for _cid, future in futures],
            timeout=max(0.0, deadline - _clock()) + _IN_FLIGHT_GRACE_SECONDS,
        )
    finally:
        # Never block on a call still in flight: the point of the budget is that the
        # rows get written, and a hung call must not be what stops them.
        pool.shutdown(wait=False, cancel_futures=True)

    for cluster_id, future in futures:
        if future not in done or future.cancelled():
            tally.budget_exhausted = True
            continue
        result = future.result()
        if result is _SKIPPED:
            tally.budget_exhausted = True
            continue
        tally.calls += 1
        reached.add(cluster_id)
        if result is not None:
            # A call that FAILED is not evidence that the frame holds no public figure,
            # so it is excluded from the coverage denominator (1.3.1). An empty list IS
            # such evidence — the call ran and found nobody on this cluster's face box —
            # and counts.
            asked[cluster_id] = asked.get(cluster_id, 0) + 1
        if result:
            # The vote is given exactly the 3-tuple it has always been given, so the
            # shared layer's contract is untouched. The QID is collected HERE, in the
            # main thread as each future is drained, which is why it needs no lock:
            # the worker pool returns values and never writes shared state.
            matches[cluster_id].extend(row[:3] for row in result)
            for row in result:
                celebrity_id, qid = row[2], row[3] if len(row) > 3 else ""
                if celebrity_id and qid:
                    tally.wikidata_by_celebrity.setdefault(celebrity_id, qid)

    for cluster_id, frame_count in planned.items():
        # A cluster with no usable frames was not skipped — there was nothing to ask —
        # so it gets the empty (undecided) vote exactly as before the budget existed.
        if frame_count and cluster_id not in reached:
            continue
        tally.votes[cluster_id] = celebrity_vote(
            matches[cluster_id],
            **_vote_rules_for(
                rules,
                asked=asked.get(cluster_id, 0),
                counted=sum(
                    1
                    for name, score, _cid in matches[cluster_id]
                    if name and score >= rules["min_score"]
                ),
                counted_matches=matches[cluster_id],
                cluster_id=cluster_id,
                log=log,
            ),
        )

    if tally.budget_exhausted:
        log.warning(
            "face-name: the vote budget ran out before every cluster was asked; the "
            "unreached clusters are written unnamed",
            extra={
                "cluster_count": len(clusters),
                "voted_cluster_count": len(tally.votes),
                "celebrity_calls": tally.calls,
                "planned_calls": len(plan),
                "vote_budget_seconds": _vote_budget_seconds(config),
                "vote_concurrency": concurrency,
            },
        )
    return tally


def _vote_rules_for(
    rules: dict[str, Any],
    *,
    asked: int,
    counted: int,
    counted_matches: Sequence[tuple[str, float, str]],
    cluster_id: str,
    log: Any,
) -> dict[str, Any]:
    """This cluster's vote rules, with the instant tier suppressed on thin coverage.

    The instant tier takes the single HIGHEST-scoring match and ignores how many votes
    any other name received. That is the right rule for a plainly recognisable person on
    short content, and the wrong one for a cluster most of whose frames resolved to
    nobody: the handful that did resolve are then evidence about whichever faces were
    recognisable, not about this cluster.

    Suppression raises ``instant_score`` above any attainable match confidence rather
    than branching inside the shared ``celebrity_vote`` — the threshold is already a
    parameter precisely so a caller can tune it, and the layer's contract stays
    untouched. The plurality tier is then the only path, so a thinly-covered cluster is
    written unnamed instead of wrongly named.

    Two independent reasons to suppress it, and a cluster needs only one of them:

    * **Thin coverage** — fewer than :data:`VOTE_INSTANT_MIN_COVERAGE` of the asked
      frames returned a counted match. Below
      :data:`VOTE_COVERAGE_MIN_FRAMES` asked frames this does not apply: a ratio over
      one or two frames is noise, and short content is the instant tier's reason for
      existing.
    * **The strongest match is in the minority** — there are at least
      ``min_datapoints`` counted matches, so a majority is computable, and the
      highest-scoring name is not the one most of them agree on. One very confident
      frame should not outvote a clear majority of confident frames; on a cluster that
      still holds a few foreign tracks, the confident outlier is typically one of them.

    Suppression raises ``instant_score`` above any attainable match confidence rather
    than branching inside the shared ``celebrity_vote`` — the threshold is already a
    parameter precisely so a caller can tune it, and the layer's contract stays
    untouched. The plurality tier is then the only path: it names the majority when
    there is one, and declines when the evidence is too thin to have a majority at all.
    """
    reason = ""
    if asked >= VOTE_COVERAGE_MIN_FRAMES and counted / asked < VOTE_INSTANT_MIN_COVERAGE:
        reason = (
            f"coverage {counted}/{asked} below {VOTE_INSTANT_MIN_COVERAGE}: too few of "
            "this cluster's frames resolved to a public figure for the strongest "
            "single match to represent it"
        )
    elif counted >= rules["min_datapoints"]:
        strongest, majority = _strongest_and_majority(counted_matches, rules["min_score"])
        if strongest and majority and strongest != majority:
            reason = (
                f"the strongest match names {strongest!r} but most counted matches "
                f"name {majority!r}; a majority outranks one confident frame"
            )
    if not reason:
        return rules
    log.info(
        "face-name: instant naming suppressed; the plurality tier decides or declines",
        extra={
            "cluster_id": cluster_id,
            "frames_asked": asked,
            "counted_matches": counted,
            "reason": reason,
        },
    )
    # Match confidence is a percentage, so anything above 100 is unreachable.
    return {**rules, "instant_score": 101.0}


def _spread(items: Sequence[Any], limit: int) -> list[Any]:
    """At most ``limit`` items, drawn at an even stride across the WHOLE sequence (1.3.2).

    ``face-cluster._cluster_best_frames`` round-robins in member order, so a cluster's
    best frames run in TRACK order, which is chronological. Taking the first ``limit``
    of them therefore samples the cluster's opening seconds rather than the cluster,
    and a cluster is named after whoever happens to dominate its opening.

    Measured on run rg-7a0ce8aa-e97, cl-0074 holds 142 tracks and 281 best frames —
    81 tracks are Marta Bellamy against 25 Maisie Pryor, and over all 281 frames the
    labels run 142 to 55 in Bellamy's favour. Its first 24 frames are its first 24
    tracks, covering frames 638-691: eight Parker against four Bellamy. The cluster was
    named **Maisie Pryor**, which is how an actor with 98 s of screen time went unnamed
    for the whole programme and 12 scenes gained a cast member who is not in them.
    Sampled at an even stride the same 24 frames run 15 Bellamy to 3 Parker and the
    cluster is named correctly.

    THIS IS THE ROOT CAUSE 1.3.1 TREATED SYMPTOMATICALLY. That version found the same
    head bias — "those 10 frames are the cluster's 10 LOWEST-ID member tracks" — and
    answered it by asking more frames, 10 to 24. Asking more of a biased prefix buys a
    larger prefix, not a representative sample: it happened to be enough for cl-0002,
    where the majority is 91% of the cluster, and it was not enough for cl-0074, where
    the majority is 76%. Drawing across the span fixes both, and keeps the frame count
    — and so the cost — exactly where 1.3.1 priced it.

    Verified across all 732 clusters of that run against crop-level labels: two
    clusters change name, both from wrong to right (cl-0074 Parker -> Bellamy,
    cl-0009 Gigi Hadid -> Sabrina Wexler), and none change from right to wrong. Clusters
    that were already correct additionally gain datapoints, because the stride reaches
    frames the prefix never did — cl-0002 counts 16 matches where it counted 11.

    A sequence at or under the limit is returned whole, so nothing is dropped from a
    small cluster to make a sample of it.
    """
    if limit <= 0:
        return []
    total = len(items)
    if total <= limit:
        return list(items)
    if limit == 1:
        return [items[0]]
    # Both ENDS inclusive: the stride spans ``total - 1`` over ``limit - 1`` gaps, so
    # the first and last frames are always asked about. A plain ``total / limit``
    # stride leaves the tail unsampled — 281 frames at 24 would stop at index 269,
    # never seeing the last 11 — and a cluster's closing tracks say as much about who
    # it is as its opening ones, which is the whole point of not taking a prefix.
    step = (total - 1) / (limit - 1)
    # Deduplicated in order rather than taken as a slice: rounding can repeat an index
    # when the stride approaches 1, and asking the same frame twice would pay for one
    # call and count two datapoints for whatever it returns.
    picked: list[Any] = []
    seen: set[int] = set()
    for position in range(limit):
        index = min(total - 1, round(position * step))
        if index not in seen:
            seen.add(index)
            picked.append(items[index])
    return picked


def _strongest_and_majority(
    matches: Sequence[tuple[str, float, str]], min_score: float
) -> tuple[str, str]:
    """``(highest-scoring name, most-frequent name)`` among counted matches.

    The majority is reported only when it is UNAMBIGUOUS. A tie has no majority, and
    `celebrity_vote` already declines on one — so calling a tie a majority here would
    suppress the instant tier into a guaranteed no-decision, losing a name the shipped
    behaviour would have produced.
    """
    counted = [(name, score) for name, score, _cid in matches if name and score >= min_score]
    if not counted:
        return "", ""
    strongest = max(counted, key=lambda row: row[1])[0]
    tally = Counter(name for name, _score in counted).most_common()
    if len(tally) > 1 and tally[0][1] == tally[1][1]:
        return strongest, ""
    return strongest, tally[0][0]


def _recognize_frame(
    ctx: NodeContext,
    rekognition: Any,
    bucket: str,
    key: str,
    *,
    box: Any,
    deadline: float,
    cluster_id: str,
    log: Any,
) -> Any:
    """The cluster's own celebrity match on one frame (at most one); ``None`` when the
    call failed, ``_SKIPPED`` when the budget was already spent before it could start.

    The deadline is checked HERE, at the moment a worker picks the task up, rather than
    by cancelling futures from the main thread — so the budget holds even for the work
    queued behind it, and no call is started that the run has no time to use.
    """
    if _clock() >= deadline:
        return _SKIPPED
    try:
        body = ctx.s3.client.get_object(Bucket=bucket, Key=key)["Body"].read()
        response = rekognition.recognize_celebrities(Image={"Bytes": body})
    except Exception:  # noqa: BLE001 - one unusable frame is not a failed vote
        log.warning(
            "face-name: a celebrity call failed for one frame; the vote continues "
            "with the remaining datapoints",
            extra={"cluster_id": cluster_id, "key": key},
        )
        return None
    face = _celebrity_on_face(response.get("CelebrityFaces") or [], box)
    if face is None:
        return []
    return [
        (
            str(face.get("Name") or ""),
            float(face.get("MatchConfidence") or 0.0),
            # 1.1.0: carry the provider's stable celebrity id through the vote, so
            # the winner's id can bind evidence downstream.
            str(face.get("Id") or ""),
            # 1.3.0: the provider's own authority links for this figure. Returned on
            # every recognised face and discarded until now. The caller keeps them
            # keyed by celebrity id rather than passing them into the vote, because
            # they are a property of the FIGURE and not of this frame's match — and
            # because `celebrity_vote` lives in the shared layer, whose contract this
            # version has no reason to widen.
            _wikidata_qid(face.get("Urls")),
        )
    ]


def _wikidata_qid(urls: Any) -> str:
    """The Wikidata QID from a Rekognition celebrity's ``Urls``, or ``""`` (1.3.0).

    Rekognition returns a bare host-and-path list — ``["www.wikidata.org/wiki/Q942745",
    "www.imdb.com/name/nm0453273"]`` — with no scheme, so this matches on the path shape
    rather than parsing a URL.

    ONLY the QID. The IMDb id is deliberately not carried: nothing reads it, and the one
    consumer that wants an identity handle (`resolve-person-portrait`, whose identity gate
    short-circuits on a stated ``wikidata:Q…`` external id) wants a QID. Carrying IMDb
    would need a Wikidata ``P345`` lookup that does not exist here, and an unread field
    reads as a promise.

    Verified against the live API on three figures from the reference programme: Kevin
    Kerrigan Q942745, Rhys Sutton Q2139900, Elara Lenoir Q271482 — the last being the same
    item `resolve-person-portrait` reached independently by name, which is what makes the
    mapping trustworthy rather than merely plausible.
    """
    if not isinstance(urls, (list, tuple)):
        return ""
    for entry in urls:
        text = str(entry or "").strip()
        marker = "wikidata.org/wiki/"
        position = text.find(marker)
        if position < 0:
            continue
        qid = text[position + len(marker) :].strip("/").split("/")[0].split("?")[0]
        # A QID is `Q` followed by digits. Anything else on that path is a different
        # kind of Wikidata page (a property, a lexeme), and writing it as a stated
        # identity would point the portrait node at an item that is not a person.
        if len(qid) > 1 and qid[0] == "Q" and qid[1:].isdigit():
            return qid
    return ""


def _celebrity_on_face(celebrity_faces: list[dict[str, Any]], box: Any) -> Any:
    """The returned celebrity whose face overlaps the cluster's box best, or ``None``.

    ONE per frame, because a frame is one datapoint about one face: two public figures
    in shot are two people, and at most one of them is this cluster. ``None`` when the
    cluster's box is missing or degenerate — a frame nobody can locate the cluster's
    face on says nothing about who the cluster is.
    """
    target = _box(box)
    if target is None:
        return None
    best, best_iou = None, VOTE_BOX_MIN_IOU
    for face in celebrity_faces:
        candidate = _box((face.get("Face") or {}).get("BoundingBox"))
        if candidate is None:
            continue
        overlap = target.intersection_over_union(candidate)
        if overlap >= best_iou:
            best, best_iou = face, overlap
    return best


def _box(raw: Any) -> BoundingBox | None:
    if not isinstance(raw, dict):
        return None
    try:
        box = BoundingBox.from_rekognition(raw)
    except (TypeError, ValueError):
        return None
    return box if box.width > 0 and box.height > 0 else None


# ---------------------------------------------------------------------------
# 1.4.0 — the on-screen check
# ---------------------------------------------------------------------------


@dataclass
class _ScreenCheck:
    """What the on-screen check reached (1.4.0).

    ``ran`` is False when the check never started — no decided cluster, no
    ``tracksArtifact`` wired, or the per-node switch off — and then no cluster is
    ``covered`` and no named row gains the new fields.
    """

    ran: bool = False
    calls: int = 0
    failures: int = 0
    budget_exhausted: bool = False
    #: ``track_id`` -> ``{label, confidence, inside, frame_index}`` for every track
    #: judged to be on a screen.
    screen_tracks: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: ``cluster_id`` -> the cluster's member track rows, for the clusters the check
    #: COVERED: every member track was found in the tracks artifact, so the cluster's
    #: presence can be rebuilt without the screen tracks.
    covered: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def excluding(
        self, cluster: dict[str, Any], *, interval: float, times: dict[int, float]
    ) -> dict[str, Any]:
        """``intervals_excluding_screens`` and ``screen_track_ids``, or ``{}``.

        Rebuilt from the member tracks that are NOT on a screen, merged with the rule
        ``face-cluster`` uses for ``frame_intervals`` and timed exactly like
        ``intervals``. So when no track is on a screen the two fields are equal, and the
        difference between them is precisely the screen tracks' time. Every track on a
        screen gives an empty list, which means "visible only as a picture" — not
        "unknown"; unknown is the key being absent.
        """
        members = self.covered.get(str(cluster["cluster_id"]))
        if members is None:
            return {}
        kept = [track for track in members if str(track.get("track_id")) not in self.screen_tracks]
        return {
            "intervals_excluding_screens": _presence_intervals(
                {"frame_intervals": _merge_frame_ranges(kept)},
                interval=interval,
                times=times,
            ),
            "screen_track_ids": [
                str(track.get("track_id"))
                for track in members
                if str(track.get("track_id")) in self.screen_tracks
            ],
        }


def _check_screens(
    ctx: NodeContext,
    decided: list[dict[str, Any]],
    tracks: dict[str, dict[str, Any]],
    frame_keys: dict[int, str],
    bucket: str,
    rekognition: Any,
    *,
    concurrency: int,
    deadline: float,
    log: Any,
) -> _ScreenCheck:
    """``DetectLabels`` once per member track of every decided cluster (1.4.0).

    Only DECIDED clusters: an unnamed face never reaches a scene, so probing it would be
    pure cost. One call per track, on the track's first best frame — the frame the
    calibration was measured on. A track whose frame or face box cannot be located is
    not asked and counts as not on a screen, which is the direction that keeps a person
    in a scene rather than removing them on no evidence.

    A cluster is COVERED only when every one of its member tracks is in the tracks
    artifact. A partial match means the two artifacts disagree about the cluster, and a
    presence rebuilt from part of it would silently drop time; such a cluster keeps only
    ``intervals`` and is logged.
    """
    check = _ScreenCheck(ran=True)
    plan: list[tuple[str, str, dict[str, Any]]] = []
    for cluster in decided:
        cluster_id = str(cluster["cluster_id"])
        track_ids = [str(track_id) for track_id in cluster.get("track_ids") or []]
        members = [tracks.get(track_id) for track_id in track_ids]
        if not track_ids or any(member is None for member in members):
            log.warning(
                "face-name: a named cluster's tracks are not all in the tracks artifact; "
                "its on-screen check is skipped and it keeps only `intervals`",
                extra={
                    "cluster_id": cluster_id,
                    "track_count": len(track_ids),
                    "found": sum(1 for member in members if member is not None),
                },
            )
            continue
        check.covered[cluster_id] = [member for member in members if member is not None]
        for track in check.covered[cluster_id]:
            frames = track.get("best_frames") or []
            frame = frames[0] if frames and isinstance(frames[0], dict) else None
            if frame is None:
                continue
            key = frame_keys.get(int(frame.get("frame_index") or 0))
            if key and _box(frame.get("box")) is not None:
                plan.append((str(track["track_id"]), key, frame))

    pool = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="face-name-screen")
    try:
        futures: list[tuple[str, dict[str, Any], Future]] = [
            (
                track_id,
                frame,
                pool.submit(
                    _probe_screen,
                    ctx,
                    rekognition,
                    bucket,
                    key,
                    box=frame.get("box"),
                    deadline=deadline,
                    track_id=track_id,
                    log=log,
                ),
            )
            for track_id, key, frame in plan
        ]
        done, _not_done = wait(
            [future for _tid, _frame, future in futures],
            timeout=max(0.0, deadline - _clock()) + _IN_FLIGHT_GRACE_SECONDS,
        )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    for track_id, frame, future in futures:
        if future not in done or future.cancelled():
            check.budget_exhausted = True
            continue
        result = future.result()
        if result is _SKIPPED:
            check.budget_exhausted = True
            continue
        check.calls += 1
        if result is None:
            check.failures += 1
        elif result:
            check.screen_tracks[track_id] = {
                **result,
                "frame_index": int(frame.get("frame_index") or 0),
            }

    if check.budget_exhausted:
        log.warning(
            "face-name: the screen-probe budget ran out; the tracks it never reached "
            "count as not on a screen",
            extra={
                "planned_probes": len(plan),
                "screen_probe_calls": check.calls,
                "screen_track_count": len(check.screen_tracks),
            },
        )
    return check


def _probe_screen(
    ctx: NodeContext,
    rekognition: Any,
    bucket: str,
    key: str,
    *,
    box: Any,
    deadline: float,
    track_id: str,
    log: Any,
) -> Any:
    """The screen holding this face on one frame, ``{}`` for none, ``None`` when the call
    failed, ``_SKIPPED`` when the budget was spent before it could start (1.4.0).

    ``DetectLabels`` takes image bytes and creates nothing, so this keeps the node's
    capability boundary: no collection is read or written.
    """
    if _clock() >= deadline:
        return _SKIPPED
    try:
        body = ctx.s3.client.get_object(Bucket=bucket, Key=key)["Body"].read()
        response = rekognition.detect_labels(
            Image={"Bytes": body},
            MaxLabels=SCREEN_DETECT_MAX_LABELS,
            MinConfidence=SCREEN_DETECT_MIN_CONFIDENCE,
        )
    except Exception:  # noqa: BLE001 - one unusable frame is not a failed check
        log.warning(
            "face-name: a screen probe failed for one track; it counts as not on a screen",
            extra={"track_id": track_id, "key": key},
        )
        return None
    return _screen_holding(response.get("Labels") or [], box) or {}


def _screen_holding(labels: list[dict[str, Any]], face_box: Any) -> dict[str, Any] | None:
    """The most confident screen instance that holds the face, or ``None`` (1.4.0).

    Holds = :data:`SCREEN_MIN_INSIDE` of the face box's area lies inside the instance
    box, the instance is of a :data:`SCREEN_LABELS` label, and the INSTANCE's own
    confidence is at least :data:`SCREEN_MIN_CONFIDENCE`.
    """
    best: dict[str, Any] | None = None
    for label in labels:
        name = str(label.get("Name") or "")
        if name not in SCREEN_LABELS:
            continue
        for instance in label.get("Instances") or []:
            confidence = float(instance.get("Confidence") or 0.0)
            if confidence < SCREEN_MIN_CONFIDENCE:
                continue
            inside = _inside_fraction(face_box, instance.get("BoundingBox"))
            if inside < SCREEN_MIN_INSIDE:
                continue
            if best is None or confidence > best["confidence"]:
                best = {
                    "label": name,
                    "confidence": round(confidence, 2),
                    "inside": round(inside, 3),
                }
    return best


def _inside_fraction(face: Any, other: Any) -> float:
    """Fraction of ``face``'s area that lies inside ``other``; ``0.0`` if unusable.

    Computed on the raw Rekognition boxes, without clamping to the frame: a close-up's
    face box routinely runs past the frame edge (``Top`` below zero), and clamping one
    side would change the ratio the calibration was measured on.
    """
    try:
        fx0, fy0 = float(face["Left"]), float(face["Top"])
        fw, fh = float(face["Width"]), float(face["Height"])
        ox0, oy0 = float(other["Left"]), float(other["Top"])
        ow, oh = float(other["Width"]), float(other["Height"])
    except (KeyError, TypeError, ValueError):
        return 0.0
    area = fw * fh
    if area <= 0:
        return 0.0
    width = max(0.0, min(fx0 + fw, ox0 + ow) - max(fx0, ox0))
    height = max(0.0, min(fy0 + fh, oy0 + oh) - max(fy0, oy0))
    return width * height / area


def _merge_frame_ranges(members: list[dict[str, Any]]) -> list[list[int]]:
    """The tracks' frame ranges merged into presence — ``face-cluster``'s rule (1.4.0).

    Deliberately the SAME rule as ``face-cluster._merge_frame_ranges`` (overlapping or
    merely adjacent ranges merge; ends inclusive), so a cluster with no screen track
    rebuilds exactly the ``frame_intervals`` it arrived with and the two interval fields
    differ only by the screen tracks.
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


def _track_index(ctx: NodeContext, reference: ArtifactReference) -> dict[str, dict[str, Any]]:
    """``track_id`` -> track row, from ``face-track``'s artifact (1.4.0)."""
    out: dict[str, dict[str, Any]] = {}
    for row in read_artifact(ctx.s3.client, reference):
        track_id = row.get("track_id")
        if track_id:
            out[str(track_id)] = row
    return out


def _screen_exclusion_enabled(config: dict[str, Any]) -> bool:
    """Per-node switch for the on-screen check; on unless explicitly turned off.

    The string ``"false"`` counts as off too, because the canvas persists a toggled
    boolean as text and a switch that cannot be turned off from there is decorative.
    """
    value = config.get("screenExclusion")
    if value is False:
        return False
    return str(value).strip().lower() != "false" if value is not None else True


def _screen_probe_concurrency(config: dict[str, Any]) -> int:
    value = config_int(
        config, "screenProbeConcurrency", DEFAULT_SCREEN_PROBE_CONCURRENCY, minimum=1
    )
    if value > MAX_VOTE_CONCURRENCY:
        raise ValueError(
            f"screenProbeConcurrency must be at most {MAX_VOTE_CONCURRENCY}, got {value}: "
            "more workers outrun the account's DetectLabels quota and only add throttling"
        )
    return value


def _screen_probe_budget_seconds(config: dict[str, Any]) -> float:
    value = config_number(config, "screenProbeBudgetSeconds", DEFAULT_SCREEN_PROBE_BUDGET_SECONDS)
    if value <= 0:
        raise ValueError(f"screenProbeBudgetSeconds must be positive, got {value}")
    return value


def _cluster_priority(item: tuple[int, dict[str, Any]]) -> tuple[bool, int, int, int]:
    """Recurring clusters first — only they mint identities — then the most-seen.

    The original index is the last key so equal clusters keep artifact order and a
    re-run schedules identically.
    """
    index, cluster = item
    return (
        not bool(cluster.get("recurring")),
        -int(cluster.get("track_count") or 0),
        -int(cluster.get("total_screen_time_ms") or 0),
        index,
    )


def _vote_concurrency(config: dict[str, Any]) -> int:
    value = config_int(config, "voteConcurrency", DEFAULT_VOTE_CONCURRENCY, minimum=1)
    if value > MAX_VOTE_CONCURRENCY:
        raise ValueError(
            f"voteConcurrency must be at most {MAX_VOTE_CONCURRENCY}, got {value}: more "
            "workers outrun the account's RecognizeCelebrities quota and only add "
            "throttling"
        )
    return value


def _vote_budget_seconds(config: dict[str, Any]) -> float:
    value = config_number(config, "voteBudgetSeconds", DEFAULT_VOTE_BUDGET_SECONDS)
    if value <= 0:
        raise ValueError(f"voteBudgetSeconds must be positive, got {value}")
    return value


def _celebrity_naming_enabled(config: dict[str, Any]) -> bool:
    """Deployment flag, with a per-node opt-out.

    Read per call rather than cached at import, matching the rest of the codebase: the
    value cannot change without a redeploy, but caching makes the flag impossible to
    exercise in a test without controlling import order.
    """
    if config.get("celebrityNaming") is False:
        return False
    return os.environ.get(ENV_CELEBRITY_NAMING_ENABLED, "").strip().lower() == "true"


def _frame_index(
    ctx: NodeContext, reference: ArtifactReference
) -> tuple[dict[int, str], dict[int, float]]:
    """``(frame_index -> S3 key, frame_index -> timestamp seconds)`` (1.3.3).

    The frames artifact carries ``timestamp_ms`` and this node used to discard it,
    keeping only the key — which is what made every appearance time a guess. See
    :func:`_presence_intervals`.

    A row without a usable ``timestamp_ms`` contributes a key but no time, so a missing
    or malformed timestamp costs that frame its presence interval rather than silently
    reintroducing the index-as-seconds assumption for it.
    """
    keys: dict[int, str] = {}
    times: dict[int, float] = {}
    for row in read_artifact(ctx.s3.client, reference):
        if "frame_index" not in row:
            continue
        index = int(row["frame_index"])
        if row.get("key"):
            keys[index] = str(row["key"])
        stamp = row.get("timestamp_ms")
        if isinstance(stamp, (int, float)) and stamp >= 0:
            times[index] = float(stamp) / 1000.0
    return keys, times


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "Missing asset_id: provide 'assetId' in config or wire face-cluster's output"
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


def _rekognition(ctx: NodeContext, concurrency: int) -> Any:
    """The celebrity client, shared by every worker in the pool.

    Adaptive retry mode adds a client-side token bucket on top of the retries, and
    because ONE client serves the whole pool that bucket throttles the pool as a whole
    when Rekognition starts returning ``ThrottlingException``. The read timeout bounds a
    single stuck call, which is what keeps the in-flight grace period meaningful.
    """
    injected = getattr(ctx, "rekognition", None)
    if injected is not None:
        return injected
    import boto3
    from botocore.config import Config

    return boto3.client(
        "rekognition",
        config=Config(
            retries={"mode": "adaptive", "max_attempts": 8},
            max_pool_connections=max(10, concurrency),
            connect_timeout=5,
            read_timeout=10,
        ),
    )

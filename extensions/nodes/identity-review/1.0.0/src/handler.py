"""``identity-review`` — open a TYPED identity naming review.

**Why this is not ``human-review``.** ``human-review`` is a generic gate: "open a review
of type X on asset Y and route on the verb". It cannot express an
``IdentityNamingPayload``, and teaching it to would mean putting the candidate-artifact
contract, the occurrence builder and the ranked-match shape into a node every non-identity
pipeline also runs. The design's claim that human-review is "reused as-is" holds for a
generic gate and does not hold for a typed identity review — so this is a sibling node
that speaks the same ``POST /reviews`` contract with a purpose and a payload.

**One cluster per invocation, and that is structural.** A review asks a person about one
identity, and the ``.waitForTaskToken`` integration hands out one task token per
invocation. A descriptor carrying two clusters could only open one review and would
silently abandon the other — so ``face-suggest``'s ``review_chunks`` plan emits one
cluster each and this node refuses anything else.

**The payload is a COPY, not a reference.** ``candidate_ref.artifact_uri`` is provenance;
nothing dereferences it. The occurrences, votes and matches are copied into the review at
creation time precisely so the review survives the run's artifacts expiring — a
reviewer opening a queue item three weeks later must still see the faces.

**This node never decides anything.** It opens the review and hands the workflow's resume
token to the Review Service. What comes back on that token is applied by
``identity-apply``, under the pipeline's own identity, through the governed routes.

Every review lives in a queue. The review
type defaults to the built-in ``identity`` type, whose reviews wait unassigned in the
Identity queue until a member claims one; ``queueId`` picks another queue and assignees
are optional. A team takes the work by being a member of the queue. The request and its error mapping come from
``medialake_node_core.reviews``.

"""

from __future__ import annotations

import logging
import os
import sys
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

from medialake_node_core.errors import NodeContractError  # noqa: E402
from medialake_node_core.reviews import create_review, review_request  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import ArtifactReference, read_artifact  # noqa: E402
from node_middleware.faces import (  # noqa: E402
    NAME_VOTE_MIN_SCORE,
    REVIEW_MODE_OFF,
    ROUTE_EVIDENCE,
    config_int,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_REVIEW_OPENED = "IDENTITY_REVIEW_OPENED"

#: The review purpose that unlocks the typed payload and the identity decision form.
PURPOSE_IDENTITY_NAMING = "identity.naming"

#: The built-in naming review type; its reviews default to the
#: Identity queue, so a pipeline needs no review configuration to open them.
DEFAULT_REVIEW_TYPE = "identity"

#: Payload caps, mirrored from the Review Service's own limits. Mirrored rather than
#: imported because a node cannot import service code — and enforced HERE as well so the
#: failure is "this node trimmed the gallery" rather than a 400 from a route the reviewer
#: never sees. A review that cannot be written is worse than one showing a subset.
MAX_OCCURRENCES_PER_REVIEW = 24
MAX_RANKED_MATCHES = 5


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Open one ``identity.naming`` review for one candidate cluster.

    Returns:
        NodeOutput with ``review_id``, ``cluster_id``, ``asset_id`` and
        ``wait_for_completion``.

    Raises:
        ValueError: config or wiring problems — a chunk carrying
            more than one cluster, a cluster absent from the candidate artifact, or a
            waitForCompletion gate with no task token.
        RuntimeError: no Reviews API origin is configured.
        NodeThrottledError, NodeTransientError: 429 or 5xx (retried).
        NodePermanentError: an unknown queue or review type, a refused request, or a
            genuine duplicate.
    """
    log = ctx.logger or logger
    config = ctx.config or {}
    data = _chunk_payload(inputs.data or {})

    review_type = str(config.get("reviewType") or DEFAULT_REVIEW_TYPE).strip()

    review_mode = str(config.get("reviewMode") or "")
    if review_mode == REVIEW_MODE_OFF:
        # A pipeline that deployed this node with reviews switched off is misconfigured.
        # Failing loudly beats the alternative shape of the same bug, which is a node that
        # opens reviews nobody intended in a deployment that resolves everything
        # unattended.
        raise ValueError(
            "identity-review is deployed in a pipeline whose review_mode is 'off', which "
            "means no reviews are created. Remove the node, or set review_mode to "
            "'required' or 'confidence'."
        )

    asset_id = _resolve_asset_id(config, data)
    cluster_id = _resolve_cluster_id(config, data)
    candidate = _candidate_record(ctx, config, data, cluster_id)

    wait_for_completion = config.get("waitForCompletion", True)
    task_token = getattr(ctx, "task_token", "") or ""
    if wait_for_completion and not task_token:
        raise ValueError(
            "identity-review: waitForCompletion is true but no Step Functions task token "
            "was injected — the .waitForTaskToken integration must supply one so the "
            "Review Service can resume the workflow with the decision."
        )

    payload = build_naming_payload(
        candidate,
        asset_id=asset_id,
        run_id=str(candidate.get("run_id") or ctx.node_run_id),
        artifact_uri=_artifact_uri(config, data),
        max_occurrences=config_int(config, "maxOccurrences", MAX_OCCURRENCES_PER_REVIEW, minimum=1),
    )

    body = _build_request_body(
        ctx,
        config,
        asset_id=asset_id,
        payload=payload,
        task_token=task_token,
        review_type=str(review_type),
    )

    created = create_review(ctx.http, body)
    review_id = created.review_id or (created.existing_ids or [""])[0]
    if not review_id:
        raise NodeContractError("identity-review: the Reviews API did not identify the review")

    log.info(
        JOURNAL_REVIEW_OPENED,
        extra={
            "journal_event": JOURNAL_REVIEW_OPENED,
            "review_id": review_id,
            "cluster_id": cluster_id,
            "asset_id": asset_id,
            "occurrence_count": len(payload["subjectOccurrences"]),
            "ranked_match_count": len(payload["rankedMatches"]),
            "prefilled": bool(payload.get("prefill")),
            "review_type": review_type,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "review_id": review_id,
            "cluster_id": cluster_id,
            "asset_id": asset_id,
            "wait_for_completion": wait_for_completion,
        }
    )


# ---------------------------------------------------------------------------
# Payload construction — pure, so the shape is testable without a fake API
# ---------------------------------------------------------------------------


def build_naming_payload(
    candidate: dict[str, Any],
    *,
    asset_id: str,
    run_id: str,
    artifact_uri: str,
    max_occurrences: int = MAX_OCCURRENCES_PER_REVIEW,
) -> dict[str, Any]:
    """Assemble the ``identityNaming`` payload from one candidate record.

    camelCase, because this is the wire. Everything here is a copy of the candidate
    record — see the module docstring for why the review must not depend on the artifact
    outliving it.
    """
    occurrences = _occurrences(candidate, max_occurrences=max_occurrences)
    matches = _ranked_matches(candidate)
    vote = _celebrity_vote(candidate)
    # Prefill is computed from the RAW matches, which still carry the routing band that
    # face-suggest decided. The wire list above drops `route` because the Review Service's
    # model has no field for it — computing prefill from the trimmed list would silently
    # prefill an evidence-band match nobody thought was a candidate.
    prefill = _prefill(vote, candidate.get("collection_matches") or [])
    return {
        "candidateRef": {
            "runId": run_id,
            "clusterId": str(candidate.get("cluster_id") or ""),
            "artifactUri": artifact_uri,
        },
        "assetId": asset_id,
        "subjectOccurrences": occurrences,
        **({"celebrityVote": vote} if vote else {}),
        "rankedMatches": matches,
        **({"prefill": prefill} if prefill else {}),
    }


def _occurrences(candidate: dict[str, Any], *, max_occurrences: int) -> list[dict[str, Any]]:
    """One occurrence per best frame, quality-ranked, capped.

    Ordered by quality rank so the reviewer's first frame is the frontal, well-lit one
    the quality ranking put first — asking somebody to identify a person from a profile shot
    when a better frame was available is how a review gets the wrong answer.

    The cap trims the TAIL, which is the low-quality end. Trimming the head would drop
    exactly the frames the ranking exists to surface.
    """
    frames = list(candidate.get("best_frames") or [])
    frames.sort(key=lambda frame: _rank(frame))
    occurrences: list[dict[str, Any]] = []
    for frame in frames[:max_occurrences]:
        start = int(frame.get("time_start_ms") or frame.get("frame_time_ms") or 0)
        end = int(frame.get("time_end_ms") or start)
        occurrence: dict[str, Any] = {
            "trackId": str(frame.get("track_id") or ""),
            "timeStartMs": max(0, start),
            "timeEndMs": max(start, end),
        }
        crop = frame.get("published_key") or frame.get("crop_key")
        if crop:
            # Derived-bucket keys only. An execution-prefix key expires with the run and
            # would leave a review with an empty gallery.
            occurrence["cropKeys"] = [str(crop)]
        frame_time = frame.get("frame_time_ms")
        if frame_time is not None:
            occurrence["frameTimeMs"] = int(frame_time)
        box = frame.get("box")
        if isinstance(box, dict) and box:
            occurrence["region"] = {key: float(value) for key, value in box.items()}
        rank = frame.get("quality_rank")
        if rank is not None:
            occurrence["qualityRank"] = int(rank)
        occurrences.append(occurrence)
    return occurrences


def _rank(frame: dict[str, Any]) -> int:
    rank = frame.get("quality_rank")
    return int(rank) if rank is not None else 1 << 30


def _ranked_matches(candidate: dict[str, Any]) -> list[dict[str, Any]]:
    """Collection matches, best first, suppressed last, capped.

    Suppressed matches are carried and MARKED rather than omitted: a reviewer who cannot
    see why an obvious match is missing will plausibly recreate a pairing somebody already
    rejected. The cap then trims from the bottom, which is where the suppressed ones are.
    """
    matches = list(candidate.get("collection_matches") or [])
    matches.sort(
        key=lambda match: (
            bool(match.get("suppressed")),
            -float(match.get("similarity") or 0.0),
        )
    )
    out: list[dict[str, Any]] = []
    for match in matches[:MAX_RANKED_MATCHES]:
        out.append(
            {
                "entityId": str(match.get("entity_id") or ""),
                "entityName": str(match.get("entity_name") or ""),
                "similarity": float(match.get("similarity") or 0.0),
                "faceModelVersion": str(match.get("face_model_version") or ""),
                "matchedFaceId": str(match.get("matched_face_id") or ""),
                "suppressed": bool(match.get("suppressed")),
                "suppressionReason": str(match.get("suppression_reason") or ""),
            }
        )
    return out


def _celebrity_vote(candidate: dict[str, Any]) -> dict[str, Any] | None:
    vote = candidate.get("celebrity_vote")
    if not isinstance(vote, dict) or not vote.get("name"):
        return None
    return {
        "name": str(vote.get("name")),
        "score": float(vote.get("score") or 0.0),
        "datapoints": int(vote.get("datapoints") or 0),
        "instant": bool(vote.get("instant")),
    }


def _prefill(
    vote: dict[str, Any] | None, raw_matches: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """What to pre-fill into the decision form, or None.

    A collection match wins over a celebrity vote: matching an identity the tenant already
    curated is a stronger claim than a public-figure guess, and it links rather than
    creating a second record for somebody already catalogued.

    Two exclusions, and both matter:

    * **Suppressed matches are never prefilled.** A human already rejected that pairing;
      prefilling it would ask them to reject it again, and eventually somebody clicks
      through.
    * **Evidence-band matches are never prefilled.** Below the review floor a match is
      retained as information, not proposed as an answer. Prefilling one would put
      a name the run does not believe into the form the reviewer confirms.

    A prefill is a SUGGESTION. It fills the form; it never decides, and
    ``verification_state`` records the difference whichever way the reviewer goes.
    """
    live = [
        match
        for match in raw_matches
        if not match.get("suppressed") and match.get("route") != ROUTE_EVIDENCE
    ]
    live.sort(key=lambda match: -float(match.get("similarity") or 0.0))
    if live:
        best = live[0]
        return {
            "source": "collection_match",
            "entityId": str(best.get("entity_id") or ""),
            "name": str(best.get("entity_name") or ""),
            "confidence": float(best.get("similarity") or 0.0),
        }
    if vote and float(vote.get("score") or 0.0) >= NAME_VOTE_MIN_SCORE:
        return {
            "source": "celebrity_vote",
            "name": str(vote["name"]),
            "identityKind": "human_person",
            "confidence": float(vote["score"]),
        }
    return None


# ---------------------------------------------------------------------------
# Request + response
# ---------------------------------------------------------------------------


def _build_request_body(
    ctx: NodeContext,
    config: dict[str, Any],
    *,
    asset_id: str,
    payload: dict[str, Any],
    task_token: str,
    review_type: str,
) -> dict[str, Any]:
    """The ``POST /reviews`` body — camelCase and tenant-free.

    Tenant identity rides the signed ``X-Tenant-ID`` header, never the body.
    """
    cluster_id = payload["candidateRef"]["clusterId"]
    due_at = config.get("dueAt")
    if not due_at:
        hours = config.get("timeoutHours")
        if hours is not None and getattr(ctx, "time", None) is not None:
            from datetime import timedelta

            fires_at = ctx.time.now_utc() + timedelta(hours=float(hours))
            due_at = fires_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return review_request(
        type_id=review_type,
        title=config.get("title") or f"Who is this? ({asset_id} / {cluster_id})",
        assets=[{"assetId": asset_id, "role": "primary"}],
        queue_id=config.get("queueId"),
        assignees=config.get("assignees"),
        step_token=task_token or None,
        workflow_execution_id=ctx.execution_id,
        pipeline_id=ctx.pipeline_id,
        purpose=PURPOSE_IDENTITY_NAMING,
        identityNaming=payload,
        priority=config.get("priority"),
        instructions=config.get("instructions"),
        timeoutAction=config.get("timeoutAction"),
        dueAt=due_at,
    )


def _chunk_payload(data: dict[str, Any]) -> dict[str, Any]:
    """The review descriptor when this is a ``map-items`` iteration, else the input.

    A chunk document is ``{items, chunk_index, chunk_id, chunk_key, item_range,
    map_run_id}`` — the descriptor ``face-suggest`` planned is inside ``items``. Read as-is
    the document carries no ``asset_id`` and no ``cluster_id``.

    More than one descriptor is refused rather than partly processed: this invocation holds
    ONE task token, so a second cluster could not get a review and the run would report
    success having never asked about that person.
    """
    items = data.get("items")
    if not isinstance(items, list):
        return data
    if len(items) != 1:
        raise ValueError(
            f"this chunk carries {len(items)} review descriptors; identity-review opens "
            "exactly one review per invocation because it holds one Step Functions task "
            "token, so set the map-items chunking to {strategy: size, chunk_size: 1} over "
            "face-suggest's review_chunks"
        )
    entry = items[0]
    if not isinstance(entry, dict):
        raise ValueError(
            f"chunk item must be a review descriptor object, got {type(entry).__name__}"
        )
    return entry


def _candidate_record(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any], cluster_id: str
) -> dict[str, Any]:
    """The one candidate record this review is about.

    A cluster named by the plan but absent from the artifact is a wiring fault, not an
    empty review: the payload would carry no occurrences and no matches, and a reviewer
    would be asked "who is this?" about nothing.
    """
    reference = _resolve_reference(config.get("candidatesArtifact") or data.get("candidates"))
    for row in read_artifact(ctx.s3.client, reference):
        if str(row.get("cluster_id") or "") == cluster_id:
            return row
    raise ValueError(
        f"cluster {cluster_id!r} is not in the candidate artifact {reference.uri!r}; the "
        "review_chunks plan and the artifact it names have to come from the same "
        "face-suggest run"
    )


def _artifact_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    raw = config.get("candidatesArtifact") or data.get("candidates")
    try:
        return _resolve_reference(raw).uri
    except ValueError:
        return ""


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "identity-review: missing asset_id — provide 'assetId' in config or wire "
            "face-suggest's review_chunks through map-items"
        )
    return str(asset_id)


def _resolve_cluster_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Which person this review asks about.

    Falls back to the FIRST entry of ``face-suggest``'s ``review_chunks`` plan when nothing
    names a cluster explicitly, because this node cannot be fanned out.

    **Why it cannot.** ``map-items`` refuses a processor whose ``execution_pattern`` is not
    ``lambda`` — "task token / approval / agent / nested-workflow processors are excluded"
    — and this node is ``human_approval`` by necessity: the whole point is to suspend the
    execution on a task token until a person answers. So a run reviews one cluster, and the
    plan's order (candidate order, which follows cluster id) decides which.

    That is a real limit, not a preference, and it is recorded in the template manifest and
    in the design doc: per-cluster fan-out needs either a task-token-capable Map primitive
    or an event-driven applier keyed on ``ReviewDecisionSubmitted`` — a platform change,
    not a template one.
    """
    cluster_id = config.get("clusterId") or data.get("cluster_id")
    if not cluster_id:
        plan = data.get("review_chunks")
        if isinstance(plan, list) and plan and isinstance(plan[0], dict):
            cluster_id = plan[0].get("cluster_id")
    if not cluster_id:
        raise ValueError(
            "identity-review: nothing named a cluster to review. Wire face-suggest's "
            "output directly (its review_chunks plan is consulted for the first cluster) "
            "or set 'clusterId' explicitly. An empty plan means no cluster needed a "
            "person's decision, which the pipeline should branch on rather than review."
        )
    return str(cluster_id)


def _resolve_reference(value: Any) -> ArtifactReference:
    if isinstance(value, ArtifactReference):
        return value
    if isinstance(value, dict):
        return ArtifactReference.from_payload(value)
    if isinstance(value, str) and value.strip():
        return ArtifactReference(uri=value.strip())
    raise ValueError(
        "a candidate artifact reference is required (the {uri, sha256, ...} block or a "
        f"manifest s3:// URI); got {type(value).__name__}"
    )

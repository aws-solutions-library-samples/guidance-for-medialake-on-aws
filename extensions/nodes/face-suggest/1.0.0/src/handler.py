"""``face-suggest`` — asks the Entity Service who each cluster is.

**1.2.0 (person-faces D-4, U1).** Keep-distinct is pairwise: a match of cluster C to entity
E is suppressed only when a live match exclusion pairs E with the top match of ANOTHER
cluster of this run (``exclusions.co_resolved_ids``, shared with ``face-resolve`` 1.2.0).
1.1.1 suppressed every entity with any exclusion, so a person a reviewer had kept apart
from anybody was never matched again. Each decorated match now carries ``suppressed``.
A 409 ``FACES_OFF`` / ``FACES_NOT_PERSISTENT`` from ``identify`` (the tenant's face switch
is below ``persistent``) ends the node with ``skipped: faces_not_persistent`` and empty
outputs, never a failure.

**1.1.0: the search goes through ``POST /entities/identify``, not Rekognition.** 1.0.0
resolved the tenant collection through ``GET /entities/face-collection`` and called
``SearchFacesByImage`` itself, which meant every pipeline role held that action on
``…-t-*`` — every tenant's collection. The per-call session-policy narrowing the design
described was never built. Now the Entity Service performs the search: it owns the
tenant's indexes (default plus custom), fans out across every searchable one, and
returns a single merged ranking keyed on ``ctx.tenant_id``. Tenant isolation is a
property of the service's registry read, and no pipeline role needs a Rekognition
grant on any tenant collection at all. The probe is the cluster's PUBLISHED crop in the
derived bucket — the one prefix the service may read from.

**It writes no rows, and it has no datastore to write them to**. What it produces
is two artifacts:

* the ``candidate`` stage — one record per cluster, with best-frame crops, the celebrity
  vote and the **ranked collection matches**. This is the one artifact whose contents are
  read by something outside the run: review creation builds its payload from it,
  which is why review creation *copies* rather than references it.
* the ``identity-overlay`` stage — the sparse ``personId`` assignments, for matches the
  policy allows to resolve. Sparse because most clusters have no match.

**Below the review floor a match is not an identity — but it is still information.** So
it is retained as evidence in the candidate record rather than discarded. Every
match records the ``face_model_version``, the specific ``matched_face_id`` it hit and the
``collection_id`` (index) it came from, because a similarity score is meaningless without
the model that produced it.

**Negative constraints are consulted before any reuse**. A human's "keep these
distinct" decision is never overridden by automation, and the check is centralised in
``route_collection_match`` so no path can forget it.

**A tenant with no searchable index is not an error.** ``collectionExists: false`` from
the route means nothing is enrolled, and this node stops searching — an empty tenant,
not an outage.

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

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import (  # noqa: E402
    ArtifactReference,
    read_artifact,
    write_artifact,
)
from exclusions import co_resolved_ids, exclusion_pairs, is_constrained  # noqa: E402
from node_middleware.faces import (  # noqa: E402
    IDENTITY_AUTO_ACCEPT,
    IDENTITY_REVIEW_FLOOR,
    REVIEW_MODE_OFF,
    REVIEW_MODE_REQUIRED,
    ROUTE_ACCEPT,
    ROUTE_REVIEW,
    SEARCH_BY_IMAGE_THRESHOLD,
    config_int,
    config_number,
    route_collection_match,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_CANDIDATES_BUILT = "FACE_SUGGEST_CANDIDATES_BUILT"

#: Env var gating this node's whole reason to exist. Absent reads FALSE.
ENV_SUGGESTION_ENABLED = "FACES_SUGGESTION_ENABLED"

#: Matches kept per cluster. Ranked, and the tail is evidence rather than a proposal —
#: a reviewer benefits from seeing the runner-up, and three is what fits a review card.
MATCHES_PER_CLUSTER = 3

CROP_PADDING = 0.25

#: Clusters per ``face-resolve`` chunk. `face-resolve` runs at ``API_PARALLEL`` — 35
#: seconds — and each cluster it resolves is up to four sequential SigV4 round-trips
#: through the shared REST API plus an ``IndexFaces`` inside the last one. Five
#: clusters is therefore about twenty calls per invocation, which fits with headroom;
#: a broadcast hour's 15–40 clusters unchunked would not fit at all.
RESOLVE_CHUNK_SIZE = 5

#: ``skipped`` value when the tenant's face switch is below ``persistent`` (1.2.0).
SKIPPED_FACES_NOT_PERSISTENT = "faces_not_persistent"

#: Error codes the Entity Service answers with (409) when the tenant's face switch does
#: not allow recognition. A skip, never a failure.
_FACE_MODE_CODES = ("FACES_OFF", "FACES_NOT_PERSISTENT")


class FacesNotPersistent(Exception):
    """The tenant's effective face mode refuses recognition; the node skips."""


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Search the tenant collection per cluster; write ``candidate`` and the overlay.

    Returns:
        NodeOutput with ``candidates``, ``identity_overlay``, ``collection_id``,
        ``collection_exists``, ``cluster_count``, ``matched_count``, ``review_count``
        and ``accepted_count``.
    """
    log = ctx.logger or logger
    config = ctx.config
    data = inputs.data or {}

    asset_id = _resolve_asset_id(config, data)
    clusters_reference = _resolve_reference(config.get("clustersArtifact") or data.get("clusters"))
    frames_reference = _resolve_reference(config.get("framesArtifact") or data.get("frames"))
    appearances = _appearance_index(ctx, config, data)

    review_mode = str(config.get("reviewMode") or REVIEW_MODE_REQUIRED)
    auto_accept = config_number(config, "identityAutoAccept", IDENTITY_AUTO_ACCEPT)

    clusters = list(read_artifact(ctx.s3.client, clusters_reference))
    suggestion_enabled = _suggestion_enabled()

    collection_id = ""
    collection_exists = False
    matches_by_cluster: dict[str, list[dict[str, Any]]] = {}

    # Crops are published for EVERY cluster, before and independently of any collection
    # search. Both consumers of the candidate artifact need them and neither can produce
    # them: `identity-review` copies them into the review payload and `face-resolve`
    # hands one to `POST /entities/{id}/faces` as the vector's source image. Until
    # this existed both read a `published_key` nothing ever wrote — so every review opened
    # with an empty crop gallery asking a human to name a face it could not show, and every
    # unattended run minted identities with no vector, leaving the tenant collection
    # permanently empty and match-before-mint unable to ever reuse an identity. A run's
    # 32 minted people were 32 fresh drafts, and the next asset's would be too.
    published_crops: dict[str, list[dict[str, Any]]] = {}
    if clusters:
        published_crops = _publish_cluster_crops(
            ctx,
            clusters,
            config,
            data,
            asset_id=asset_id,
            frames_reference=frames_reference,
            log=log,
        )

    if clusters and suggestion_enabled:
        # One `POST /entities/identify` per cluster, on the cluster's PUBLISHED crop.
        # The Entity Service searches every index the tenant owns and answers with a
        # merged ranking — this node never touches Rekognition on a tenant collection,
        # so no pipeline role needs SearchFacesByImage there.
        collection_exists = None  # unknown until the first identify call answers
        searched: set[str] = set()
        for cluster in clusters:
            cluster_id = str(cluster["cluster_id"])
            try:
                matches, exists, collections = _identify_cluster(
                    ctx, cluster_id, published_crops.get(cluster_id) or [], config, log=log
                )
            except FacesNotPersistent as exc:
                return _skipped_output(ctx, asset_id, review_mode, str(exc), log=log)
            matches_by_cluster[cluster_id] = matches
            if exists is not None:
                collection_exists = bool(collection_exists) or exists
            searched.update(collections)
            if exists is False:
                # Nobody is enrolled in this tenant; every further call would say the
                # same thing. An empty tenant, not an outage.
                break
        collection_exists = bool(collection_exists)
        collection_id = ",".join(sorted(searched))

    suppressed_by_cluster = _suppressed_pairs(ctx, matches_by_cluster, log=log)

    candidates: list[dict[str, Any]] = []
    overlay: list[dict[str, Any]] = []
    review_count = 0
    accepted_count = 0

    for cluster in clusters:
        cluster_id = str(cluster["cluster_id"])
        ranked = matches_by_cluster.get(cluster_id, [])
        suppressed = suppressed_by_cluster.get(cluster_id, set())
        decorated: list[dict[str, Any]] = []
        for match in ranked:
            entity_id = str(match["entity_id"])
            route = route_collection_match(
                float(match["similarity"]),
                review_mode=review_mode,
                auto_accept=auto_accept,
                review_floor=config_number(config, "identityReviewFloor", IDENTITY_REVIEW_FLOOR),
                suppressed=entity_id in suppressed,
            )
            decorated.append(
                {
                    **match,
                    "route": route,
                    "accepted": route == ROUTE_ACCEPT,
                    # 1.2.0: read by face-resolve's co-resolved rule (exclusions.py).
                    "suppressed": entity_id in suppressed,
                }
            )

        top = decorated[0] if decorated else None
        if top and top["route"] == ROUTE_REVIEW:
            review_count += 1
        if top and top["route"] == ROUTE_ACCEPT:
            accepted_count += 1
            overlay.append(
                {
                    "cluster_id": cluster_id,
                    "person_id": top["entity_id"],
                    "similarity": top["similarity"],
                    "matched_face_id": top.get("matched_face_id", ""),
                    "face_model_version": top.get("face_model_version", ""),
                    "name_source": "collection_match",
                }
            )

        candidates.append(
            {
                "run_id": ctx.node_run_id,
                "cluster_id": cluster_id,
                "asset_id": asset_id,
                "track_count": int(cluster.get("track_count") or 0),
                "total_screen_time_ms": int(cluster.get("total_screen_time_ms") or 0),
                "recurring": bool(cluster.get("recurring")),
                "best_frames": published_crops.get(cluster_id)
                or [
                    {
                        "frame_index": frame.get("frame_index"),
                        "box": frame.get("box"),
                        "quality_rank": frame.get("quality_rank"),
                        "track_id": frame.get("track_id"),
                    }
                    for frame in (cluster.get("best_frames") or [])[:MATCHES_PER_CLUSTER]
                ],
                "celebrity_vote": appearances.get(cluster_id, {}).get("celebrityVote"),
                # Below the review floor a match is not an identity, but it IS
                # information — retained as evidence rather than discarded.
                "collection_matches": decorated,
            }
        )

    candidates_reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="candidate",
        items=candidates,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
    )
    overlay_reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="identity-overlay",
        items=overlay,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
    )

    resolve_chunks = _plan_resolve_chunks(
        candidates,
        asset_id=asset_id,
        candidates_artifact=candidates_reference.to_payload()["artifact"],
        clusters_per_chunk=config_int(
            config, "clustersPerResolveChunk", RESOLVE_CHUNK_SIZE, minimum=1
        ),
    )
    review_chunks = _plan_review_chunks(
        candidates,
        asset_id=asset_id,
        candidates_artifact=candidates_reference.to_payload()["artifact"],
        review_mode=review_mode,
    )

    log.info(
        JOURNAL_CANDIDATES_BUILT,
        extra={
            "journal_event": JOURNAL_CANDIDATES_BUILT,
            "asset_id": asset_id,
            "cluster_count": len(clusters),
            "matched_count": sum(1 for row in candidates if row["collection_matches"]),
            "review_count": review_count,
            "accepted_count": accepted_count,
            "suppressed_count": sum(len(v) for v in suppressed_by_cluster.values()),
            "collection_id": collection_id,
            "collection_exists": collection_exists,
            "review_mode": review_mode,
            "candidates_artifact": candidates_reference.uri,
            "overlay_artifact": overlay_reference.uri,
            "published_crop_count": sum(
                1 for rows in published_crops.values() for row in rows if row.get("published_key")
            ),
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "candidates": candidates_reference.to_payload()["artifact"],
            "identity_overlay": overlay_reference.to_payload()["artifact"],
            "collection_id": collection_id,
            "collection_exists": collection_exists,
            "cluster_count": len(clusters),
            "matched_count": sum(1 for row in candidates if row["collection_matches"]),
            "review_count": review_count,
            "accepted_count": accepted_count,
            "review_mode": review_mode,
            "suggestion_enabled": suggestion_enabled,
            # Reported, not just logged: a run that published no crops produced reviews a
            # human cannot answer and identities that can never gain a vector, and that is
            # visible here rather than only in the logs.
            "published_crop_count": sum(
                1 for rows in published_crops.values() for row in rows if row.get("published_key")
            ),
            # The fan-out plan for face-resolve. Emitted here rather than derived there
            # because this node is the only one that knows both which clusters could
            # resolve and what the candidate artifact is.
            "resolve_chunks": resolve_chunks,
            "resolve_chunk_count": len(resolve_chunks),
            # The fan-out plan for identity-review. ONE cluster per descriptor, not a
            # bounded group: a review is per person and a Step Functions task token is
            # per invocation, so the fan-out unit here is a cluster whatever the resolve
            # chunking says.
            "review_chunks": review_chunks,
            "review_chunk_count": len(review_chunks),
        }
    )


def _plan_review_chunks(
    candidates: list[dict[str, Any]],
    *,
    asset_id: str,
    candidates_artifact: dict[str, Any],
    review_mode: str,
) -> list[dict[str, Any]]:
    """Fan-out descriptors for ``identity-review`` — one cluster each.

    **One cluster per descriptor, always.** A review asks a person about one identity, and
    the ``.waitForTaskToken`` integration hands one task token per invocation. A descriptor
    carrying two clusters could only open one review and would silently abandon the other.
    That is why this does not take a chunk size the way the resolve plan does.

    **Which clusters need a person depends on the mode**, and getting this wrong in either
    direction is expensive:

    * ``required`` — every cluster a run could resolve becomes a review, because nothing
      auto-accepts. That is both the clusters whose top match landed in the review band
      and the recurring clusters with no match at all: in this mode an unnamed recurring
      person is exactly what a human is being asked to name.
    * ``confidence`` — only the review band. A recurring unmatched cluster goes to
      ``face-resolve`` to be minted unattended, which is what the mode means; sending it
      to a reviewer as well would queue a review for something already resolved.
    * ``off`` — nothing. No reviews exist, so an empty plan is the correct answer rather
      than a reason to fail.

    An empty plan yields an empty list, so the Map iterates nothing instead of paying for
    an invocation that reviews nobody.
    """
    if review_mode == REVIEW_MODE_OFF:
        return []

    needs_review: list[str] = []
    for row in candidates:
        cluster_id = str(row.get("cluster_id") or "")
        if not cluster_id:
            continue
        matches = row.get("collection_matches") or []
        top = matches[0] if matches else None
        in_review_band = bool(top) and top.get("route") == ROUTE_REVIEW
        unnamed_recurring = bool(row.get("recurring")) and not any(
            match.get("accepted") for match in matches
        )
        if in_review_band or (review_mode == REVIEW_MODE_REQUIRED and unnamed_recurring):
            needs_review.append(cluster_id)

    return [
        {
            "chunk_index": index,
            "asset_id": asset_id,
            "cluster_id": cluster_id,
            "candidates": candidates_artifact,
        }
        for index, cluster_id in enumerate(needs_review)
    ]


def _plan_resolve_chunks(
    candidates: list[dict[str, Any]],
    *,
    asset_id: str,
    candidates_artifact: dict[str, Any],
    clusters_per_chunk: int,
) -> list[dict[str, Any]]:
    """Fan-out descriptors for ``face-resolve``, one per bounded group of clusters.

    Planned here because this node is the only one holding both halves: which clusters
    could resolve, and the candidate artifact they resolve from. ``face-resolve`` cannot
    derive it — reading the artifact to decide how to chunk reading the artifact is the
    work it was chunked to avoid.

    **Only clusters that could actually resolve are included**, and that is the point of
    the filter rather than a saving. ``face-resolve`` reuses an identity on an accepted
    collection match and mints one for a recurring cluster; a cluster that is neither
    would be sent an invocation, skipped, and counted as a chunk. Filtering keeps the
    chunk count proportional to real work, so ``max_concurrency`` means what it says.

    An empty plan is a legitimate outcome — a landscape shot, or an asset whose faces
    all appeared once — and it yields an empty list rather than one empty chunk, so the
    Map iterates nothing instead of paying for an invocation that resolves nobody.
    """
    resolvable = [
        str(row.get("cluster_id") or "")
        for row in candidates
        if str(row.get("cluster_id") or "")
        and (
            bool(row.get("recurring"))
            or any(match.get("accepted") for match in row.get("collection_matches") or [])
        )
    ]
    return [
        {
            "chunk_index": index,
            "asset_id": asset_id,
            "cluster_ids": resolvable[start : start + clusters_per_chunk],
            "candidates": candidates_artifact,
        }
        for index, start in enumerate(range(0, len(resolvable), clusters_per_chunk))
    ]


def _publish_cluster_crops(
    ctx: NodeContext,
    clusters: list[dict[str, Any]],
    config: dict[str, Any],
    data: dict[str, Any],
    *,
    asset_id: str,
    frames_reference: ArtifactReference,
    log: Any,
) -> dict[str, list[dict[str, Any]]]:
    """Publish each cluster's best crops to the derived bucket; return the crop rows.

    **The crops have to outlive the run, which is the whole point.** A review can sit in a
    queue for weeks and a face vector is permanent, while the execution prefix is on a
    90-day clock — so a crop referenced there would silently disappear out from under both.
    ``publish_managed_bytes`` stages in this step's folder and copies to the
    derived bucket, which keeps the step-evidence guard able to show what this node
    produced while the derived copy is the durable one.

    Keyed by RUN, not by cluster alone: ``cl-0000`` is positional within a run, so
    ``tenants/{t}/faces/{cluster_id}/…`` would have every asset's first cluster overwrite
    every other asset's. The run id is unique, so it is what makes the key unique.

    The prefix is ``tenants/{tenant}/faces/…`` because that is the one prefix
    ``POST /media/sign-url`` will sign for a caller with no representation row — a crop
    written anywhere else could never be displayed to the reviewer being asked to name it.

    A cluster whose crops cannot be cut is returned with its frames unpublished rather
    than failing the run: the candidate record is still complete evidence, and the
    consumers already treat a missing ``published_key`` as "no durable crop".
    """
    imaging = _load_imaging()
    frame_keys = _frame_key_index(ctx, frames_reference)
    frames_bucket = str(config.get("framesBucket") or data.get("bucket") or ctx.data_bucket)
    derived_bucket = str(
        config.get("derivedBucket")
        or getattr(ctx, "derived_bucket", "")
        or os.environ.get("DERIVED_BUCKET", "")
    )
    if not derived_bucket:
        # Not fatal: without a derived bucket there is nowhere durable to put a crop, and
        # saying so once is more useful than one warning per cluster.
        log.warning(
            "face-suggest: no derived bucket is configured, so no crop can be published "
            "anywhere that outlives the run. Reviews will open with an empty gallery and "
            "no face vector can be stored.",
            extra={"asset_id": asset_id},
        )
        return {}

    published: dict[str, list[dict[str, Any]]] = {}
    for cluster in clusters:
        cluster_id = str(cluster["cluster_id"])
        rows: list[dict[str, Any]] = []
        for ordinal, frame in enumerate((cluster.get("best_frames") or [])[:MATCHES_PER_CLUSTER]):
            row = {
                "frame_index": frame.get("frame_index"),
                "box": frame.get("box"),
                "quality_rank": frame.get("quality_rank"),
                "track_id": frame.get("track_id"),
            }
            key = frame_keys.get(int(frame.get("frame_index") or 0))
            if key:
                try:
                    body = ctx.s3.client.get_object(Bucket=frames_bucket, Key=key)["Body"].read()
                    crop = imaging.encode_jpeg(
                        imaging.crop(
                            imaging.decode(body),
                            frame.get("box") or {},
                            padding=CROP_PADDING,
                        ),
                        quality=imaging.CROP_JPEG_QUALITY,
                    )
                    destination = (
                        f"s3://{derived_bucket}/tenants/{ctx.tenant_id}/faces/"
                        f"candidates/{ctx.node_run_id}/{cluster_id}/crop-{ordinal}.jpg"
                    )
                    ctx.s3.publish_managed_bytes(
                        instance_id=ctx.instance_id,
                        name=f"{cluster_id}-crop-{ordinal}.jpg",
                        body=crop,
                        content_type="image/jpeg",
                        destination_uri=destination,
                    )
                    row["published_key"] = destination.split("/", 3)[3]
                    row["frame_time_ms"] = int(frame.get("frame_time_ms") or 0)
                except Exception:  # noqa: BLE001 - one unusable crop is not the run
                    log.warning(
                        "face-suggest: could not publish a crop; this cluster keeps its "
                        "evidence but has no durable image for a reviewer or a vector",
                        extra={"cluster_id": cluster_id, "frame_key": key},
                    )
            rows.append(row)
        published[cluster_id] = rows

    total = sum(1 for rows in published.values() for row in rows if row.get("published_key"))
    log.info(
        "face-suggest: published cluster crops to the derived bucket",
        extra={
            "asset_id": asset_id,
            "cluster_count": len(clusters),
            "published_crop_count": total,
            "tenant_id": ctx.tenant_id,
        },
    )
    return published


def _identify_cluster(
    ctx: NodeContext,
    cluster_id: str,
    published: list[dict[str, Any]],
    config: dict[str, Any],
    *,
    log: Any,
) -> tuple[list[dict[str, Any]], bool | None, list[str]]:
    """``POST /entities/identify`` on the cluster's best PUBLISHED crop.

    Returns ``(ranked matches, collection_exists, searched collection ids)``.
    ``collection_exists`` is ``None`` when no call was made (no durable crop).

    The best crop, singular, not every frame: this is the expensive call, and a second
    search of the same person returns the same neighbourhood. Where a crop is refused
    (no face detectable, or a second face comparable to the first — a 422; the probe is
    sent as ``singleFaceProbe`` so an ambiguous crop is refused rather than searched by
    its largest face) the next-ranked published frame is tried. The route
    searches every active, searchable index the tenant owns and returns one merged
    ranking, so this node has nothing to merge and no collection id to know.

    Only PUBLISHED crops are usable: the route reads the probe from the derived bucket,
    which is the one prefix the Entity Service may read from (and the one a reviewer
    can be shown). A cluster whose crops could not be published is unsearched — the
    same outcome as every frame failing today, and the candidate record is still
    complete evidence.
    """
    entities_url = _entities_url(
        "ENTITIES_SERVICE_URL is required to identify a cluster's face. The search "
        "must go through the Entity Service, never Rekognition directly: the service "
        "owns the tenant's indexes and is what keeps a search inside one tenant."
    )
    threshold = config_number(config, "searchThreshold", SEARCH_BY_IMAGE_THRESHOLD)
    max_candidates = config_int(config, "matchesPerCluster", MATCHES_PER_CLUSTER, minimum=1)

    for frame in published:
        key = str(frame.get("published_key") or "")
        if not key:
            continue
        response = ctx.http.post(
            f"{entities_url}/v1/entities/identify",
            json={
                "modality": "face",
                "probeKey": key,
                "maxCandidates": max_candidates,
                "minSimilarity": threshold,
                # Refuse an ambiguous crop instead of searching its largest face: this
                # node ACTS on the answer, and the largest face may be the bystander.
                "singleFaceProbe": True,
            },
        )
        status = getattr(response, "status_code", 500)
        if status == 409 and _is_face_mode_refusal(response):
            raise FacesNotPersistent(_error_code(response))
        if status == 422:
            # No detectable face, or a comparable second face, in this crop — a property
            # of the crop, not the tenant.
            log.warning(
                "face-suggest: identify refused one crop (no face, or a second face); "
                "trying the cluster's next-ranked frame",
                extra={"cluster_id": cluster_id, "key": key},
            )
            continue
        if status >= 300:
            raise RuntimeError(
                f"could not identify cluster {cluster_id} (HTTP {status}). Refusing to "
                "continue: an unsearched cluster would be minted as a new identity, "
                "which is exactly the duplicate match-before-mint exists to prevent."
            )
        payload = response.json() or {}
        data = payload.get("data") or payload
        exists = bool(data.get("collectionExists"))
        searched = [str(c) for c in (data.get("searchedCollections") or [])]
        if not exists:
            return [], False, searched
        matches = [
            {
                "entity_id": str(c.get("entityId") or ""),
                "similarity": float(c.get("similarity") or 0.0),
                # Both recorded because a similarity score is meaningless without the
                # model that produced it, and because the specific vector that matched
                # is what an audit needs. The index it came from rides along too.
                "matched_face_id": str(c.get("faceId") or ""),
                "face_model_version": str(c.get("faceModelVersion") or ""),
                "collection_id": str(c.get("collectionId") or ""),
            }
            for c in (data.get("candidates") or [])
            if c.get("entityId")
        ]
        return sorted(matches, key=lambda row: row["similarity"], reverse=True), True, searched
    return [], None, []


def _entities_url(reason: str) -> str:
    url = os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get("ASSET_SERVICE_URL")
    if not url:
        raise RuntimeError(reason)
    return url


def _suppressed_pairs(
    ctx: NodeContext, matches_by_cluster: dict[str, list[dict[str, Any]]], *, log: Any
) -> dict[str, set[str]]:
    """Cluster id -> the entity ids whose match to that cluster is suppressed.

    Pairwise. A match of cluster C to entity E is suppressed
    only when a live match exclusion pairs E with the top match of ANOTHER cluster of this
    run (``exclusions.co_resolved_ids``). The other clusters' top matches are read before
    any suppression, so the rule does not depend on cluster order.

    One route call for every candidate entity across all clusters, rather than one per
    cluster: the constraint set is small and the call is not free.

    A FAILED lookup raises. Proceeding without the constraints would let automation
    override a human's "keep these distinct" decision, which is the one thing the
    unattended path is not allowed to do — so an unreadable constraint set has to stop
    the step, not be treated as "no constraints".
    """
    entity_ids = sorted(
        {match["entity_id"] for matches in matches_by_cluster.values() for match in matches}
    )
    if not entity_ids:
        return {}

    entities_url = os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get("ASSET_SERVICE_URL")
    if not entities_url:
        raise RuntimeError(
            "ENTITIES_SERVICE_URL is required to consult match exclusions. "
            "Proceeding without them would let automation override a human's "
            "keep-these-distinct decision."
        )

    response = ctx.http.get(
        f"{entities_url}/v1/entities/match-exclusions",
        params={"entityIds": ",".join(entity_ids)},
    )
    if getattr(response, "status_code", 500) >= 300:
        raise RuntimeError(
            "could not read match exclusions "
            f"(HTTP {getattr(response, 'status_code', 'unknown')}). Refusing to reuse "
            "an identity without them — a human decision must not be overridden by a "
            "failed lookup."
        )
    payload = response.json() or {}
    items = (payload.get("data") or payload).get("items") or []
    pairs = exclusion_pairs(items)
    if not pairs:
        return {}

    view = [
        {"cluster_id": cluster_id, "collection_matches": matches}
        for cluster_id, matches in matches_by_cluster.items()
    ]
    suppressed: dict[str, set[str]] = {}
    for cluster_id, matches in matches_by_cluster.items():
        # Uncapped: the 200-id bound belongs to the resolve request, not to this check.
        others = co_resolved_ids(view, cluster_id, limit=None)
        hit = {
            str(match["entity_id"])
            for match in matches
            if is_constrained(str(match["entity_id"]), others, pairs)
        }
        if hit:
            suppressed[cluster_id] = hit
    if suppressed:
        log.info(
            "face-suggest: match exclusions against another cluster's match are "
            "suppressing reuse of some matches",
            extra={"suppressed": {k: sorted(v) for k, v in suppressed.items()}},
        )
    return suppressed


def _is_face_mode_refusal(response: Any) -> bool:
    """A 409 whose error code says the tenant's face switch refuses recognition."""
    return _error_code(response) in _FACE_MODE_CODES


def _error_code(response: Any) -> str:
    try:
        body = response.json() or {}
    except Exception:  # noqa: BLE001 - an unreadable body is not the mode refusal
        return ""
    if not isinstance(body, dict):
        return ""
    # The structured code only (``{"error": {"code"}}`` or a flat ``{"code"}``): a
    # message that merely mentions FACES_OFF is not the mode refusal.
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or error.get("errorCode") or "")
    return str(body.get("code") or body.get("errorCode") or "")


def _skipped_output(
    ctx: NodeContext, asset_id: str, review_mode: str, code: str, *, log: Any
) -> NodeOutput:
    """Empty outputs for a tenant whose face switch is below ``persistent`` (1.2.0).

    Empty artifacts and empty fan-out plans, so ``face-resolve``, ``face-name``,
    ``identity-review`` and ``identity-apply`` run on nothing. A skip, never a failure.
    """
    empty = {}
    for stage in ("candidate", "identity-overlay"):
        empty[stage] = write_artifact(
            ctx.s3.client,
            bucket=ctx.data_bucket,
            tenant_id=ctx.tenant_id,
            run_id=ctx.node_run_id,
            stage=stage,
            items=[],
            producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
        ).to_payload()["artifact"]
    log.info(
        "face-suggest: the tenant's face switch does not allow recognition; skipping",
        extra={"asset_id": asset_id, "code": code, "tenant_id": ctx.tenant_id},
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "skipped": SKIPPED_FACES_NOT_PERSISTENT,
            "candidates": empty["candidate"],
            "identity_overlay": empty["identity-overlay"],
            "collection_id": "",
            "collection_exists": False,
            "cluster_count": 0,
            "matched_count": 0,
            "review_count": 0,
            "accepted_count": 0,
            "review_mode": review_mode,
            "suggestion_enabled": _suggestion_enabled(),
            "published_crop_count": 0,
            "resolve_chunks": [],
            "resolve_chunk_count": 0,
            "review_chunks": [],
            "review_chunk_count": 0,
        }
    )


def _appearance_index(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Cluster id → appearance payload, for carrying the celebrity vote onto the record.

    Optional: with public-figure naming off there is no vote to carry, and the candidate
    record is still complete without one.
    """
    raw = config.get("appearancesArtifact") or data.get("appearances")
    if not raw:
        return {}
    reference = _resolve_reference(raw)
    index: dict[str, dict[str, Any]] = {}
    for row in read_artifact(ctx.s3.client, reference):
        payload = row.get("payload") or {}
        cluster_id = str(payload.get("clusterId") or "")
        if cluster_id:
            index[cluster_id] = payload
    return index


def _suggestion_enabled() -> bool:
    return os.environ.get(ENV_SUGGESTION_ENABLED, "").strip().lower() == "true"


def _frame_key_index(ctx: NodeContext, reference: ArtifactReference) -> dict[int, str]:
    return {
        int(row["frame_index"]): str(row["key"])
        for row in read_artifact(ctx.s3.client, reference)
        if "frame_index" in row and row.get("key")
    }


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError("Missing asset_id: provide 'assetId' in config or wire face-name's output")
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


def _load_imaging() -> Any:
    try:
        import imaging  # noqa: PLC0415 - sibling module

        return imaging
    except ImportError as exc:  # pragma: no cover - layer presence is a deploy concern
        raise RuntimeError(
            "face-suggest requires the 'imaging-python' layer (pyvips + numpy) to cut "
            f"single-face search crops. A missing layer is a deploy fault. ({exc})"
        ) from exc

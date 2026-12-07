"""``face-resolve`` — the synchronous identity write path.

**1.2.0 (person-faces D-4, U1).** Each ``POST /entities/faces/resolve`` carries
``coResolvedEntityIds``: the top, unsuppressed match of every OTHER cluster in the run's
candidate artifact (``exclusions.co_resolved_ids``, the same rule ``face-suggest`` 1.2.0
suppresses with), so the route constrains a candidate only by a keep-distinct decision
against someone else in this run. A 409 ``FACES_OFF`` / ``FACES_NOT_PERSISTENT`` from the
route (the tenant's face switch is below ``persistent``) ends the node with
``skipped: faces_not_persistent``, never a failure.

Four governed route calls per cluster, in this order, and the order is the design:

1. **Match before minting.** The cluster's collection matches are already on the
   candidate record. A match the policy accepted **reuses the existing identity** — the
   run attaches evidence to it and mints nothing. This is what keeps one person from
   becoming one identity per asset, and it is why the capability to read the collection
   exists even in deployments where only reviewers name identities.
2. **Mint** only where no match exists: a recurring unnamed cluster becomes an
   ``unknown_recurring_identity``. The caller sets ``identityKind``; ``lifecycleState``
   (``draft`` while unnamed) and ``verificationState`` (``unverified``) are
   service-derived and cannot be asserted from the body. With enrollment on this is
   ``POST /entities/faces/resolve``, which RE-SEARCHES first and mints-and-enrolls only on
   a miss, under a per-tenant lease: face-suggest's search ran minutes earlier, and a
   concurrent run over another asset may have enrolled this person since — minting
   blind is how one person became two identities. With enrollment off nothing is ever
   matchable, so it stays a plain ``POST /entities``.
3. **Name/classify** via the transition routes, carrying ``policyRef`` plus run id as
   the authorizing evidence. ``machine_named`` is the ceiling — ``human_confirmed`` is
   unreachable without a human, enforced in the Entity Service's domain.
4. **Attach the identity's faces** via ``POST /entities/{id}/faces``, whose route holds
   the only ``IndexFaces`` grant on a tenant collection in the deployment. **Skipped, not
   refused**, when ``faces.enrollment_enabled`` is false: the identity still exists and
   is still named, it simply has no stored vector and will not be matched by a future
   run.

**Timeout.** 120 s rather than the 35 s this node shipped with: a mint now waits its
turn for the tenant's mint lease, and several chunks of several concurrent runs can be
queued on it. The work per chunk is unchanged; the headroom is for the queue.

**Why this is its own node, and why it is ``API_PARALLEL``.** A broadcast hour yields
15-40 clusters and each unattended resolution is up to four sequential SigV4 round-trips
through the shared REST API — up to ~160 calls in one invocation. ``BACKGROUND``'s 1024 MB
/ 5 min is a budget this can exceed on crowded content, and a node that times out *part
way through minting identities* is the worst possible failure shape. The workload is
latency-bound on the platform's own API rather than compute-bound, which is exactly what
``API_PARALLEL`` (1769 MB / 35 s) exists for. Keeping it inside ``face-suggest`` would
also have coupled the Rekognition read path to the platform write path: a throttled
``IndexFaces`` would fail a node that had already completed 40 billable searches.

**Every write is idempotent, because a synchronous chain that dies half-finished is the
normal case.** A chunk that fails after minting 12 of 20 identities will be retried;
without idempotency the retry mints 12 duplicates. The mint key is derived from the
candidate record's own identity — ``(tenant, asset, run, cluster)`` — which is stable
across retries because cluster ids are stable within a run. Transitions are naturally
idempotent, face attachment is keyed to the Rekognition face id, and this node writes its
per-cluster progress into its own artifact so a retry re-reads what already resolved
rather than re-deriving it.

"""

from __future__ import annotations

import logging
import os
import sys
import time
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

from exclusions import MAX_CO_RESOLVED, co_resolved_ids  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import (  # noqa: E402
    ArtifactReference,
    read_artifact,
    write_artifact,
)
from node_middleware.faces import (  # noqa: E402
    IDENTITY_AUTO_ACCEPT,
    IDENTITY_AUTO_ACCEPT_FLOOR,
    NAME_VOTE_MIN_DATAPOINTS,
    REVIEW_MODE_REQUIRED,
    ROUTE_ACCEPT,
    celebrity_mint_key,
    cluster_is_recurring,
    config_number,
    mint_key,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_IDENTITY_RESOLVED = "FACE_RESOLVE_IDENTITY_RESOLVED"
JOURNAL_CHUNK_COMPLETE = "FACE_RESOLVE_CHUNK_COMPLETE"

#: Env vars this node is gated by. Absent reads FALSE for both, so a deployment
#: that missed the wiring withholds unattended naming rather than granting it.
ENV_UNATTENDED_IDENTITIES = "FACES_UNATTENDED_IDENTITIES"
ENV_ENROLLMENT_ENABLED = "FACES_ENROLLMENT_ENABLED"

#: What an unattended mint creates. A recurring face with no name yet — present,
#: linkable and queryable under an explicit lifecycle filter, but excluded from default
#: browse and search while it is a draft.
IDENTITY_KIND_UNKNOWN_RECURRING = "unknown_recurring_identity"

#: The authorizing policy reference recorded on every unattended write. A stable
#: identifier rather than a free-text reason: it is what an auditor filters on to find
#: every identity a machine named under this policy.
POLICY_REF = "faces/unattended-resolve@v1"

#: Verification ceiling for a machine decision. `human_confirmed` is unreachable from
#: here — the transition route enforces it, so this is a statement of intent rather than
#: the enforcement point.
VERIFICATION_MACHINE_NAMED = "machine_named"

#: How many times a ``[FACE_MINT_BUSY]`` answer from ``POST /entities/faces/resolve`` is
#: retried, and the pauses between attempts. That answer means another run holds the
#: tenant's mint lease and NOTHING was written, so waiting and asking again is exactly
#: right; the route itself already waited up to 15 s before answering.
_BUSY_ATTEMPTS = 5
_BUSY_BACKOFF_SECONDS = (1.0, 2.0, 4.0, 8.0)

#: The Entity Service's error code for a crop with no face, or a second face in frame.
#: The one 422 another crop of the same person can fix; nothing was written when it
#: comes back, from either the resolve route or the attach route.
CROP_UNUSABLE = "FACE_CROP_UNUSABLE"

#: Module attribute so a test can skip the backoff without sleeping.
_sleep = time.sleep

#: ``skipped`` value when the tenant's face switch is below ``persistent`` (1.2.0).
SKIPPED_FACES_NOT_PERSISTENT = "faces_not_persistent"

#: The Entity Service's 409 codes for a face switch that does not allow recognition.
_FACE_MODE_CODES = ("FACES_OFF", "FACES_NOT_PERSISTENT")


class FacesNotPersistent(Exception):
    """The tenant's effective face mode refuses recognition; the node skips."""


#: Key ``_resolve_cluster`` sets (and the caller pops) when the attach was refused by
#: the face switch after the identity was already resolved; never written to the overlay.
_ATTACH_REFUSED = "_attach_refused"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Resolve one chunk of clusters into identities, idempotently.

    Returns:
        NodeOutput with ``resolutions`` (the artifact reference), ``resolved_count``,
        ``minted_count``, ``reused_count``, ``attached_count``, ``skipped_count`` and
        ``enrollment_enabled``.

    Raises:
        RuntimeError: when the deployment does not permit unattended identities, or the
            Entity Service URL is not configured.
    """
    log = ctx.logger or logger
    config = ctx.config
    data = _chunk_payload(inputs.data or {})

    asset_id = _resolve_asset_id(config, data)
    review_mode = str(config.get("reviewMode") or REVIEW_MODE_REQUIRED)
    _require_unattended_permitted(review_mode)

    entities_url = _entities_url()
    enrollment_enabled = _enrollment_enabled()

    candidates_reference = _resolve_reference(
        config.get("candidatesArtifact") or data.get("candidates")
    )
    cluster_ids = _chunk_cluster_ids(config, data)
    already = _completed_rows(ctx, config, data)

    resolutions: list[dict[str, Any]] = []
    minted = reused = attached = skipped = 0
    skipped_reason = ""

    # The WHOLE artifact, not only this chunk's clusters: the co-resolved rule (1.2.0)
    # needs every other cluster's top match, and each chunk already reads the artifact.
    all_candidates = list(read_artifact(ctx.s3.client, candidates_reference))
    # A retry re-reads what already resolved rather than re-deriving it. The routes
    # converge anyway, but skipping the work is what keeps a retried chunk inside its own
    # time budget. The earlier rows of this chunk are carried into this attempt's overlay
    # first (it replaces the earlier one for the chunk), so a refusal that stops the loop
    # below cannot drop them.
    for candidate in all_candidates:
        cluster_id = str(candidate.get("cluster_id") or "")
        if cluster_id in already and (not cluster_ids or cluster_id in cluster_ids):
            resolutions.append(already[cluster_id])
            skipped += 1
    for candidate in all_candidates:
        cluster_id = str(candidate.get("cluster_id") or "")
        if cluster_ids and cluster_id not in cluster_ids:
            continue
        if cluster_id in already:
            continue

        try:
            outcome = _resolve_cluster(
                ctx,
                candidate,
                asset_id=asset_id,
                entities_url=entities_url,
                enrollment_enabled=enrollment_enabled,
                config=config,
                log=log,
                co_resolved=co_resolved_ids(all_candidates, cluster_id),
            )
        except FacesNotPersistent as exc:
            log.info(
                "face-resolve: the tenant's face switch does not allow recognition; "
                "skipping the rest of this chunk",
                extra={"asset_id": asset_id, "code": str(exc), "cluster_id": cluster_id},
            )
            skipped_reason = SKIPPED_FACES_NOT_PERSISTENT
            break
        if outcome is None:
            skipped += 1
            continue

        # The identity was resolved and classified, then the attach was refused by the
        # face switch: keep the row (with no face) and stop the chunk as a skip.
        refused = outcome.pop(_ATTACH_REFUSED, "")
        resolutions.append(outcome)
        if refused:
            log.info(
                "face-resolve: the face switch refused the attach; keeping the identity "
                "and skipping the rest of this chunk",
                extra={"asset_id": asset_id, "code": refused, "cluster_id": cluster_id},
            )
            skipped_reason = SKIPPED_FACES_NOT_PERSISTENT
        if outcome["action"] == "minted":
            minted += 1
        elif outcome["action"] == "reused":
            reused += 1
        if outcome.get("face_id"):
            attached += 1
        if refused:
            break

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="identity-overlay",
        items=resolutions,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "asset_id": asset_id,
            "chunk": sorted(cluster_ids) if cluster_ids else "all",
        },
        # The chunk discriminates concurrent Map iterations writing this stage, so two
        # chunks cannot overwrite each other's manifest. It is also the retry boundary.
        attempt=_chunk_attempt(cluster_ids),
    )

    log.info(
        JOURNAL_CHUNK_COMPLETE,
        extra={
            "journal_event": JOURNAL_CHUNK_COMPLETE,
            "asset_id": asset_id,
            "resolved_count": len(resolutions),
            "minted_count": minted,
            "reused_count": reused,
            "attached_count": attached,
            "skipped_count": skipped,
            "enrollment_enabled": enrollment_enabled,
            "review_mode": review_mode,
            "resolutions_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "resolutions": reference.to_payload()["artifact"],
            "resolved_count": len(resolutions),
            "minted_count": minted,
            "reused_count": reused,
            "attached_count": attached,
            "skipped_count": skipped,
            "enrollment_enabled": enrollment_enabled,
            "review_mode": review_mode,
            **({"skipped": skipped_reason} if skipped_reason else {}),
        }
    )


def _resolve_cluster(
    ctx: NodeContext,
    candidate: dict[str, Any],
    *,
    asset_id: str,
    entities_url: str,
    enrollment_enabled: bool,
    config: dict[str, Any],
    log: Any,
    co_resolved: list[str] | None = None,
) -> dict[str, Any] | None:
    """Match, else mint; then classify; then attach. Returns None when nothing to do."""
    cluster_id = str(candidate.get("cluster_id") or "")
    accepted = _accepted_match(candidate)
    # Every durable crop, best first. One unusable crop (no face, or a second face in
    # frame) used to mean no vector at all, and an identity with no vector is invisible
    # to the next run's search — so the next run minted this person again.
    crops = _published_crops(candidate, config) if enrollment_enabled else []
    # The crops still worth offering to POST /entities/{id}/faces after this step.
    attach_crops = crops

    face_id = ""
    via_recheck = False
    if accepted is not None:
        entity_id = str(accepted["entity_id"])
        action = "reused"
    else:
        # Mint ONLY a recurring cluster. A face seen once is not an identity — that is
        # what MIN_APPEARANCES is for, and minting on one appearance is how a library
        # accumulates tens of thousands of unlinked drafts.
        if not cluster_is_recurring(int(candidate.get("track_count") or 0)):
            return None
        resolved: dict[str, Any] | None = None
        used = -1  # index of the crop the route accepted
        for position, crop in enumerate(crops):
            # Search-else-mint-and-enroll in ONE serialized service call. face-suggest's
            # search ran minutes ago; another run may have enrolled this very person
            # since, and minting here would make them two identities. A crop the route
            # refuses as unusable wrote NOTHING, so the next crop is simply offered.
            resolved = _resolve_or_mint(
                ctx,
                candidate,
                crop,
                asset_id=asset_id,
                entities_url=entities_url,
                config=config,
                log=log,
                co_resolved=co_resolved or [],
            )
            if resolved is not None:
                used = position
                break
        if resolved is None:
            # No crop at all, enrollment off, or every crop unusable: nothing could be
            # searched or enrolled, so a plain mint is all that is possible.
            entity_id = _mint(ctx, candidate, asset_id=asset_id, entities_url=entities_url, log=log)
            action = "minted"
            attach_crops = []
        else:
            entity_id = str(resolved.get("entityId") or "")
            action = str(resolved.get("action") or "minted")
            if action == "reused":
                via_recheck = True
                accepted = {
                    "entity_id": entity_id,
                    "similarity": resolved.get("similarity") or 0.0,
                    "matched_face_id": resolved.get("matchedFaceId") or "",
                    "face_model_version": "",
                }
                # The crop that searched cleanly first; the ones before it were refused.
                attach_crops = crops[used:]
            elif resolved.get("faceAttached"):
                # The route enrolled the crop itself; a second attach would only repeat it.
                face_id = str(resolved.get("faceId") or "")
                attach_crops = []
            elif resolved.get("attachErrorCode") == CROP_UNUSABLE:
                # Minted, but this crop failed the post-index backstop — a later crop
                # of the same person may still enrol.
                attach_crops = crops[used + 1 :]
            else:
                # Minted, and the reason is not the crop (an unusable index target, a
                # home mismatch): no other crop would fare differently.
                attach_crops = []

    _classify(ctx, entity_id, entities_url=entities_url, config=config)

    attach_refused = ""
    if attach_crops:
        try:
            face_id = _attach_face(
                ctx,
                entity_id,
                attach_crops,
                asset_id=asset_id,
                entities_url=entities_url,
                # The configured target rides on EVERY attachment. An identity that
                # already has a home keeps it — the route's sticky rung answers before it
                # ever reads the target. It decides only for an
                # identity with no stored face yet, which is exactly the case that went
                # wrong without it: a match against an orphaned vector "reused" an
                # identity with no home, and its first face landed in the tenant default
                # instead of this index.
                face_index=str(config.get("faceIndex") or ""),
                log=log,
            )
        except FacesNotPersistent as exc:
            # Already resolved and classified: the row stays, with no face.
            face_id = ""
            attach_refused = str(exc) or SKIPPED_FACES_NOT_PERSISTENT
    elif enrollment_enabled and not crops:
        log.info(
            "face-resolve: no published crop for this cluster, so no vector is stored. "
            "The identity exists and is named; it will not be matched by a future run.",
            extra={"entity_id": entity_id, "cluster_id": cluster_id},
        )

    log.info(
        JOURNAL_IDENTITY_RESOLVED,
        extra={
            "journal_event": JOURNAL_IDENTITY_RESOLVED,
            "asset_id": asset_id,
            "cluster_id": cluster_id,
            "entity_id": entity_id,
            "action": action,
            "face_id": face_id,
            # True when the identity was found by the serialized re-check rather than
            # by face-suggest — i.e. a concurrent run enrolled this person in between.
            # Exactly the case that used to become a duplicate.
            "via_recheck": via_recheck,
            "policy_ref": POLICY_REF,
            "tenant_id": ctx.tenant_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return {
        "cluster_id": cluster_id,
        "person_id": entity_id,
        "action": action,
        "similarity": float(accepted["similarity"]) if accepted else None,
        "matched_face_id": accepted.get("matched_face_id", "") if accepted else "",
        "face_model_version": accepted.get("face_model_version", "") if accepted else "",
        "face_id": face_id,
        # Three sources, in precedence order. A reused identity was found by searching the
        # collection, whatever originally named it. A minted one was named by the celebrity
        # vote if there was one, and is otherwise attributed to the recurrence that justified
        # minting at all. `celebrity_vote` was previously unreachable here even though
        # `FacesConfig.celebrity_naming_enabled` documents it as the thing it controls.
        "name_source": (
            "collection_match"
            if accepted
            else ("celebrity_vote" if _celebrity_name(candidate)[0] else "machine_recurrence")
        ),
        "verification_state": VERIFICATION_MACHINE_NAMED,
        "policy_ref": POLICY_REF,
        "run_id": ctx.node_run_id,
        **({_ATTACH_REFUSED: attach_refused} if attach_refused else {}),
    }


def _accepted_match(candidate: dict[str, Any]) -> dict[str, Any] | None:
    """The match the policy already accepted, if any.

    The routing decision was made in ``face-suggest`` and rides on the record. It is NOT
    recomputed here: recomputing would mean two places deciding whether a match is safe
    to act on, and a negative constraint consulted in only one of them.
    """
    for match in candidate.get("collection_matches") or []:
        if match.get("suppressed"):
            # 1.2.0: a keep-distinct decision against another cluster's identity in this
            # run suppressed it (face-suggest); it is never reused, whatever its route.
            continue
        if match.get("route") == ROUTE_ACCEPT or match.get("accepted") is True:
            return match
    return None


def _celebrity_name(candidate: dict[str, Any]) -> tuple[str, str]:
    """The name a celebrity vote has CORROBORATED, and the provider id behind it.

    ``("", "")`` unless the winning name was counted on at least
    ``NAME_VOTE_MIN_DATAPOINTS`` frames.

    That gate is the whole point of this function, and it is deliberately NOT the same bar
    ``face-name`` used to write the label. ``vote_celebrity_name`` has two accept paths and
    its own docstring says why: a single match at or above ``instant_score`` (95.0) "decides
    outright", and the plurality path exists because ``min_datapoints`` "is what stops one
    lucky frame naming somebody". Every vote observed in practice took the instant path, and
    half of them rested on a SINGLE frame.

    A single-frame hit is defensible for an advisory lane label. It is not enough to NAME an
    identity, and it is dangerous here for a second reason: the name is also the mint key, so
    a false positive does not merely mislabel one identity — it converges two different
    people onto one entity, which is exactly the failure ``mint_key``'s own guard exists to
    prevent. Found live: one frame scored 99.998% and named a 453-second, 13-track cluster as
    a public figure it plainly was not.

    So the strength required scales with the claim being made. This reads the vote's own
    corroboration count rather than inventing a threshold: an instant vote with 11 counted
    frames passes (high score AND agreement), an instant vote with 1 does not.
    """
    vote = candidate.get("celebrity_vote") or {}
    if not isinstance(vote, dict):
        return "", ""
    name = str(vote.get("name") or "").strip()
    if not name:
        return "", ""
    try:
        datapoints = int(vote.get("datapoints") or 0)
    except (TypeError, ValueError):
        return "", ""
    if datapoints < NAME_VOTE_MIN_DATAPOINTS:
        return "", ""
    return name, str(vote.get("celebrityId") or "").strip()


def _mint(
    ctx: NodeContext,
    candidate: dict[str, Any],
    *,
    asset_id: str,
    entities_url: str,
    log: Any,
) -> str:
    """``POST /entities`` with the evidence-derived idempotency key.

    The route derives the entity id from ``mintKey`` and writes under a condition that
    fails a second attempt; the loser reads and returns the existing entity. So a retry
    converges on the same ``entity_id`` rather than creating a second one.

    **Two keys, because there are two kinds of evidence.** A cluster nobody has named, or
    whose vote is too weak to act on, is keyed on the asset, run and cluster — the only
    stable thing about it. A cluster whose celebrity vote is CORROBORATED (see
    :func:`_celebrity_name`) is keyed on the person instead, so every angle of them in this
    asset, and every later asset they appear in, converges on one identity. Keying a named
    cluster on the cluster is what produced nine separate identities for one person on a
    single news asset.

    The corroboration gate protects this key as much as it protects the name: keying on a
    false-positive name would converge two DIFFERENT people onto one entity, which is worse
    than the duplicates it exists to prevent.
    """
    body, celebrity_name = _mint_body(ctx, candidate, asset_id=asset_id, log=log)
    key = body["mintKey"]
    cluster_id = str(candidate.get("cluster_id") or "")
    response = ctx.http.post(f"{entities_url}/v1/entities", json=body)
    payload = _ok(response, "mint an identity")
    entity_id = str(payload.get("entityId") or payload.get("entity_id") or "")
    if not entity_id:
        raise RuntimeError(
            f"POST /entities returned no entity id for mintKey {key!r}; without it the "
            "classify and attach steps have nothing to act on"
        )
    log.info(
        "face-resolve: minted an unknown_recurring_identity",
        extra={
            "entity_id": entity_id,
            "mint_key": key,
            "cluster_id": cluster_id,
            # Which key shape was used, so a duplicate identity in the wild is diagnosable
            # from the log alone rather than by re-deriving both keys by hand.
            "keyed_on": "celebrity" if celebrity_name else "cluster",
            "celebrity_name": celebrity_name,
        },
    )
    return entity_id


def _mint_body(
    ctx: NodeContext, candidate: dict[str, Any], *, asset_id: str, log: Any
) -> tuple[dict[str, Any], str]:
    """The ``POST /entities`` body for this cluster, and the corroborated celebrity name.

    Shared by :func:`_mint` and :func:`_resolve_or_mint` so both mint the same entity
    under the same key — a retry that takes the other path must still converge.
    """
    cluster_id = str(candidate.get("cluster_id") or "")
    celebrity_name, celebrity_id = _celebrity_name(candidate)
    if celebrity_name:
        key = celebrity_mint_key(ctx.tenant_id, celebrity_id=celebrity_id, name=celebrity_name)
        # The name the vote corroborated. Still a DRAFT and still `machine_named` —
        # `_classify` caps the verification state and the route refuses `human_confirmed`
        # from a `policyRef` — so this is a machine's answer awaiting review, not a claim
        # that somebody catalogued this person.
        name = celebrity_name
    else:
        key = mint_key(ctx.tenant_id, asset_id, ctx.node_run_id, cluster_id)
        # A placeholder name, not a claim. The identity is a draft until named, and
        # drafts are excluded from default browse and search precisely so an unnamed
        # placeholder never surfaces as if it were a person somebody catalogued.
        name = f"Unknown person ({asset_id} / {cluster_id})"
        vote = candidate.get("celebrity_vote") or {}
        if isinstance(vote, dict) and vote.get("name"):
            # A vote existed and was refused for want of corroboration. Logged rather than
            # dropped: this is the difference between "nobody recognised them" and "one
            # frame thought it did", and only the second is worth investigating when an
            # obvious public figure comes out unnamed.
            log.info(
                "face-resolve: a celebrity vote was too weak to name an identity",
                extra={
                    "cluster_id": cluster_id,
                    "vote_name": vote.get("name"),
                    "datapoints": vote.get("datapoints"),
                    "required_datapoints": NAME_VOTE_MIN_DATAPOINTS,
                    "instant": vote.get("instant"),
                },
            )
    body = {
        "entityTypeId": "person",
        "name": name,
        "identityKind": IDENTITY_KIND_UNKNOWN_RECURRING,
        "mintKey": key,
        "metadata": {
            "source": "face-resolve",
            "assetId": asset_id,
            "runId": ctx.node_run_id,
            "clusterId": cluster_id,
            "trackCount": int(candidate.get("track_count") or 0),
            "screenTimeMs": int(candidate.get("total_screen_time_ms") or 0),
        },
    }
    return body, celebrity_name


def _resolve_or_mint(
    ctx: NodeContext,
    candidate: dict[str, Any],
    crop: dict[str, Any],
    *,
    asset_id: str,
    entities_url: str,
    config: dict[str, Any],
    log: Any,
    co_resolved: list[str] | None = None,
) -> dict[str, Any] | None:
    """``POST /entities/faces/resolve`` — reuse whoever this face already is, else mint.

    1.2.0: ``coResolvedEntityIds`` is the other clusters' top matches, so the route
    honours only the keep-distinct decisions that involve someone else in this run. A 409
    ``FACES_*`` raises :class:`FacesNotPersistent`, which ends the chunk as a skip.

    **Why not mint directly.** face-suggest searched the indexes near the start of the
    run; this chunk runs minutes later. Two runs over two assets that share somebody new
    both searched before either enrolled them, and both used to mint: one person, two
    identities. The route re-searches, mints and enrolls under a per-tenant lease, so the
    second run finds the face the first just stored.

    A ``[FACE_MINT_BUSY]`` 503 means another mint held the lease and nothing was written;
    it is retried with backoff. A 422 ``FACE_CROP_UNUSABLE`` means THIS crop has no face
    or two, and nothing was written either: ``None`` is returned so the caller offers the
    next crop. Anything else non-2xx raises, like every governed write here.
    """
    mint_body, celebrity_name = _mint_body(ctx, candidate, asset_id=asset_id, log=log)
    body: dict[str, Any] = {
        "cropKey": crop["key"],
        "sourceAssetId": asset_id,
        "sourceRepresentationId": str(crop.get("representation_id") or ""),
        "frameTimeMs": int(crop.get("frame_time_ms") or 0),
        "boundingBox": crop.get("box") or {},
        "authorization": {"policyRef": POLICY_REF, "runId": ctx.node_run_id},
        "acceptSimilarity": _accept_similarity(config),
        "mint": mint_body,
        "coResolvedEntityIds": list(co_resolved or [])[:MAX_CO_RESOLVED],
    }
    face_index = str(config.get("faceIndex") or "")
    if face_index:
        body["faceIndex"] = face_index

    url = f"{entities_url}/v1/entities/faces/resolve"
    for attempt in range(1, _BUSY_ATTEMPTS + 1):
        response = ctx.http.post(url, json=body)
        if not _is_mint_busy(response) or attempt == _BUSY_ATTEMPTS:
            break
        log.info(
            "face-resolve: the tenant's mint lease is busy; retrying",
            extra={"cluster_id": candidate.get("cluster_id"), "attempt": attempt},
        )
        _sleep(_BUSY_BACKOFF_SECONDS[min(attempt - 1, len(_BUSY_BACKOFF_SECONDS) - 1)])
    _raise_if_face_mode_refused(response)
    if _is_crop_unusable(response):
        log.info(
            "face-resolve: the resolve route refused a crop (no face, or a second face); "
            "nothing was written — trying the cluster's next crop",
            extra={"cluster_id": candidate.get("cluster_id"), "crop_key": crop["key"]},
        )
        return None
    payload = _ok(response, "resolve or mint an identity")
    if not payload.get("entityId"):
        raise RuntimeError(
            f"POST /entities/faces/resolve returned no entity id for mintKey "
            f"{mint_body['mintKey']!r}; without it the classify step has nothing to act on"
        )
    log.info(
        "face-resolve: resolved an unmatched cluster under the mint lease",
        extra={
            "entity_id": payload.get("entityId"),
            "action": payload.get("action"),
            "similarity": payload.get("similarity"),
            "face_attached": payload.get("faceAttached"),
            "attach_error": payload.get("attachError") or "",
            "attach_error_code": payload.get("attachErrorCode") or "",
            "mint_key": mint_body["mintKey"],
            "cluster_id": candidate.get("cluster_id"),
            "keyed_on": "celebrity" if celebrity_name else "cluster",
        },
    )
    return payload


def _is_mint_busy(response: Any) -> bool:
    if getattr(response, "status_code", 500) != 503:
        return False
    try:
        return "FACE_MINT_BUSY" in str(response.json())
    except Exception:  # noqa: BLE001 - an unreadable 503 is not the retryable one
        return False


def _accept_similarity(config: dict[str, Any]) -> float:
    """The similarity at which an existing identity IS this face — face-suggest's bar.

    ``identityAutoAccept`` is the same setting face-suggest routes accepts with, so a
    pipeline that raised it there should raise it here too; the default matches.
    Refused below :data:`IDENTITY_AUTO_ACCEPT_FLOOR`, as pipeline deploy refuses it.
    """
    value = config_number(config, "identityAutoAccept", IDENTITY_AUTO_ACCEPT)
    if value < IDENTITY_AUTO_ACCEPT_FLOOR:
        raise ValueError(
            f"identityAutoAccept {value} is below the {IDENTITY_AUTO_ACCEPT_FLOOR} floor"
        )
    return value


def _classify(
    ctx: NodeContext, entity_id: str, *, entities_url: str, config: dict[str, Any]
) -> None:
    """Promote and verify, carrying ``policyRef`` plus run id as the authorization.

    Both are naturally idempotent — re-promoting to a state the entity already holds is
    a no-op success provided the authorizing evidence matches — which is what makes a
    retried chunk safe.

    ``verificationState`` tops out at ``machine_named``. The route refuses
    ``human_confirmed`` from a ``policyRef`` regardless of what this node asks for, so
    this is the ceiling being stated rather than being enforced.
    """
    authorization = {"policyRef": POLICY_REF, "runId": ctx.node_run_id}
    identity_kind = str(config.get("identityKind") or IDENTITY_KIND_UNKNOWN_RECURRING)
    _ok(
        ctx.http.post(
            f"{entities_url}/v1/entities/{entity_id}/promote",
            json={"identityKind": identity_kind, "authorization": authorization},
        ),
        "promote an identity",
    )
    _ok(
        ctx.http.post(
            f"{entities_url}/v1/entities/{entity_id}/verify",
            json={
                "verificationState": VERIFICATION_MACHINE_NAMED,
                "authorization": authorization,
            },
        ),
        "verify an identity",
    )


def _attach_face(
    ctx: NodeContext,
    entity_id: str,
    crops: list[dict[str, Any]],
    *,
    asset_id: str,
    entities_url: str,
    face_index: str = "",
    log: Any,
) -> str:
    """``POST /entities/{id}/faces`` with each crop in turn until one enrols.

    The route performs ``IndexFaces``, not this node: no pipeline role holds it on a
    tenant collection. This node hands over the crop's location and provenance; a
    review outcome calls the same route, so the provenance record and the sweeper's
    reconciliation behave identically whichever party named the person.

    **Crop by crop.** A 422 ``FACE_CROP_UNUSABLE`` (no face, or a second face in frame)
    is a property of THAT crop and wrote nothing, so the next one is offered. Any other
    failure — an unusable index target, a home mismatch, a 5xx — would fail the same way
    whatever crop is sent, so it stops the loop.

    ``face_index`` (1.1.0) names the index an identity with no
    stored face yet is enrolled into; the route validates it (exists, active, searchable)
    and FAILS rather than falling back — a pipeline configured for ``newsroom`` must not
    silently enroll into the default because ``newsroom`` was mistyped. An identity that
    already has a home keeps it. Empty means "let the route decide".

    A failure is logged and swallowed: the identity has been minted and named, and failing
    the chunk would leave that work to be repeated for no gain. An identity with no vector
    is a real, documented state — it simply will not be matched by a future run.
    """
    for crop in crops:
        body: dict[str, Any] = {
            "cropKey": crop["key"],
            "sourceAssetId": asset_id,
            "sourceRepresentationId": str(crop.get("representation_id") or ""),
            "frameTimeMs": int(crop.get("frame_time_ms") or 0),
            "boundingBox": crop.get("box") or {},
            "authorization": {"policyRef": POLICY_REF, "runId": ctx.node_run_id},
        }
        if face_index:
            body["faceIndex"] = face_index
        response = ctx.http.post(f"{entities_url}/v1/entities/{entity_id}/faces", json=body)
        _raise_if_face_mode_refused(response)
        status = getattr(response, "status_code", 500)
        if status < 300:
            payload = (response.json() or {}).get("data") or response.json() or {}
            return str(payload.get("faceId") or payload.get("face_id") or "")
        if _is_crop_unusable(response):
            log.info(
                "face-resolve: a crop could not be enrolled (no face, or a second face); "
                "trying the cluster's next crop",
                extra={"entity_id": entity_id, "crop_key": crop["key"]},
            )
            continue
        log.warning(
            "face-resolve: face attachment failed; the identity is still minted and "
            "named, it simply has no stored vector",
            extra={"entity_id": entity_id, "status_code": status, "face_index": face_index},
        )
        return ""
    log.warning(
        "face-resolve: no crop of this cluster could be enrolled; the identity is named "
        "but has no stored vector and will not be matched by a future run",
        extra={"entity_id": entity_id, "crops_tried": len(crops)},
    )
    return ""


def _raise_if_face_mode_refused(response: Any) -> None:
    """Raise :class:`FacesNotPersistent` on a 409 ``FACES_OFF`` / ``FACES_NOT_PERSISTENT``.

    The structured code only (``{"error": {"code"}}`` or a flat ``{"code"}``), compared
    exactly: a 409 whose message merely mentions a face code is not the mode refusal.
    """
    if getattr(response, "status_code", 500) != 409:
        return
    try:
        body = response.json() or {}
    except Exception:  # noqa: BLE001 - an unreadable 409 is not the mode refusal
        return
    if not isinstance(body, dict):
        return
    error = body.get("error")
    source = error if isinstance(error, dict) else body
    code = str(source.get("code") or source.get("errorCode") or "")
    if code in _FACE_MODE_CODES:
        raise FacesNotPersistent(code)


def _is_crop_unusable(response: Any) -> bool:
    """The route's 422 for a crop with no face or two — the one 422 another crop can fix."""
    if getattr(response, "status_code", 500) != 422:
        return False
    try:
        return CROP_UNUSABLE in str(response.json())
    except Exception:  # noqa: BLE001 - an unreadable 422 is not the crop one
        return False


def _published_crops(candidate: dict[str, Any], config: dict[str, Any]) -> list[dict[str, Any]]:
    """Every crop that has been published somewhere durable, best-ranked first.

    A vector's source image has to outlive the run — the execution prefix is on a 90-day
    clock while the vector is not — so only a crop with a published key is usable. When
    none has been published the attachment is skipped rather than pointed at the
    execution prefix. An explicit ``cropKey`` override is the only crop offered.
    """
    explicit = config.get("cropKey")
    if explicit:
        return [{"key": str(explicit), "box": {}, "frame_time_ms": 0}]
    crops: list[dict[str, Any]] = []
    for frame in candidate.get("best_frames") or []:
        key = frame.get("published_key") or frame.get("crop_key")
        if key:
            crops.append(
                {
                    "key": str(key),
                    "box": frame.get("box") or {},
                    "frame_time_ms": int(frame.get("frame_time_ms") or 0),
                    "representation_id": frame.get("representation_id") or "",
                }
            )
    return crops


def _require_unattended_permitted(review_mode: str) -> None:
    """Refuse to run at all where the deployment is review-gated.

    ``review_mode: required`` means every resolution is a review, so this node has no
    work — and a pipeline that deployed it anyway is misconfigured. Failing loudly here
    is better than the alternative shape of the same bug, which is a node that quietly
    resolves nothing and looks like it worked.

    The routes independently refuse a ``policyRef`` transition in a review-gated
    deployment, so the gate is enforced twice. This is the earlier of the two, and the
    one whose error message names the configuration file.
    """
    if review_mode == REVIEW_MODE_REQUIRED:
        raise RuntimeError(
            "face-resolve is deployed in a pipeline whose review_mode is 'required', "
            "which means every resolution is an identity.naming review and this node "
            "has nothing to do. Remove the node, or set review_mode to 'confidence' or "
            "'off' — both of which additionally require the deployment's "
            "faces.unattended_identities flag."
        )
    if os.environ.get(ENV_UNATTENDED_IDENTITIES, "").strip().lower() != "true":
        raise RuntimeError(
            "this deployment does not permit unattended identities "
            "(faces.unattended_identities is off), so face-resolve cannot mint or name. "
            "The transition routes refuse a policyRef independently — this is the same "
            "gate, enforced earlier and with a clearer message."
        )


def _enrollment_enabled() -> bool:
    return os.environ.get(ENV_ENROLLMENT_ENABLED, "").strip().lower() == "true"


def _entities_url() -> str:
    url = os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get("ASSET_SERVICE_URL")
    if not url:
        raise RuntimeError(
            "ENTITIES_SERVICE_URL is required: every durable thing this node creates is "
            "created by calling the route that owns it, because a pipeline node cannot "
            "write a row."
        )
    return url


def _chunk_cluster_ids(config: dict[str, Any], data: dict[str, Any]) -> set[str]:
    """Cluster ids this invocation is responsible for.

    Empty means "all", which is the single-invocation case. Under ``map-items`` each
    chunk names its own clusters, so the per-invocation budget is fixed regardless of
    how crowded the asset is — and the chunk boundary is also the retry boundary.
    """
    raw = config.get("clusterIds") or data.get("cluster_ids") or []
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    return {str(value) for value in raw if str(value).strip()}


def _completed_rows(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Rows a previous attempt already resolved, by cluster id, from its progress artifact.

    Optional. Without it the routes still converge — every write is idempotent — but the
    retry pays for the work again, and on a crowded asset that is what pushes a chunk
    past its own timeout. The rows are carried into the retry's overlay (1.2.0), so a
    consumer of the returned artifact does not lose an identity resolved earlier.
    """
    raw = config.get("progressArtifact") or data.get("resolutions")
    if not raw:
        return {}
    try:
        reference = _resolve_reference(raw)
        return {
            str(row.get("cluster_id")): row
            for row in read_artifact(ctx.s3.client, reference)
            if row.get("cluster_id")
        }
    except Exception:  # noqa: BLE001 - an unreadable progress artifact is not fatal
        # Losing progress means redoing idempotent work, which is slower but correct.
        # Failing here would turn a recoverable retry into a dead chunk.
        return {}


def _chunk_attempt(cluster_ids: set[str]) -> str:
    if not cluster_ids:
        return ""
    first = sorted(cluster_ids)[0]
    return f"c{first}".replace("/", "-")


def _chunk_payload(data: dict[str, Any]) -> dict[str, Any]:
    """The chunk descriptor when this is a ``map-items`` iteration, else the input.

    A chunk iteration's input document is
    ``{items, chunk_index, chunk_id, chunk_key, item_range, map_run_id}`` — the
    descriptor ``face-suggest`` planned is inside ``items``, not at the top level. Read
    as-is the document carries no ``asset_id`` and no ``cluster_ids``, so every chunk
    would resolve *every* cluster in the artifact: the fan-out would multiply the work
    by the chunk count instead of dividing it, and each invocation would blow its own
    35-second budget.

    A chunk of more than one descriptor is refused rather than partly processed — the
    other descriptors' clusters would go unresolved while the run reported success.
    """
    items = data.get("items")
    if not isinstance(items, list):
        return data
    if len(items) != 1:
        raise ValueError(
            f"this chunk carries {len(items)} resolve descriptors; face-resolve handles "
            "exactly one per invocation, so set the map-items chunking to "
            "{strategy: size, chunk_size: 1} over face-suggest's resolve_chunks — each "
            "descriptor already names its own bounded group of clusters"
        )
    entry = items[0]
    if not isinstance(entry, dict):
        raise ValueError(
            f"chunk item must be a resolve descriptor object, got {type(entry).__name__}"
        )
    return entry


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "Missing asset_id: provide 'assetId' in config or wire face-suggest's output"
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


def _ok(response: Any, action: str) -> dict[str, Any]:
    """Unwrap a governed-route response, raising on any non-2xx.

    Raising rather than absorbing: these are the writes that create and name a person,
    and a silently failed one leaves the lane referring to an identity that does not
    exist.
    """
    status = getattr(response, "status_code", 500)
    if status >= 300:
        body = ""
        try:
            body = str(response.json())
        except Exception:  # noqa: BLE001 - the status is the actionable part
            body = "<unreadable body>"
        raise RuntimeError(f"could not {action} (HTTP {status}): {body}")
    payload = response.json() or {}
    return payload.get("data") or payload

"""The tenant voice registry — global speaker ids from voiceprints.

``POST /entities/voices/resolve``                 resolve a live hour's speakers (pipeline)
``POST /entities/voices/bind``                    bind them to persons by name evidence (pipeline)
``GET  /entities/voices/labels``                  who each hour speaker of an asset is now
``GET  /entities/voices/proposals``               open questions for a reviewer
``POST /entities/voices/proposals/<id>/decide``   merge, keep distinct or dismiss
``POST /entities/voices/<id>/merge``              fold one cluster into another
``POST /entities/voices/<id>/split``              move hour speakers to a new cluster
``POST /entities/voices/<id>/person``             bind or unbind a person
``GET  /entities/<person_id>/voices``             the clusters bound to a person

A **global speaker** is one voice cluster in one tenant (``vs_{n}``). Under the tenant's
voiceprint switch ``persistent`` (which needs the deployment flag
``VOICES_ENROLLMENT_ENABLED``), ``assign-hour-speakers`` sends each live hour's in-hour
centroids here; the registry matches, mints and merges clusters under the safeguards of
:mod:`domain.voice_registry`, and answers which global speaker and person each hour
speaker is. The UI reads the labels, so a binding or merge made today names every
earlier turn of that voice without rewriting old lanes.

Resolve and bind are the unattended pipeline path: a service principal, a ``policyRef``
+ ``runId`` authorization, ``entities.voices:resolve`` and the effective mode
``persistent``, each checked here. The registry never mints a person; binding only links
a cluster to a person the pipeline already resolved by name evidence.
"""

from __future__ import annotations

import random
import time
import uuid
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from aws_lambda_powertools.metrics import MetricUnit
from domain.voice_evidence import VOICEPRINTS_PERSISTENT, effective_mode
from domain.voice_registry import (
    ACTIVE_CEILING,
    KEEP,
    MATCH,
    MAX_MINTS_PER_CALL,
    MAX_OPEN_PROPOSALS,
    CentroidError,
    Decision,
    assign_one_to_one,
    co_occurring,
    cosine,
    decide,
    enough_speech,
    identity_conflict,
    merge_candidates,
    validate_centroid,
)
from handler import app, logger, metrics, tracer
from infra import voice_cluster_vectors as vectors
from infra import voice_registry_ops as ops
from infra.identity_proposal_apply import ApplyRefused, ProposalApplier
from infra.identity_repository import IdentityRepository
from infra.repositories import EntityRepository
from infra.voice_registry_repository import VoiceRegistryConflict, VoiceRegistryRepository, now_iso
from routes._provenance import activity_context

from models import (
    MAX_PERSON_VOICE_APPEARANCES,
    PersonVoiceAppearance,
    PersonVoiceCluster,
    VoiceBindRequest,
    VoiceBindResponse,
    VoiceClusterResponse,
    VoiceLabelPerson,
    VoiceLabelSpeaker,
    VoiceLabelsResponse,
    VoiceMergeRequest,
    VoicePersonRequest,
    VoiceProposalDecision,
    VoiceProposalListResponse,
    VoiceProposalResponse,
    VoiceResolveRequest,
    VoiceResolveResponse,
    VoiceResolveResult,
    VoiceSplitRequest,
)
from shared_utilities import (
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import DependencyUnavailableError, ForbiddenError, MediaLakeError
from shared_utilities.identity_features import ENV_VOICES_ENROLLMENT_ENABLED, feature_enabled

_repo = VoiceRegistryRepository()
_identity = IdentityRepository()
_entities = EntityRepository()
_applier = ProposalApplier(voices=_repo, identity=_identity, entities=_entities)

#: ApplyRefused codes that mean "this decision does not fit the row" (a 400, not a 409).
_SHAPE_REFUSALS = frozenset(
    {"DECISION_NOT_ALLOWED", "SURVIVOR_NOT_LISTED", "TARGET_REQUIRED", "CHOICE_NOT_LISTED"}
)

#: Lease numbers of the face-mint lease (``face_mint.py``), for the same reasons.
_LEASE_SECONDS = 20.0
_SECTION_BUDGET_SECONDS = 10.0
_LEASE_WAIT_SECONDS = 15.0
_POLL_MIN_SECONDS = 0.1
_POLL_MAX_SECONDS = 0.4
#: Neighbours asked of the cluster index per query.
_TOP_K = 10
#: Persons one labels read may name.
_MAX_LABEL_PERSONS = 50

_clock = time.monotonic
_wall = time.time
_sleep = time.sleep


class VoiceprintsNotPersistentError(MediaLakeError):
    """409: the tenant's effective voiceprint mode is not ``persistent``; nothing written."""

    def __init__(self, mode: str) -> None:
        super().__init__(
            f"the tenant's effective voiceprint mode is {mode!r}; the voice registry needs "
            "'persistent' [VOICEPRINTS_NOT_PERSISTENT]",
            error_code="VOICEPRINTS_NOT_PERSISTENT",
            status_code=409,
        )


class VoiceMintBusyError(MediaLakeError):
    """503: the tenant's voice-mint lease could not be taken in time; nothing was written."""

    def __init__(self) -> None:
        super().__init__(
            "another voice mint for this tenant is in progress; nothing was written — "
            "retry [VOICE_MINT_BUSY]",
            error_code="VOICE_MINT_BUSY",
            status_code=503,
        )


class VoiceRegistryBusyError(MediaLakeError):
    """503: a cluster row kept changing under its conditional update."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="VOICE_REGISTRY_CONFLICT", status_code=503)


class VoiceMergeConflictError(MediaLakeError):
    """409: a safeguard refuses this merge; ``error_code`` names the rule."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{message} [{code}]", error_code=code, status_code=409)


def _count(name: str, value: int = 1) -> None:
    try:
        metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)
    except Exception:  # noqa: BLE001 — telemetry never changes an answer
        logger.warning("voice registry metric not emitted", extra={"metric": name})


def _effective(tenant_id: str) -> str:
    row = _identity.get_voice_settings(tenant_id) or {}
    return effective_mode(
        row.get("voiceprints"), enrollment_enabled=feature_enabled(ENV_VOICES_ENROLLMENT_ENABLED)
    )


def _require_persistent(tenant_id: str) -> None:
    """The server's own read of the switch; the pipeline's earlier read may be stale."""
    mode = _effective(tenant_id)
    if mode != VOICEPRINTS_PERSISTENT:
        raise VoiceprintsNotPersistentError(mode)


def _require_registry_caller(ctx: Any, authorization: Any) -> None:
    """The unattended pipeline path, and only that (decision record)."""
    if getattr(ctx, "principal_type", "user") != "service":
        raise ForbiddenError("the voice registry's resolve and bind accept service principals only")
    if not (authorization.policy_ref and authorization.run_id):
        raise ForbiddenError("the voice registry requires a policyRef + runId authorization")
    if not ctx.has_permission("entities.voices:resolve"):
        raise ForbiddenError("entities.voices:resolve is required")
    _require_persistent(ctx.tenant_id)


def _key(assignment_id: str, speaker: str) -> str:
    return f"{assignment_id}/{speaker}"


def _persons(tenant_id: str, person_ids: list[str]) -> dict[str, dict[str, Any]]:
    """``{id: {status, name, resolved_id}}``: ``active`` (merges followed), ``deleted`` or
    ``erased`` (no entity row left)."""
    wanted = list(dict.fromkeys(p for p in person_ids if p))
    rows = _entities.batch_get(tenant_id, wanted) if wanted else {}
    out: dict[str, dict[str, Any]] = {}
    for person_id in wanted:
        current, item = person_id, rows.get(person_id)
        for _ in range(10):
            if item is None or str(item.get("lifecycle_state") or "") != "merged":
                break
            current = str(item.get("merged_into") or "")
            if not current:
                item = None
                break
            item = rows.get(current) or _entities.get(tenant_id, current, with_metadata=False)
        if item is None:
            out[person_id] = {"status": "erased"}
        elif str(item.get("status") or "") in ("deleted", "purging"):
            out[person_id] = {"status": "deleted"}
        else:
            out[person_id] = {
                "status": "active",
                "name": str(item.get("name") or ""),
                "resolved_id": current,
            }
    return out


# ---------------------------------------------------------------- resolve


@app.post("/entities/voices/resolve")
@tracer.capture_method
def resolve_voices():
    """Resolve a live hour's speakers to tenant-wide global speakers."""
    ctx = get_current_context()
    req = parse_request_body(app, VoiceResolveRequest)
    _require_registry_caller(ctx, req.authorization)
    try:
        return json_response(resolve(ctx, req))
    except VoiceRegistryConflict as exc:
        raise VoiceRegistryBusyError(f"{exc} [VOICE_REGISTRY_CONFLICT]") from exc


def _query(tenant_id: str, centroid: list[float]) -> list[tuple[str, float]]:
    try:
        return vectors.query(tenant_id, centroid, _TOP_K)
    except Exception as exc:  # noqa: BLE001 — nothing written yet; the caller retries
        logger.exception("Voice cluster query failed", extra={"tenant_id": tenant_id})
        raise DependencyUnavailableError(
            "voice cluster index", "the cluster query failed; nothing was written"
        ) from exc


def _live_candidates(
    tenant_id: str, hits: list[tuple[str, float]], cache: dict[str, dict[str, Any]]
) -> dict[str, float]:
    """Hits mapped through merge tombstones to active clusters, best score per cluster."""
    best: dict[str, float] = {}
    for cluster_id, score in hits:
        current, row = _repo.resolve_chain(tenant_id, cluster_id, cache)
        if row is None or str(row.get("status")) not in ops.LIVE_STATUSES:
            continue
        best[current] = max(score, best.get(current, -1.0))
    return best


def resolve(ctx: Any, req: VoiceResolveRequest) -> VoiceResolveResponse:  # noqa: C901, PLR0912, PLR0915
    """The resolve itself (record), free of the HTTP adapter."""
    tenant = ctx.tenant_id
    hour, assignment, source = req.hour_asset_id, req.assignment_id, req.source_asset_id
    cache: dict[str, dict[str, Any]] = {}

    # The hour's co-occurrence set: every hour speaker of this hour asset, this
    # assignment's with the fresh windows of the request, earlier ones as stored.
    stored = {
        _key(str(r["assignment_id"]), str(r["hour_speaker_id"])): r
        for r in _repo.hour_rows(tenant, hour)
    }
    current: dict[str, str] = {}
    for key, row in stored.items():
        if row.get("status") == "deleted" or not row.get("cluster_id"):
            continue
        cluster_id, crow = _repo.resolve_chain(tenant, str(row["cluster_id"]), cache)
        if crow is not None and str(crow.get("status")) in ops.LIVE_STATUSES:
            current[key] = cluster_id
    requested = {_key(assignment, s.hour_speaker_id): s for s in req.speakers}
    entries = [
        {"key": key, "windows": row.get("windows") or []}
        for key, row in stored.items()
        if row.get("status") != "deleted" and key not in requested
    ]
    entries += [{"key": key, "windows": s.windows} for key, s in requested.items()]
    pairs = co_occurring(entries)

    def partners(key: str) -> set[str]:
        return {b if a == key else a for a, b in pairs if key in (a, b)}

    identity_people = _persons(
        tenant,
        [
            s.identity.person_id
            for s in req.speakers
            if s.identity is not None and s.identity.person_id
        ],
    )

    def identity_of(speaker: Any) -> dict[str, Any]:
        known: dict[str, Any] = {}
        if speaker.identity is None:
            return known
        if speaker.identity.name:
            known["evidence_names"] = [speaker.identity.name]
        person = speaker.identity.person_id
        if person:
            info = identity_people.get(person) or {}
            if info.get("status") == "active":
                known["person_id"] = info["resolved_id"]
            else:
                logger.warning(
                    "Resolve named a person that is gone; ignored",
                    extra={"person_id": person, "status": info.get("status")},
                )
        return known

    results: dict[str, VoiceResolveResult] = {}
    touched: set[str] = set()
    proposals: list[str] = []
    kept: list[tuple[str, Any, list[float]]] = []
    pending: list[dict[str, Any]] = []
    centroids: dict[str, list[float]] = {}

    def defer(key: str, speaker: Any, reason: str) -> None:
        results[key] = VoiceResolveResult(
            hour_speaker_id=speaker.hour_speaker_id, status="deferred", reason=reason
        )

    # Reads and queries only.
    for key, speaker in sorted(requested.items(), key=lambda kv: -(kv[1].sentences or 0)):
        if not speaker.resolve:
            continue
        try:
            centroid = validate_centroid(speaker.centroid)
        except CentroidError as exc:
            raise BadRequestError(f"speakers[{speaker.hour_speaker_id}].centroid: {exc}") from exc
        centroids[key] = centroid
        row = stored.get(key)
        if row is not None:
            if row.get("status") == "deleted":
                defer(key, speaker, "voice_removed")
                continue
            cluster_id = current.get(key)
            if not cluster_id:
                defer(key, speaker, "cluster_gone")
                continue
            reference = None
            contribution = _repo.get_contribution(
                tenant, cluster_id, hour, assignment, speaker.hour_speaker_id
            )
            if contribution is not None:
                reference = ops.decoded([contribution])[0]["centroid"]
            if reference is None:
                reference = ops.cluster_centroid(_repo, tenant, cluster_id)
            score = cosine(centroid, reference) if reference else 1.0
            conflict = (
                identity_conflict(identity_of(speaker), _repo.get_cluster(tenant, cluster_id))
                if score >= KEEP and speaker.identity is not None
                else ""
            )
            if conflict:
                # The hour speaker keeps its voice, but its card now names someone the
                # cluster is bound to or named as someone else: a reviewer decides.
                defer(key, speaker, "name_conflict")
                pid = _repo.put_proposal(
                    tenant,
                    kind="name_conflict",
                    a=cluster_id,
                    score=score,
                    evidence={
                        "hour": hour,
                        "assignmentId": assignment,
                        "h": speaker.hour_speaker_id,
                    },
                    identity=(
                        "name_conflict",
                        cluster_id,
                        hour,
                        assignment,
                        speaker.hour_speaker_id,
                    ),
                )
                if pid:
                    proposals.append(pid)
                    results[key].proposal_ids.append(pid)
            elif score >= KEEP:
                kept.append((key, speaker, centroid))
                results[key] = VoiceResolveResult(
                    hour_speaker_id=speaker.hour_speaker_id,
                    status="kept",
                    global_speaker_id=cluster_id,
                    score=round(score, 4),
                )
            else:
                defer(key, speaker, "centroid_drift")
                pid = _repo.put_proposal(
                    tenant,
                    kind="same_voice",
                    a=cluster_id,
                    score=score,
                    evidence={
                        "hour": hour,
                        "assignmentId": assignment,
                        "h": speaker.hour_speaker_id,
                    },
                    identity=(
                        "centroid_drift",
                        cluster_id,
                        hour,
                        assignment,
                        speaker.hour_speaker_id,
                    ),
                )
                if pid:
                    proposals.append(pid)
                    results[key].proposal_ids.append(pid)
            continue
        if not enough_speech(speaker.sentences or 0, speaker.speech_seconds or 0.0):
            defer(key, speaker, "too_little_speech")
            continue
        pending.append({"key": key, "sentences": speaker.sentences or 0, "speaker": speaker})

    scored: dict[str, list[tuple[str, float]]] = {}
    blocked: dict[str, set[str]] = {}
    now_epoch = _wall()
    recent = _repo.recent_mints(tenant, now_epoch=now_epoch) if pending else []
    recent_centroids = {c: ops.cluster_centroid(_repo, tenant, c) for c in recent}
    for entry in pending:
        key, speaker = entry["key"], entry["speaker"]
        centroid = centroids[key]
        candidates = _live_candidates(tenant, _query(tenant, centroid), cache)
        for cluster_id, other in recent_centroids.items():
            if other is not None:
                live, row = _repo.resolve_chain(tenant, cluster_id, cache)
                if row is not None and str(row.get("status")) in ops.LIVE_STATUSES:
                    candidates[live] = max(cosine(centroid, other), candidates.get(live, -1.0))
        held = {current[p] for p in partners(key) if p in current}
        mine = identity_of(speaker)
        rows = _repo.get_clusters(tenant, list(candidates))
        for cluster_id, score in candidates.items():
            if identity_conflict(mine, rows.get(cluster_id)):
                held.add(cluster_id)
                if score >= MATCH:
                    pid = _repo.put_proposal(
                        tenant,
                        kind="name_conflict",
                        a=cluster_id,
                        score=score,
                        evidence={
                            "hour": hour,
                            "assignmentId": assignment,
                            "h": speaker.hour_speaker_id,
                        },
                        identity=(
                            "name_conflict",
                            cluster_id,
                            hour,
                            assignment,
                            speaker.hour_speaker_id,
                        ),
                    )
                    if pid:
                        proposals.append(pid)
        scored[key] = list(candidates.items())
        blocked[key] = held
    decisions = assign_one_to_one(pending, scored, blocked, pairs)

    to_mint = [e for e in pending if decisions[e["key"]].action != "match"]
    joins = [e for e in pending if decisions[e["key"]].action == "match"]
    if to_mint and int(_repo.counters(tenant).get("active") or 0) >= ACTIVE_CEILING:
        _count("VoiceRegistryFull")
        for entry in to_mint:
            defer(entry["key"], entry["speaker"], "registry_full")
        to_mint = []
    for entry in to_mint[MAX_MINTS_PER_CALL:]:
        defer(entry["key"], entry["speaker"], "mint_budget")
    to_mint = to_mint[:MAX_MINTS_PER_CALL]

    # Writes. The lease is taken only when something may mint, and before any
    # write, so a busy lease answers 503 with nothing written.
    owner = uuid.uuid4().hex
    started = _acquire_lease(tenant, owner) if to_mint else None
    minted: list[str] = []
    try:
        if started is not None:
            # Under the lease: clusters minted since the read above are scored again, so
            # two sources that met one new voice seconds apart converge on one cluster.
            fresh = [
                c
                for c in _repo.recent_mints(tenant, now_epoch=_wall())
                if c not in recent_centroids
            ]
            fresh_centroids = {c: ops.cluster_centroid(_repo, tenant, c) for c in fresh}
            fresh_rows = _repo.get_clusters(tenant, list(fresh_centroids))
            # The clusters this call already gives to a speaker: a co-occurring entry can
            # never take one of them, the same rule assign_one_to_one applied above. It
            # grows as each re-decision lands, so two co-occurring entries never both
            # take one fresh cluster.
            taken = {e["key"]: decisions[e["key"]].cluster for e in joins}
            for entry in list(to_mint):
                key = entry["key"]
                mine = identity_of(entry["speaker"])
                extra = [
                    (c, cosine(centroids[key], v))
                    for c, v in fresh_centroids.items()
                    if v is not None
                ]
                if not extra:
                    continue
                held = set(blocked.get(key) or set())
                for partner in partners(key):
                    if partner in current:
                        held.add(current[partner])
                    if partner in taken:
                        held.add(taken[partner])
                held |= {c for c, _ in extra if identity_conflict(mine, fresh_rows.get(c))}
                again = decide(scored.get(key, []) + extra, held)
                if again.action == "match":
                    decisions[key] = again
                    taken[key] = again.cluster
                    to_mint.remove(entry)
                    joins.append(entry)
        for entry in joins:
            key, speaker = entry["key"], entry["speaker"]
            decision: Decision = decisions[key]
            joined = _repo.join(
                tenant,
                cluster_id=decision.cluster,
                hour_id=hour,
                assignment_id=assignment,
                speaker=speaker.hour_speaker_id,
                centroid=centroids[key],
                sentences=speaker.sentences or 0,
                speech_ms=int((speaker.speech_seconds or 0) * 1000),
                windows=speaker.windows,
                source_asset_id=source,
            )
            ops.refresh_cluster(_repo, tenant, decision.cluster, new_member=joined)
            _add_evidence_names(tenant, decision.cluster, identity_of(speaker))
            current[key] = decision.cluster
            touched.add(decision.cluster)
            results[key] = VoiceResolveResult(
                hour_speaker_id=speaker.hour_speaker_id,
                status="matched" if joined else "kept",
                global_speaker_id=decision.cluster,
                score=round(decision.score, 4),
            )
        for entry in to_mint:
            key, speaker = entry["key"], entry["speaker"]
            if started is not None and _clock() - started > _SECTION_BUDGET_SECONDS:
                defer(key, speaker, "mint_budget")
                continue
            decision = decisions[key]
            number = _repo.next_number(tenant)
            cluster_id = ops.cluster_id_for(number)
            names = list(identity_of(speaker).get("evidence_names") or [])
            if not _repo.mint(
                tenant,
                cluster_id=cluster_id,
                number=number,
                hour_id=hour,
                assignment_id=assignment,
                speaker=speaker.hour_speaker_id,
                centroid=centroids[key],
                sentences=speaker.sentences or 0,
                speech_ms=int((speaker.speech_seconds or 0) * 1000),
                windows=speaker.windows,
                source_asset_id=source,
                evidence_names=names,
            ):
                defer(key, speaker, "retry")
                continue
            _repo.add_active(tenant, 1)
            ops.refresh_cluster(_repo, tenant, cluster_id)
            minted.append(cluster_id)
            current[key] = cluster_id
            touched.add(cluster_id)
            result = VoiceResolveResult(
                hour_speaker_id=speaker.hour_speaker_id,
                status="minted",
                global_speaker_id=cluster_id,
                number=number,
            )
            if decision.action == "mint_propose" and decision.cluster:
                pid = _repo.put_proposal(
                    tenant,
                    kind="same_voice",
                    a=cluster_id,
                    b=decision.cluster,
                    score=decision.score,
                )
                if pid:
                    proposals.append(pid)
                    result.proposal_ids.append(pid)
            results[key] = result
        if started is not None:
            _repo.record_recent_mints(tenant, owner=owner, cluster_ids=minted, now_epoch=_wall())
    finally:
        if started is not None:
            _repo.release_lease(tenant, owner=owner)

    for key, speaker, centroid in kept:
        cluster_id = current[key]
        _repo.put_row(
            _repo.contribution_item(
                tenant,
                cluster_id=cluster_id,
                hour_id=hour,
                assignment_id=assignment,
                speaker=speaker.hour_speaker_id,
                centroid=centroid,
                sentences=speaker.sentences or 0,
                speech_ms=int((speaker.speech_seconds or 0) * 1000),
                windows=speaker.windows,
                source_asset_id=source,
                heard_at=now_iso(),
            )
        )
        ops.refresh_cluster(_repo, tenant, cluster_id)
        _add_evidence_names(tenant, cluster_id, identity_of(speaker))
        touched.add(cluster_id)

    # The co-occurrence set stays current: windows refreshed on every known hour
    # speaker of this assignment, and a cannot-link row for every pair of distinct
    # clusters whose hour speakers share a window.
    for key, speaker in requested.items():
        if key in stored and stored[key].get("status") != "deleted":
            _repo.put_hour_windows(
                tenant, hour, assignment, speaker.hour_speaker_id, speaker.windows
            )
    for a, b in pairs:
        ga, gb = current.get(a), current.get(b)
        if ga and gb and ga != gb:
            _repo.put_cooc(tenant, ga, gb, hour_id=hour)

    merged, refused = _merge_pass(tenant, touched, proposals)
    in_hour_merged, in_hour_refused = _in_hour_merges(
        tenant, req, current, proposals, activity_context(ctx)
    )
    merged += in_hour_merged
    refused += in_hour_refused
    if proposals:
        _cap_proposals(tenant)

    response = VoiceResolveResponse(
        speakers=[results[k] for k in requested if k in results], merged=merged, refused=refused
    )
    _decorate(tenant, response)
    logger.info(
        "Resolved hour speakers against the voice registry",
        extra={
            "tenant_id": tenant,
            "hour_asset_id": hour,
            "statuses": sorted(r.status for r in response.speakers),
            "merged": len(merged),
            "proposals": len(proposals),
        },
    )
    return response


def _add_evidence_names(tenant: str, cluster_id: str, identity: dict[str, Any]) -> None:
    """Fold a joining or kept hour speaker's card names into its cluster (record).

    Only a mint stored names before, so a cluster joined by a speaker whose card names
    "Alice" could auto-merge with a cluster named "Bob" before the person bound. The
    caller has already refused a conflicting cluster, so this only adds names.
    """
    names = {str(n) for n in identity.get("evidence_names") or [] if str(n or "").strip()}
    if not names:
        return

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        have = set(current.get("evidence_names") or [])
        if names <= have:
            return None
        current["evidence_names"] = sorted(have | names)
        return current

    _repo.update_cluster(tenant, cluster_id, mutate)


def _merge_pass(
    tenant: str, touched: set[str], proposals: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Record step 5 for every cluster this call touched."""
    merged: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    gone: set[str] = set()
    for cluster_id in sorted(touched):
        if cluster_id in gone:
            continue
        row = _repo.get_cluster(tenant, cluster_id)
        if row is None or str(row.get("status")) != "active":
            continue
        centroid = ops.cluster_centroid(_repo, tenant, cluster_id)
        if centroid is None:
            continue
        hits = _live_candidates(tenant, _query(tenant, centroid), {})
        hits.pop(cluster_id, None)
        rows = _repo.get_clusters(tenant, list(hits))
        neighbours = [(rows[c], s) for c, s in hits.items() if c in rows]
        cannot = {c for c in hits if _repo.blocked(tenant, cluster_id, c)}
        verdict = merge_candidates(row, neighbours, cannot)
        if verdict.action == "merge":
            try:
                keep, lost = ops.merge_clusters(_repo, tenant, cluster_id, verdict.other)
            except ops.VoiceMergeRefused as exc:
                refused.append({"a": cluster_id, "b": verdict.other, "reason": exc.code})
                continue
            gone.add(lost)
            merged.append({"from": lost, "into": keep, "score": round(verdict.score, 4)})
        elif verdict.action == "propose":
            pid = _repo.put_proposal(
                tenant, kind=verdict.kind, a=cluster_id, b=verdict.other, score=verdict.score
            )
            if pid:
                proposals.append(pid)
    return merged, refused


def _in_hour_merges(
    tenant: str,
    req: VoiceResolveRequest,
    current: dict[str, str],
    proposals: list[str],
    activity: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Record step 6: the hour merged ``from`` into ``into`` by voice."""
    merged: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for merge in req.merges:
        into_key = _key(req.assignment_id, merge.into)
        from_key = _key(req.assignment_id, merge.from_)
        ga, gb = current.get(into_key), current.get(from_key)
        if not ga or not gb or ga == gb:
            continue
        try:
            keep, lost = ops.merge_clusters(_repo, tenant, ga, gb, ctx=activity)
        except ops.VoiceMergeRefused as exc:
            # The hour says one voice; the registry says the two clusters must stay
            # apart. The hour speaker's own share follows the hour, the rest stays.
            member = _repo.get_member(tenant, gb, req.hour_asset_id, req.assignment_id, merge.from_)
            if member is None:
                refused.append({"a": ga, "b": gb, "reason": exc.code})
                continue
            ops.move_hour_speaker(_repo, tenant, member, gb, ga)
            ops.refresh_cluster(_repo, tenant, ga, heard=False)
            ops.refresh_cluster(_repo, tenant, gb, heard=False)
            current[from_key] = ga
            pid = _repo.put_proposal(
                tenant,
                kind="merge_refused",
                a=ga,
                b=gb,
                evidence={
                    "hour": req.hour_asset_id,
                    "assignmentId": req.assignment_id,
                    "from": merge.from_,
                    "into": merge.into,
                },
            )
            if pid:
                proposals.append(pid)
            refused.append({"a": ga, "b": gb, "reason": exc.code})
            continue
        merged.append({"from": lost, "into": keep})
        current[from_key] = keep
        current[into_key] = keep
    return merged, refused


def _cap_proposals(tenant: str) -> None:
    open_rows = _repo.list_proposals(tenant)
    if len(open_rows) > MAX_OPEN_PROPOSALS:
        expired = _repo.expire_oldest(tenant, keep=MAX_OPEN_PROPOSALS)
        _count("VoiceProposalsOverflow", max(1, expired))


def _decorate(tenant: str, response: VoiceResolveResponse) -> None:
    """Each result's current cluster number and bound person (merges followed).

    Reads every chain afresh rather than through the request's cluster cache: the merge
    passes above tombstone clusters after the cache was filled, so a cached row would
    report a merged loser as live.
    """
    ids = [r.global_speaker_id for r in response.speakers if r.global_speaker_id]
    rows: dict[str, dict[str, Any]] = {}
    for cluster_id in ids:
        live, row = _repo.resolve_chain(tenant, str(cluster_id), {})
        if row is not None:
            rows[str(cluster_id)] = {**row, "_live": live}
    people = _persons(tenant, [str(r.get("person_id") or "") for r in rows.values()])
    for result in response.speakers:
        row = rows.get(str(result.global_speaker_id or ""))
        if row is None:
            continue
        result.global_speaker_id = row["_live"]
        result.number = int(row.get("number") or 0)
        person = str(row.get("person_id") or "")
        info = people.get(person) or {}
        if person and info.get("status") == "active":
            result.person_id = info["resolved_id"]
            result.person_name = info.get("name") or None


def _acquire_lease(tenant_id: str, owner: str) -> float:
    deadline = _clock() + _LEASE_WAIT_SECONDS
    while True:
        if _repo.acquire_lease(
            tenant_id, owner=owner, now_epoch=_wall(), lease_seconds=_LEASE_SECONDS
        ):
            return _clock()
        if _clock() >= deadline:
            _count("VoiceMintBusy")
            raise VoiceMintBusyError()
        _sleep(random.uniform(_POLL_MIN_SECONDS, _POLL_MAX_SECONDS))  # noqa: S311 - jitter


# ---------------------------------------------------------------- bind


@app.post("/entities/voices/bind")
@tracer.capture_method
def bind_voices():
    """Bind resolved hour speakers' clusters to the persons their cards name."""
    ctx = get_current_context()
    req = parse_request_body(app, VoiceBindRequest)
    _require_registry_caller(ctx, req.authorization)
    try:
        return json_response(bind(ctx, req))
    except VoiceRegistryConflict as exc:
        raise VoiceRegistryBusyError(f"{exc} [VOICE_REGISTRY_CONFLICT]") from exc


def bind(ctx: Any, req: VoiceBindRequest) -> VoiceBindResponse:
    """Record bind an unbound cluster; split off an hour speaker whose card names
    someone else than its cluster's person (the card wins for its hour)."""
    tenant = ctx.tenant_id
    activity = activity_context(ctx)
    response = VoiceBindResponse()
    people = _persons(tenant, [b.person_id for b in req.bindings])
    for binding in req.bindings:
        info = people.get(binding.person_id) or {}
        if info.get("status") != "active":
            response.skipped.append(
                {"hourSpeakerId": binding.hour_speaker_id, "reason": "person_gone"}
            )
            continue
        person = str(info["resolved_id"])
        row = _repo.get_hour_row(
            tenant, req.hour_asset_id, req.assignment_id, binding.hour_speaker_id
        )
        if row is None or row.get("status") == "deleted" or not row.get("cluster_id"):
            response.skipped.append(
                {"hourSpeakerId": binding.hour_speaker_id, "reason": "unresolved"}
            )
            continue
        cluster_id, cluster = _repo.resolve_chain(tenant, str(row["cluster_id"]))
        if cluster is None or str(cluster.get("status")) not in ops.LIVE_STATUSES:
            response.skipped.append(
                {"hourSpeakerId": binding.hour_speaker_id, "reason": "cluster_gone"}
            )
            continue
        bound = str(cluster.get("person_id") or "")
        if bound == person:
            continue
        if not bound:
            ops.bind_cluster(_repo, tenant, cluster_id, person, via=binding.via, ctx=activity)
            response.bound.append(
                {
                    "hourSpeakerId": binding.hour_speaker_id,
                    "globalSpeakerId": cluster_id,
                    "personId": person,
                }
            )
            continue
        member = (req.hour_asset_id, req.assignment_id, binding.hour_speaker_id)
        try:
            target = ops.split_members(
                _repo,
                tenant,
                cluster_id,
                [member],
                decided_by="voice-registry",
                reason="bind_conflict",
            )
        except ValueError:
            # The cluster has no other member: the conflict is inside this one hour
            # speaker, so nothing can be split off. A reviewer decides.
            target = ""
        else:
            ops.bind_cluster(_repo, tenant, target, person, via=binding.via, ctx=activity)
            response.split.append(
                {
                    "hourSpeakerId": binding.hour_speaker_id,
                    "from": cluster_id,
                    "globalSpeakerId": target,
                }
            )
        pid = _repo.put_proposal(
            tenant,
            kind="bind_conflict",
            a=cluster_id,
            b=target,
            evidence={
                "hour": req.hour_asset_id,
                "assignmentId": req.assignment_id,
                "h": binding.hour_speaker_id,
                "personId": person,
            },
            identity=(
                "bind_conflict",
                req.hour_asset_id,
                req.assignment_id,
                binding.hour_speaker_id,
            ),
        )
        if pid:
            response.proposal_ids.append(pid)
    for conflict in req.conflicts:
        pid = _repo.put_proposal(
            tenant,
            kind="voice_tag_conflict",
            a=conflict.cluster_person_id,
            b=conflict.tag_person_id,
            evidence={
                "hour": req.hour_asset_id,
                "assignmentId": req.assignment_id,
                "h": conflict.hour_speaker_id,
            },
            identity=(
                "voice_tag_conflict",
                req.hour_asset_id,
                req.assignment_id,
                conflict.hour_speaker_id,
            ),
        )
        if pid:
            response.proposal_ids.append(pid)
    if response.proposal_ids:
        _cap_proposals(tenant)
    return response


# ---------------------------------------------------------------- labels


@app.get("/entities/voices/labels")
@tracer.capture_method
def voice_labels():
    """Who each hour speaker of an asset is now, and the named persons' current names.

    Works in every mode: with no registry rows it answers ``persons`` only. No vectors,
    no scores.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    asset_id = str(params.get("assetId") or "").strip()
    if not asset_id or "#" in asset_id or len(asset_id) > 128:
        raise BadRequestError("assetId is required")
    person_ids = [p.strip() for p in str(params.get("personIds") or "").split(",") if p.strip()]
    if len(person_ids) > _MAX_LABEL_PERSONS:
        raise BadRequestError(f"personIds names at most {_MAX_LABEL_PERSONS} persons")
    if any("#" in p or len(p) > 128 for p in person_ids):
        raise BadRequestError("personIds holds entity ids")
    return json_response(labels(ctx.tenant_id, asset_id, person_ids))


def labels(tenant: str, asset_id: str, person_ids: list[str]) -> VoiceLabelsResponse:
    speakers: dict[str, VoiceLabelSpeaker] = {}
    cache: dict[str, dict[str, Any]] = {}
    bound: dict[str, str] = {}
    vias: dict[str, str] = {}
    for row in _repo.hour_rows(tenant, asset_id):
        key = _key(str(row["assignment_id"]), str(row["hour_speaker_id"]))
        if row.get("status") == "deleted" or not row.get("cluster_id"):
            speakers[key] = VoiceLabelSpeaker(status="deleted")
            continue
        cluster_id, cluster = _repo.resolve_chain(tenant, str(row["cluster_id"]), cache)
        if cluster is None or str(cluster.get("status")) == "deleted":
            speakers[key] = VoiceLabelSpeaker(status="deleted")
            continue
        speakers[key] = VoiceLabelSpeaker(
            status="active", global_speaker_id=cluster_id, number=int(cluster.get("number") or 0)
        )
        if cluster.get("person_id"):
            bound[key] = str(cluster["person_id"])
            vias[key] = str(cluster.get("bound_via") or "")
    people = _persons(tenant, list(bound.values()) + person_ids)
    for key, person in bound.items():
        info = people.get(person) or {}
        if info.get("status") == "active":
            speakers[key].person_id = info["resolved_id"]
            speakers[key].person_name = info.get("name") or None
            speakers[key].bound_via = vias.get(key) or None
    persons = {
        p: VoiceLabelPerson(
            status=str(people[p]["status"]),
            name=people[p].get("name"),
            resolved_id=people[p].get("resolved_id"),
        )
        for p in person_ids
        if p in people
    }
    return VoiceLabelsResponse(
        voice_matching=_effective(tenant) == VOICEPRINTS_PERSISTENT,
        speakers=speakers,
        persons=persons,
    )


# ---------------------------------------------------------------- a person's voices


@app.get("/entities/<entity_id>/voices")
@tracer.capture_method
def list_person_voices(entity_id: str):
    """The voice clusters bound to a person, each with where its voice was heard.

    A read of the person (``entities:read``). No vectors and no scores: the cluster, how
    and when it was bound, its stored-sample count, and one entry per hour speaker from
    the registry's membership rows, newest first. The turns of each hour speaker are rows
    of that hour's ``audio.speaker-turns`` lane, read from the Asset Service.
    """
    ctx = get_current_context()
    if not entity_id or "#" in entity_id or len(entity_id) > 128:
        raise BadRequestError("invalid entity id")
    if _entities.get(ctx.tenant_id, entity_id, with_metadata=False) is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    items = [
        c.model_dump(mode="json", by_alias=True, exclude_none=True)
        for c in person_voices(ctx.tenant_id, entity_id)
    ]
    # Every cluster bound to the person is one page: a person has a handful of voice
    # models (one per merged identity at most, record), never an unbounded list.
    return paginated_response(items, next_cursor=None, page_size=len(items), convert_case=False)


def person_voices(tenant: str, person_id: str) -> list[PersonVoiceCluster]:
    """The live clusters whose ``VOICEPERSON#`` row and own ``person_id`` name the person."""
    cache: dict[str, dict[str, Any]] = {}
    bound: dict[str, dict[str, Any]] = {}
    for pointer in _repo.person_clusters(tenant, person_id):
        cluster_id, row = _repo.resolve_chain(tenant, pointer, cache)
        if row is None or str(row.get("status")) not in ops.LIVE_STATUSES:
            continue
        # The pointer row and the cluster's binding change in two writes; the cluster
        # row is the binding, so a pointer it no longer agrees with names nobody.
        if str(row.get("person_id") or "") != person_id:
            continue
        bound[cluster_id] = row
    out: list[PersonVoiceCluster] = []
    for cluster_id, row in sorted(bound.items(), key=lambda kv: int(kv[1].get("number") or 0)):
        samples = {
            (str(c["hour_asset_id"]), str(c["assignment_id"]), str(c["hour_speaker_id"])): c
            for c in _repo.contribution_summaries(tenant, cluster_id)
        }
        appearances: list[PersonVoiceAppearance] = []
        for member in _repo.members(tenant, cluster_id):
            key = (
                str(member["hour_asset_id"]),
                str(member["assignment_id"]),
                str(member["hour_speaker_id"]),
            )
            sample = samples.get(key)
            appearances.append(
                PersonVoiceAppearance(
                    hour_asset_id=key[0],
                    assignment_id=key[1],
                    hour_speaker_id=key[2],
                    source_asset_id=str(member.get("source_asset_id") or "") or None,
                    heard_at=str((sample or member).get("heard_at") or "") or None,
                    sentences=int(sample.get("sentences") or 0) if sample else None,
                    speech_ms=int(sample.get("speech_ms") or 0) if sample else None,
                    sample_stored=sample is not None,
                )
            )
        appearances.sort(key=lambda a: a.heard_at or "", reverse=True)
        out.append(
            PersonVoiceCluster(
                global_speaker_id=cluster_id,
                number=int(row.get("number") or 0),
                status=str(row.get("status") or ""),
                bound_via=str(row.get("bound_via") or "") or None,
                bound_at=str(row.get("bound_at") or "") or None,
                first_heard_at=str(row.get("first_heard_at") or "") or None,
                last_heard_at=str(row.get("last_heard_at") or "") or None,
                sample_count=len(samples),
                sentences=int(row.get("sentences") or 0),
                speech_ms=int(row.get("speech_ms") or 0),
                appearance_count=len(appearances),
                appearances=appearances[:MAX_PERSON_VOICE_APPEARANCES],
                appearances_truncated=len(appearances) > MAX_PERSON_VOICE_APPEARANCES,
            )
        )
    return out


# ---------------------------------------------------------------- review


def _cluster_view(tenant: str, cluster_id: str) -> VoiceClusterResponse:
    row = _repo.get_cluster(tenant, cluster_id)
    if row is None:
        raise NotFoundError(f"voice cluster {cluster_id} not found")
    return VoiceClusterResponse(
        global_speaker_id=cluster_id,
        number=int(row.get("number") or 0),
        status=str(row.get("status") or ""),
        person_id=row.get("person_id") or None,
        merged_into=row.get("merged_into") or None,
    )


def _check_cluster_id(cluster_id: str) -> None:
    if not cluster_id.startswith("vs_") or not cluster_id[3:].isdigit():
        raise BadRequestError("a global speaker id is vs_{n}")


def _human_merge(ctx: Any, a: str, b: str) -> tuple[str, str]:
    try:
        return ops.merge_clusters(_repo, ctx.tenant_id, a, b, ctx=activity_context(ctx))
    except ops.VoiceMergeRefused as exc:
        if exc.code == "VOICE_NOT_FOUND":
            raise NotFoundError(str(exc)) from exc
        raise VoiceMergeConflictError(exc.code, str(exc)) from exc
    except VoiceRegistryConflict as exc:
        raise VoiceRegistryBusyError(f"{exc} [VOICE_REGISTRY_CONFLICT]") from exc


@app.get("/entities/voices/proposals")
@tracer.capture_method
def list_voice_proposals():
    """Open voice proposals, oldest first. They name clusters, never people's names."""
    ctx = get_current_context()
    items = [
        VoiceProposalResponse(
            proposal_id=str(r["proposal_id"]),
            kind=str(r.get("kind") or ""),
            a=str(r.get("a") or ""),
            b=r.get("b") or None,
            score=float(r["score"]) if r.get("score") is not None else None,
            status=str(r.get("status") or ""),
            created_at=str(r.get("created_at") or ""),
            evidence=r.get("evidence") or None,
        )
        for r in _repo.list_proposals(ctx.tenant_id)
    ]
    return json_response(VoiceProposalListResponse(items=items))


@app.post("/entities/voices/proposals/<proposal_id>/decide")
@tracer.capture_method
def decide_voice_proposal(proposal_id: str):
    """``merge`` (the safeguards still apply), ``keep_distinct`` (a cannot-link row) or
    ``dismiss``."""
    ctx = get_current_context()
    req = parse_request_body(app, VoiceProposalDecision)
    if "#" in proposal_id:
        raise BadRequestError("invalid proposal id")
    row = _repo.get_proposal(ctx.tenant_id, proposal_id)
    if row is None:
        raise NotFoundError(f"voice proposal {proposal_id} not found")
    if row.get("status") != "open":
        raise VoiceMergeConflictError("VOICE_PROPOSAL_CLOSED", "the proposal is already decided")
    # One per-kind rule with the identity review queue (person-faces): a merge or a
    # cluster keep-distinct only between two vs_ clusters, never a merge on a bind
    # conflict, bind_to on a name or bind conflict, choose on a voice-tag conflict.
    kind = f"voice.{row.get('kind') or ''}"
    decision = req.model_dump(exclude_none=True)
    try:
        status = _applier.apply(ctx.tenant_id, kind, row, decision, user_id=ctx.user_id or "")
    except ApplyRefused as exc:
        if exc.code in _SHAPE_REFUSALS:
            raise BadRequestError(
                f"a {row.get('kind')} proposal cannot be decided as {req.decision}: {exc}"
            ) from exc
        if exc.code == "VOICE_NOT_FOUND":
            raise NotFoundError(str(exc)) from exc
        raise VoiceMergeConflictError(exc.code, str(exc)) from exc
    except VoiceRegistryConflict as exc:
        raise VoiceRegistryBusyError(f"{exc} [VOICE_REGISTRY_CONFLICT]") from exc
    _repo.decide_proposal(ctx.tenant_id, proposal_id, status=status, decided_by=ctx.user_id or "")
    return json_response({"proposalId": proposal_id, "status": status})


@app.post("/entities/voices/<cluster_id>/merge")
@tracer.capture_method
def merge_voice(cluster_id: str):
    """Fold this cluster and ``into`` together (the older survives)."""
    ctx = get_current_context()
    _check_cluster_id(cluster_id)
    req = parse_request_body(app, VoiceMergeRequest)
    keep, _lost = _human_merge(ctx, cluster_id, req.into)
    return json_response(_cluster_view(ctx.tenant_id, keep))


@app.post("/entities/voices/<cluster_id>/split")
@tracer.capture_method
def split_voice(cluster_id: str):
    """Move the named hour speakers to a new, unbound cluster kept distinct from this one."""
    ctx = get_current_context()
    _check_cluster_id(cluster_id)
    req = parse_request_body(app, VoiceSplitRequest)
    row = _repo.get_cluster(ctx.tenant_id, cluster_id)
    if row is None or str(row.get("status")) != "active":
        raise NotFoundError(f"active voice cluster {cluster_id} not found")
    try:
        target = ops.split_members(
            _repo,
            ctx.tenant_id,
            cluster_id,
            [(m.hour_asset_id, m.assignment_id, m.hour_speaker_id) for m in req.members],
            decided_by=ctx.user_id or "",
            reason="split",
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    except VoiceRegistryConflict as exc:
        raise VoiceRegistryBusyError(f"{exc} [VOICE_REGISTRY_CONFLICT]") from exc
    return json_response(_cluster_view(ctx.tenant_id, target))


@app.post("/entities/voices/<cluster_id>/person")
@tracer.capture_method
def set_voice_person(cluster_id: str):
    """A reviewer binds the cluster to a person (``bound_via: confirmed``) or unbinds it."""
    ctx = get_current_context()
    _check_cluster_id(cluster_id)
    req = parse_request_body(app, VoicePersonRequest)
    row = _repo.get_cluster(ctx.tenant_id, cluster_id)
    if row is None or str(row.get("status")) != "active":
        raise NotFoundError(f"active voice cluster {cluster_id} not found")
    person = None
    if req.person_id:
        info = _persons(ctx.tenant_id, [req.person_id]).get(req.person_id) or {}
        if info.get("status") != "active":
            raise NotFoundError(f"person {req.person_id} not found")
        person = str(info["resolved_id"])
    try:
        ops.bind_cluster(
            _repo, ctx.tenant_id, cluster_id, person, via="confirmed", ctx=activity_context(ctx)
        )
    except VoiceRegistryConflict as exc:
        raise VoiceRegistryBusyError(f"{exc} [VOICE_REGISTRY_CONFLICT]") from exc
    return json_response(_cluster_view(ctx.tenant_id, cluster_id))

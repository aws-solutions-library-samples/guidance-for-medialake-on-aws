"""The tenant face-cluster registry — global face ids for unnamed faces (person-faces).

``POST /entities/faces/clusters/resolve``          resolve a scope's faces (pipeline)
``POST /entities/faces/clusters/bind``             bind them to persons by evidence (pipeline)
``POST /entities/faces/clusters/retire``           drop a scope's older numbering (pipeline)
``POST /entities/faces/proposals``                 raise a ``face.match`` item (pipeline)
``GET  /entities/faces/labels``                    who each face of an asset is now
``GET  /entities/faces/proposals``                 open face questions for a reviewer
``POST /entities/faces/clusters/<id>/merge``       fold one cluster into another
``POST /entities/faces/clusters/<id>/split``       move faces to a new cluster
``POST /entities/faces/clusters/<id>/person``      bind or unbind a person

A **global face** is one face cluster in one tenant (``fc_{n}``, shown "Face {n}"). Under
the tenant face switch ``persistent``, ``assign-asset-faces`` (VoD) and
``assign-hour-faces`` (live) send each scope's faces here (a scope is a VoD asset or a
live hour asset); the registry matches, mints and merges clusters under the safeguards
of :mod:`domain.face_registry` and answers which global face and person each face is.
The pipeline routes take a service principal, a ``policyRef`` + ``runId`` authorization,
``entities.faces:resolve`` and the effective mode ``persistent``, each checked here. The
registry never mints a person; binding links a cluster to a person the pipeline already
resolved by name-card evidence, or that a reviewer chose.

The vectors live in the tenant's registry collection (``…-fc-…``,
``infra/face_cluster_provisioner.py``), never in a face index: ``identify`` does not see
them. Only a ``card`` or ``confirmed`` binding enrolls the cluster's crops in the person's
default index (``infra/face_enrollment.py``).
"""

from __future__ import annotations

import base64
import binascii
import random
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from aws_lambda_powertools.metrics import MetricUnit
from domain.face_registry import (
    ACTIVE_CEILING,
    KEEP,
    MATCH,
    MAX_MINTS_PER_CALL,
    MAX_OPEN_PROPOSALS,
    SEARCH_MAX_FACES,
    SEARCH_THRESHOLD,
    Decision,
    assign_one_to_one,
    cluster_id_for,
    decide,
    enough_evidence,
    identity_conflict,
    is_cluster_id,
    merge_candidates,
    pair_key,
    record_voice_scope,
    usable_crop,
)
from domain.face_settings import FACES_PERSISTENT
from handler import app, logger, metrics, tracer
from infra import face_cluster_provisioner as provisioner
from infra import face_enrollment
from infra import face_registry_ops as ops
from infra.face_registry_repository import FaceRegistryConflict, FaceRegistryRepository, now_iso
from infra.identity_repository import IdentityRepository
from infra.rekognition import CropUnavailableError, NoFaceInCropError
from infra.repositories import EntityRepository
from routes._provenance import activity_context
from routes.face_settings import effective_mode_for, require_face_mode
from routes.voices import _persons

from models import (
    MAX_FACE_LABEL_PERSONS,
    FaceClusterBindRequest,
    FaceClusterBindResponse,
    FaceClusterMergeRequest,
    FaceClusterPersonRequest,
    FaceClusterResolveRequest,
    FaceClusterResolveResponse,
    FaceClusterResponse,
    FaceClusterResult,
    FaceClusterRetireRequest,
    FaceClusterRetireResponse,
    FaceClusterSplitRequest,
    FaceLabelFace,
    FaceLabelsResponse,
    FaceMatchProposalRequest,
    FaceProposalListResponse,
    FaceProposalResponse,
    PersonFaceAppearance,
    PersonFaceAppearancesResponse,
    PersonFaceCluster,
    VoiceLabelPerson,
)
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import DependencyUnavailableError, ForbiddenError, MediaLakeError

_repo = FaceRegistryRepository()
_identity = IdentityRepository()
_entities = EntityRepository()

#: Lease numbers of the face-mint lease (``face_mint.py``), for the same reasons.
_LEASE_SECONDS = 20.0
_SECTION_BUDGET_SECONDS = 10.0
_LEASE_WAIT_SECONDS = 15.0
_POLL_MIN_SECONDS = 0.1
_POLL_MAX_SECONDS = 0.4

_clock = time.monotonic
_wall = time.time
_sleep = time.sleep


class FaceClusterBusyError(MediaLakeError):
    """503: the tenant's face-cluster mint lease could not be taken; nothing was written."""

    def __init__(self) -> None:
        super().__init__(
            "another face-cluster mint for this tenant is in progress; nothing was written — "
            "retry [FACE_CLUSTER_BUSY]",
            error_code="FACE_CLUSTER_BUSY",
            status_code=503,
        )


class FaceRegistryBusyError(MediaLakeError):
    """503: a cluster row kept changing under its conditional update."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="FACE_REGISTRY_CONFLICT", status_code=503)


class FaceServiceBusyError(MediaLakeError):
    """503: Rekognition throttled after the SDK's retries; nothing was written."""

    def __init__(self) -> None:
        super().__init__(
            "the face service is busy; retry [FACE_SERVICE_BUSY]",
            error_code="FACE_SERVICE_BUSY",
            status_code=503,
        )


class FaceMergeConflictError(MediaLakeError):
    """409: a safeguard refuses this merge; ``error_code`` names the rule."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{message} [{code}]", error_code=code, status_code=409)


def _count(name: str, value: int = 1) -> None:
    try:
        metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)
    except Exception:  # noqa: BLE001 — telemetry never changes an answer
        logger.warning("face registry metric not emitted", extra={"metric": name})


def _require_registry_caller(ctx: Any, authorization: Any) -> None:
    """The unattended pipeline path, and only that."""
    if getattr(ctx, "principal_type", "user") != "service":
        raise ForbiddenError("the face registry's pipeline routes accept service principals only")
    if not (authorization.policy_ref and authorization.run_id):
        raise ForbiddenError("the face registry requires a policyRef + runId authorization")
    if not ctx.has_permission("entities.faces:resolve"):
        raise ForbiddenError("entities.faces:resolve is required")
    require_face_mode(ctx, FACES_PERSISTENT)


def _key(assignment_id: str, face: str) -> str:
    return f"{assignment_id}/{face}"


def _collection(tenant_id: str) -> str:
    try:
        return provisioner.ensure_collection(tenant_id)
    except provisioner.RegistryCollectionBusy as exc:
        raise FaceClusterBusyError() from exc


def _is_throttle(exc: Exception) -> bool:
    code = str(getattr(exc, "response", {}).get("Error", {}).get("Code") or "")
    return code in {"ThrottlingException", "ProvisionedThroughputExceededException"}


def _guard(call: Any) -> Any:
    """Run a resolve step; registry conflicts and Rekognition throttling become 503s."""
    try:
        return call()
    except FaceRegistryConflict as exc:
        raise FaceRegistryBusyError(f"{exc} [FACE_REGISTRY_CONFLICT]") from exc
    except Exception as exc:
        if _is_throttle(exc):
            _count("FaceServiceBusy")
            raise FaceServiceBusyError() from exc
        raise


# ---------------------------------------------------------------- resolve


@app.post("/entities/faces/clusters/resolve")
@tracer.capture_method
def resolve_face_clusters():
    """Resolve a scope's faces to tenant-wide global faces."""
    ctx = get_current_context()
    req = parse_request_body(app, FaceClusterResolveRequest)
    _require_registry_caller(ctx, req.authorization)
    for face in req.faces:
        for crop in face.crops:
            if not ops.crop_in_tenant(ctx.tenant_id, crop.key):
                raise ForbiddenError(f"faces[{face.face_id}].crops: a crop outside the tenant")
    return json_response(_guard(lambda: resolve(ctx, req)))


#: Rekognition reads a resolve issues at once. Only the Rekognition client (thread-safe)
#: runs on the pool; every registry row is still read on the request thread.
REKOGNITION_READ_CONCURRENCY = 8


class _Reads:
    """A resolve's Rekognition reads, issued together and answered in the request's order.

    ``search_faces`` and ``compare_faces`` read only: they change no row and no vector, so
    issuing them up front gives the serial logic below the same answers it would have got
    one call at a time. A call's exception is kept and raised where the serial logic
    consumes that answer, so a failure surfaces at the same point as before.
    """

    def __init__(self) -> None:
        self._answers: dict[tuple[str, ...], tuple[Any, BaseException | None]] = {}

    def prefetch(self, calls: dict[tuple[str, ...], Any]) -> None:
        todo = [(k, fn) for k, fn in calls.items() if k not in self._answers]
        if not todo:
            return

        def run(fn: Any) -> tuple[Any, BaseException | None]:
            try:
                return fn(), None
            except Exception as exc:  # noqa: BLE001 — raised again where it is consumed
                return None, exc

        with ThreadPoolExecutor(max_workers=REKOGNITION_READ_CONCURRENCY) as pool:
            for (key, _fn), answer in zip(
                todo, pool.map(run, [fn for _k, fn in todo]), strict=True
            ):
                self._answers[key] = answer

    def get(self, key: tuple[str, ...], fn: Any) -> Any:
        if key not in self._answers:
            return fn()
        value, exc = self._answers[key]
        if exc is not None:
            raise exc
        return value


def _search_call(collection: str, key: str) -> Any:
    return lambda: ops.rekognition().search_faces(
        collection,
        bucket=ops.derived_bucket(),
        key=key,
        max_faces=SEARCH_MAX_FACES,
        threshold=SEARCH_THRESHOLD,
    )


def _compare_call(source_key: str, target_key: str) -> Any:
    """A CompareFaces read: the similarity, or ``None`` when a crop cannot be read."""

    def call() -> float | None:
        try:
            return ops.rekognition().compare_faces(
                bucket=ops.derived_bucket(), source_key=source_key, target_key=target_key
            )
        except CropUnavailableError:
            # A replaced registry crop (a recent mint's, a contribution's reference):
            # this one comparison has no answer; the resolve goes on.
            logger.warning(
                "Face registry compare skipped: a crop is unavailable",
                extra={"source_key": source_key, "target_key": target_key},
            )
            return None

    return call


def _search(
    tenant: str,
    collection: str,
    crops: list[dict[str, Any]],
    cache: dict,
    reads: _Reads | None = None,
) -> dict[str, list[float]]:
    """Per live cluster, the best similarity of each crop that hit it (step 3)."""
    reads = reads or _Reads()
    per_cluster: dict[str, list[float]] = {}
    for crop in crops:
        try:
            key = str(crop["key"])
            hits = reads.get(("search", collection, key), _search_call(collection, key))
        except (NoFaceInCropError, CropUnavailableError):
            continue
        except Exception as exc:  # noqa: BLE001 — nothing written yet
            if _is_throttle(exc):
                raise
            logger.exception("Face registry search failed", extra={"tenant_id": tenant})
            raise DependencyUnavailableError(
                "face registry", "the registry search failed; nothing was written"
            ) from exc
        owners = _repo.vector_clusters(tenant, [h["face_id"] for h in hits])
        best: dict[str, float] = {}
        for hit in hits:
            cluster_id = owners.get(hit["face_id"])
            if not cluster_id:
                continue
            live, row = _repo.resolve_chain(tenant, cluster_id, cache)
            if row is None or str(row.get("status")) not in ops.LIVE_STATUSES:
                continue
            best[live] = max(float(hit["similarity"]), best.get(live, -1.0))
        for cluster_id, score in best.items():
            per_cluster.setdefault(cluster_id, []).append(score)
    return per_cluster


def _compare_recent(
    crops: list[dict[str, Any]], recent: list[dict[str, str]], reads: _Reads | None = None
) -> dict[str, list[float]]:
    """CompareFaces of each crop against each recent mint's crop (no index visibility)."""
    reads = reads or _Reads()
    out: dict[str, list[float]] = {}
    for mint in recent:
        target = mint.get("crop_key") or ""
        if not target:
            continue
        scores = [
            reads.get(
                ("compare", str(crop["key"]), target), _compare_call(str(crop["key"]), str(target))
            )
            for crop in crops
        ]
        hits = [s for s in scores if s is not None and s > 0]
        if hits:
            out[mint["cluster_id"]] = hits
    return out


def resolve(ctx: Any, req: FaceClusterResolveRequest) -> FaceClusterResolveResponse:  # noqa: C901, PLR0912, PLR0915
    """The resolve itself, free of the HTTP adapter."""
    tenant = ctx.tenant_id
    scope, assignment, source = req.scope_asset_id, req.assignment_id, req.source_asset_id
    collection = _collection(tenant)
    cache: dict[str, dict[str, Any]] = {}

    stored = {
        _key(str(r["assignment_id"]), str(r["hour_face_id"])): r for r in _repo.refs(tenant, scope)
    }
    current: dict[str, str] = {}
    for key, row in stored.items():
        if row.get("status") == "deleted" or not row.get("cluster_id"):
            continue
        live, crow = _repo.resolve_chain(tenant, str(row["cluster_id"]), cache)
        if crow is not None and str(crow.get("status")) in ops.LIVE_STATUSES:
            current[key] = live
    requested = {_key(assignment, f.face_id): f for f in req.faces}

    # The scope's co-occurrence set: the caller's pairs, plus frame overlaps between this
    # assignment's stored and requested faces (frame indexes are per scope and numbering).
    pairs: set[tuple[str, str]] = {
        pair_key(_key(assignment, a), _key(assignment, b)) for a, b in req.cooccurring
    }
    frames: dict[str, set[int]] = {
        key: {int(f) for f in row.get("frames") or []}
        for key, row in stored.items()
        if row.get("status") != "deleted" and str(row.get("assignment_id")) == assignment
    }
    for key, face in requested.items():
        frames[key] = set(face.frames)
    keys_sorted = sorted(frames)
    for i, a in enumerate(keys_sorted):
        for b in keys_sorted[i + 1 :]:
            if frames[a] & frames[b]:
                pairs.add(pair_key(a, b))

    def partners(key: str) -> set[str]:
        return {b if a == key else a for a, b in pairs if key in (a, b)}

    people = _persons(
        tenant,
        [
            f.identity.person_id
            for f in req.faces
            if f.identity is not None and f.identity.person_id
        ],
    )

    def identity_of(face: Any) -> dict[str, Any]:
        known: dict[str, Any] = {}
        if face.identity is None:
            return known
        if face.identity.name and face.identity.name_source in ("card", "confirmed"):
            known["evidence_names"] = [face.identity.name]
        person = face.identity.person_id
        if person:
            info = people.get(person) or {}
            if info.get("status") == "active":
                known["person_id"] = info["resolved_id"]
            else:
                logger.warning(
                    "Resolve named a person that is gone; ignored", extra={"person_id": person}
                )
        return known

    results: dict[str, FaceClusterResult] = {}
    touched: set[str] = set()
    proposals: list[str] = []
    kept: list[tuple[str, Any, list[dict[str, Any]]]] = []
    pending: list[dict[str, Any]] = []
    crops_of: dict[str, list[dict[str, Any]]] = {}

    def defer(key: str, face: Any, reason: str) -> None:
        results[key] = FaceClusterResult(face_id=face.face_id, status="deferred", reason=reason)

    def propose(key: str, **kwargs: Any) -> None:
        pid = _repo.put_proposal(tenant, **kwargs)
        if pid:
            proposals.append(pid)
            if key in results:
                results[key].proposal_ids.append(pid)

    def refs_for(face: Any) -> list[dict[str, Any]]:
        return [
            {"asset_id": scope, "time_ms": int(c.frame_time_ms), "crop_key": c.key}
            for c in face.crops[:3]
        ]

    # Reads and searches only. The kept faces' drift checks are CompareFaces
    # reads, so they are issued together first (their contribution rows are read here, on
    # this thread, as the loop below reads them).
    reads = _Reads()
    drift_calls: dict[tuple[str, ...], Any] = {}
    for key, face in requested.items():
        row = stored.get(key)
        if (
            not face.resolve
            or row is None
            or row.get("status") == "deleted"
            or not current.get(key)
        ):
            continue
        crops = [c.model_dump() for c in face.crops]
        first = ([c for c in crops if usable_crop(c)] or crops)[:1]
        contribution = _repo.get_contribution(tenant, current[key], scope, assignment, face.face_id)
        reference = ((contribution or {}).get("crop_keys") or [""])[0]
        if first and reference:
            source_key = str(first[0]["key"])
            drift_calls[("compare", source_key, str(reference))] = _compare_call(
                source_key, str(reference)
            )
    reads.prefetch(drift_calls)
    for key, face in sorted(requested.items(), key=lambda kv: -(kv[1].screen_ms or 0)):
        if not face.resolve:
            continue
        crops = [c.model_dump() for c in face.crops]
        crops_of[key] = [c for c in crops if usable_crop(c)] or crops
        row = stored.get(key)
        if row is not None:
            if row.get("status") == "deleted":
                defer(key, face, "face_removed")
                continue
            cluster_id = current.get(key)
            if not cluster_id:
                defer(key, face, "cluster_gone")
                continue
            contribution = _repo.get_contribution(
                tenant, cluster_id, scope, assignment, face.face_id
            )
            reference = ((contribution or {}).get("crop_keys") or [""])[0]
            source_key = str(crops_of[key][0]["key"])
            score = (
                reads.get(
                    ("compare", source_key, str(reference)),
                    _compare_call(source_key, str(reference)),
                )
                if reference
                else None
            )
            if score is None:
                # No reference crop, or one that can no longer be read: nothing shows
                # drift, so the face stays where it is.
                score = 100.0
            evidence = {"scope": scope, "assignmentId": assignment, "f": face.face_id}
            if face.identity is not None and identity_conflict(
                identity_of(face), _repo.get_cluster(tenant, cluster_id)
            ):
                defer(key, face, "name_conflict")
                propose(
                    key,
                    kind="name_conflict",
                    a=cluster_id,
                    score=score,
                    evidence=evidence,
                    evidence_refs=refs_for(face),
                    identity=("name_conflict", cluster_id, scope, assignment, face.face_id),
                )
            elif score >= KEEP:
                kept.append((key, face, crops_of[key]))
                results[key] = FaceClusterResult(
                    face_id=face.face_id,
                    status="kept",
                    global_face_id=cluster_id,
                    score=round(score, 2),
                )
            else:
                defer(key, face, "face_drift")
                propose(
                    key,
                    kind="same_face",
                    a=cluster_id,
                    score=score,
                    evidence=evidence,
                    evidence_refs=refs_for(face),
                    identity=("face_drift", cluster_id, scope, assignment, face.face_id),
                )
            continue
        if not enough_evidence(crops, face.screen_ms or 0):
            defer(key, face, "too_little_evidence")
            continue
        pending.append({"key": key, "screen_ms": face.screen_ms or 0, "face": face})

    scored: dict[str, dict[str, list[float]]] = {}
    blocked: dict[str, set[str]] = {}
    crop_counts: dict[str, int] = {}
    recent = _repo.recent_mints(tenant, now_epoch=_wall()) if pending else []
    # The new faces' searches and recent-mint comparisons, issued together.
    search_calls: dict[tuple[str, ...], Any] = {}
    for entry in pending:
        for crop in crops_of[entry["key"]][:3]:
            ck = str(crop["key"])
            search_calls[("search", collection, ck)] = _search_call(collection, ck)
            for mint in recent:
                target = str(mint.get("crop_key") or "")
                if target:
                    search_calls[("compare", ck, target)] = _compare_call(ck, target)
    reads.prefetch(search_calls)
    for entry in pending:
        key, face = entry["key"], entry["face"]
        crops = crops_of[key][:3]
        crop_counts[key] = len(crops)
        candidates = _search(tenant, collection, crops, cache, reads)
        for cluster_id, hits in _compare_recent(crops, recent, reads).items():
            live, row = _repo.resolve_chain(tenant, cluster_id, cache)
            if row is not None and str(row.get("status")) in ops.LIVE_STATUSES:
                merged = candidates.setdefault(live, [])
                merged.extend(hits)
        held = {current[p] for p in partners(key) if p in current}
        mine = identity_of(face)
        rows = _repo.get_clusters(tenant, list(candidates))
        for cluster_id, hits in candidates.items():
            if mine.get("person_id") and mine["person_id"] in _repo.not_person(tenant, cluster_id):
                held.add(cluster_id)
                continue
            if identity_conflict(mine, rows.get(cluster_id)):
                held.add(cluster_id)
                if max(hits) >= MATCH:
                    propose(
                        key,
                        kind="name_conflict",
                        a=cluster_id,
                        score=max(hits),
                        evidence={"scope": scope, "assignmentId": assignment, "f": face.face_id},
                        evidence_refs=refs_for(face),
                        identity=("name_conflict", cluster_id, scope, assignment, face.face_id),
                    )
        scored[key] = candidates
        blocked[key] = held
    decisions = assign_one_to_one(pending, scored, crop_counts, blocked, pairs)

    to_mint = [e for e in pending if decisions[e["key"]].action != "match"]
    joins = [e for e in pending if decisions[e["key"]].action == "match"]
    if to_mint and int(_repo.counters(tenant).get("active") or 0) >= ACTIVE_CEILING:
        _count("FaceRegistryFull")
        for entry in to_mint:
            defer(entry["key"], entry["face"], "registry_full")
        to_mint = []
    for entry in to_mint[MAX_MINTS_PER_CALL:]:
        defer(entry["key"], entry["face"], "mint_budget")
    to_mint = to_mint[:MAX_MINTS_PER_CALL]

    def write(entry: dict[str, Any], cluster_id: str, cluster_row: dict[str, Any] | None) -> str:
        """Rows, then vectors. ``wrote`` | ``retry`` | ``crop_unusable``."""
        key, face = entry["key"], entry["face"]
        now = now_iso()
        wrote = _repo.resolve_rows(
            cluster=cluster_row,
            ref=_repo.ref_item(
                tenant,
                scope=scope,
                assignment_id=assignment,
                face=face.face_id,
                cluster_id=cluster_id,
                frames=face.frames,
                source_asset_id=source,
            ),
            contribution=_repo.contribution_item(
                tenant,
                cluster_id=cluster_id,
                scope=scope,
                assignment_id=assignment,
                face=face.face_id,
                face_ids=[],
                crop_keys=[],
                screen_ms=face.screen_ms or 0,
                frames=face.frames,
                source_asset_id=source,
                seen_at=now,
            ),
            member=_repo.member_item(
                tenant,
                cluster_id=cluster_id,
                scope=scope,
                assignment_id=assignment,
                face=face.face_id,
                source_asset_id=source,
                seen_at=now,
            ),
            pointers=_repo.pointer_items(
                tenant, scope=scope, assignment_id=assignment, face=face.face_id, source=source
            ),
        )
        if not wrote:
            return "retry"
        face_ids, crop_keys = ops.index_crops(
            _repo,
            tenant,
            collection,
            cluster_id=cluster_id,
            scope=scope,
            assignment_id=assignment,
            face=face.face_id,
            crops=crops_of[key],
        )
        if not face_ids:
            if cluster_row is not None:
                ops.delete_cluster(_repo, tenant, cluster_id, collection, keep_markers=False)
            else:
                ops.drop_face(
                    _repo,
                    tenant,
                    collection,
                    cluster_id,
                    scope,
                    assignment,
                    face.face_id,
                    keep_marker=False,
                    source_asset_id=source,
                )
            return "crop_unusable"
        _repo.put_row(
            _repo.contribution_item(
                tenant,
                cluster_id=cluster_id,
                scope=scope,
                assignment_id=assignment,
                face=face.face_id,
                face_ids=face_ids,
                crop_keys=crop_keys,
                screen_ms=face.screen_ms or 0,
                frames=face.frames,
                source_asset_id=source,
                seen_at=now,
            )
        )
        return "wrote"

    owner = uuid.uuid4().hex
    started = _acquire_lease(tenant, owner) if to_mint else None
    minted: list[dict[str, str]] = []
    try:
        if started is not None:
            # Under the lease: clusters minted since the search are compared crop to crop,
            # so two runs that met one new face seconds apart converge on one cluster.
            seen = {m["cluster_id"] for m in recent}
            fresh = [
                m
                for m in _repo.recent_mints(tenant, now_epoch=_wall())
                if m["cluster_id"] not in seen
            ]
            taken = {e["key"]: decisions[e["key"]].cluster for e in joins}
            for entry in list(to_mint):
                key = entry["key"]
                extra = _compare_recent(crops_of[key][:3], fresh)
                if not extra:
                    continue
                held = set(blocked.get(key) or set())
                for partner in partners(key):
                    if partner in current:
                        held.add(current[partner])
                    if partner in taken:
                        held.add(taken[partner])
                fresh_rows = _repo.get_clusters(tenant, list(extra))
                mine = identity_of(entry["face"])
                held |= {c for c in extra if identity_conflict(mine, fresh_rows.get(c))}
                merged_scores = {**scored.get(key, {})}
                for c, hits in extra.items():
                    merged_scores.setdefault(c, []).extend(hits)
                again = decide(merged_scores, crop_counts.get(key, 1), held)
                if again.action == "match":
                    decisions[key] = again
                    taken[key] = again.cluster
                    to_mint.remove(entry)
                    joins.append(entry)
        for entry in joins:
            key, face = entry["key"], entry["face"]
            decision: Decision = decisions[key]
            outcome = write(entry, decision.cluster, None)
            if outcome == "crop_unusable":
                defer(key, face, "crop_unusable")
                continue
            ops.refresh_cluster(
                _repo, tenant, decision.cluster, collection, new_member=outcome == "wrote"
            )
            ops.add_evidence_names(
                _repo, tenant, decision.cluster, identity_of(face).get("evidence_names") or []
            )
            current[key] = decision.cluster
            touched.add(decision.cluster)
            results[key] = FaceClusterResult(
                face_id=face.face_id,
                status="matched" if outcome == "wrote" else "kept",
                global_face_id=decision.cluster,
                score=round(decision.score, 2),
            )
        for entry in to_mint:
            key, face = entry["key"], entry["face"]
            if started is not None and _clock() - started > _SECTION_BUDGET_SECONDS:
                defer(key, face, "mint_budget")
                continue
            decision = decisions[key]
            number = _repo.next_number(tenant)
            cluster_id = cluster_id_for(number)
            row = ops.cluster_item(
                tenant,
                cluster_id=cluster_id,
                number=number,
                evidence_names=list(identity_of(face).get("evidence_names") or []),
            )
            outcome = write(entry, cluster_id, row)
            if outcome != "wrote":
                defer(key, face, "retry" if outcome == "retry" else "crop_unusable")
                continue
            _repo.add_active(tenant, 1)
            ops.refresh_cluster(_repo, tenant, cluster_id, collection)
            minted.append({"cluster_id": cluster_id, "crop_key": str(crops_of[key][0]["key"])})
            current[key] = cluster_id
            touched.add(cluster_id)
            results[key] = FaceClusterResult(
                face_id=face.face_id, status="minted", global_face_id=cluster_id, number=number
            )
            if decision.action == "mint_propose" and decision.cluster:
                propose(
                    key,
                    kind="same_face",
                    a=cluster_id,
                    b=decision.cluster,
                    score=decision.score,
                    evidence_refs=refs_for(face),
                )
        if started is not None:
            _repo.record_recent_mints(tenant, owner=owner, mints=minted, now_epoch=_wall())
    finally:
        if started is not None:
            _repo.release_lease(tenant, owner=owner)

    for key, face, crops in kept:
        cluster_id = current[key]
        old = _repo.get_contribution(tenant, cluster_id, scope, assignment, face.face_id) or {}
        ops.delete_vectors(
            _repo,
            tenant,
            collection,
            list(old.get("face_ids") or []),
            list(old.get("crop_keys") or []),
        )
        face_ids, crop_keys = ops.index_crops(
            _repo,
            tenant,
            collection,
            cluster_id=cluster_id,
            scope=scope,
            assignment_id=assignment,
            face=face.face_id,
            crops=crops,
        )
        _repo.put_row(
            _repo.contribution_item(
                tenant,
                cluster_id=cluster_id,
                scope=scope,
                assignment_id=assignment,
                face=face.face_id,
                face_ids=face_ids,
                crop_keys=crop_keys,
                screen_ms=face.screen_ms or 0,
                frames=face.frames,
                source_asset_id=source,
                seen_at=now_iso(),
            )
        )
        ops.refresh_cluster(_repo, tenant, cluster_id, collection)
        ops.add_evidence_names(
            _repo, tenant, cluster_id, identity_of(face).get("evidence_names") or []
        )
        touched.add(cluster_id)

    # The scope's frames stay current, and a cannot-link row is written for
    # every pair of distinct clusters whose faces share a frame.
    for key, face in requested.items():
        if key in stored and stored[key].get("status") != "deleted":
            _repo.set_ref(tenant, scope, assignment, face.face_id, frames=sorted(set(face.frames)))
    for a, b in pairs:
        ga, gb = current.get(a), current.get(b)
        if ga and gb and ga != gb:
            _repo.put_cooc(tenant, ga, gb, scope=scope)

    neighbours_of: dict[str, dict[str, list[float]]] = {}
    for key, candidates in scored.items():
        host = current.get(key)
        if not host:
            continue
        bucket = neighbours_of.setdefault(host, {})
        for other, hits in candidates.items():
            if other != host:
                bucket.setdefault(other, []).extend(hits)
    merged, refused = _merge_pass(tenant, collection, touched, neighbours_of, proposals)
    if proposals:
        _cap_proposals(tenant)
    response = FaceClusterResolveResponse(
        faces=[results[k] for k in requested if k in results], merged=merged, refused=refused
    )
    _decorate(tenant, response)
    logger.info(
        "Resolved faces against the face registry",
        extra={
            "tenant_id": tenant,
            "scope_asset_id": scope,
            "statuses": sorted(r.status for r in response.faces),
            "merged": len(merged),
            "proposals": len(proposals),
        },
    )
    return response


def _merge_pass(
    tenant: str,
    collection: str,
    touched: set[str],
    neighbours_of: dict[str, dict[str, list[float]]],
    proposals: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """step 5 for every cluster this call touched.

    ``neighbours_of``: per touched cluster, the other clusters its faces' crops found in
    step 3, with their per-crop best similarities.
    """
    merged: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    gone: set[str] = set()
    for cluster_id in sorted(touched):
        if cluster_id in gone:
            continue
        row = _repo.get_cluster(tenant, cluster_id)
        if row is None or str(row.get("status")) != "active":
            continue
        hits = {
            c: s
            for c, s in (neighbours_of.get(cluster_id) or {}).items()
            if c not in gone and c != cluster_id
        }
        rows = _repo.get_clusters(tenant, list(hits))
        live = [
            (rows[c], s)
            for c, s in hits.items()
            if c in rows and str(rows[c].get("status")) == "active"
        ]
        cannot = {c for c in hits if _repo.blocked(tenant, cluster_id, c)}
        verdict = merge_candidates(row, live, cannot)
        if verdict.action == "merge":
            try:
                keep, lost = ops.merge_clusters(
                    _repo, tenant, cluster_id, verdict.other, collection
                )
            except ops.FaceMergeRefused as exc:
                refused.append({"a": cluster_id, "b": verdict.other, "reason": exc.code})
                continue
            gone.add(lost)
            merged.append({"from": lost, "into": keep, "score": round(verdict.score, 2)})
        elif verdict.action == "propose":
            pid = _repo.put_proposal(
                tenant, kind=verdict.kind, a=cluster_id, b=verdict.other, score=verdict.score
            )
            if pid:
                proposals.append(pid)
    return merged, refused


def _cap_proposals(tenant: str) -> None:
    open_rows = _repo.list_proposals(tenant)
    if len(open_rows) > MAX_OPEN_PROPOSALS:
        expired = _repo.expire_oldest(tenant, keep=MAX_OPEN_PROPOSALS)
        _count("FaceProposalsOverflow", max(1, expired))


def _decorate(tenant: str, response: FaceClusterResolveResponse) -> None:
    """Each result's current cluster, number and bound person (merges followed)."""
    rows: dict[str, dict[str, Any]] = {}
    for result in response.faces:
        if not result.global_face_id:
            continue
        live, row = _repo.resolve_chain(tenant, str(result.global_face_id), {})
        if row is not None:
            rows[str(result.global_face_id)] = {**row, "_live": live}
    people = _persons(tenant, [str(r.get("person_id") or "") for r in rows.values()])
    for result in response.faces:
        row = rows.get(str(result.global_face_id or ""))
        if row is None:
            continue
        result.global_face_id = row["_live"]
        result.number = int(row.get("number") or 0)
        person = str(row.get("person_id") or "")
        info = people.get(person) or {}
        if person and info.get("status") == "active":
            result.person_id = info["resolved_id"]
            result.person_name = info.get("name") or None
            result.bound_via = str(row.get("bound_via") or "") or None


def _acquire_lease(tenant_id: str, owner: str) -> float:
    deadline = _clock() + _LEASE_WAIT_SECONDS
    while True:
        if _repo.acquire_lease(
            tenant_id, owner=owner, now_epoch=_wall(), lease_seconds=_LEASE_SECONDS
        ):
            return _clock()
        if _clock() >= deadline:
            _count("FaceClusterBusy")
            raise FaceClusterBusyError()
        _sleep(random.uniform(_POLL_MIN_SECONDS, _POLL_MAX_SECONDS))  # noqa: S311 - jitter


# ---------------------------------------------------------------- bind


@app.post("/entities/faces/clusters/bind")
@tracer.capture_method
def bind_face_clusters():
    """Bind resolved faces' clusters to the persons their evidence names."""
    ctx = get_current_context()
    req = parse_request_body(app, FaceClusterBindRequest)
    _require_registry_caller(ctx, req.authorization)
    if any(b.via == "confirmed" for b in req.bindings):
        raise BadRequestError("via 'confirmed' comes from a reviewer, never from a pipeline")
    authorized = {
        "policy_ref": str(req.authorization.policy_ref),
        "run_id": str(req.authorization.run_id),
    }
    return json_response(
        _guard(lambda: bind(ctx, req.scope_asset_id, req.assignment_id, req.bindings, authorized))
    )


def _attached_by(ctx: Any) -> dict[str, str]:
    return {
        "principal": getattr(ctx, "principal_id", "") or getattr(ctx, "user_id", "") or "",
        "principal_type": getattr(ctx, "principal_type", "") or "user",
    }


def enroll(
    ctx: Any,
    tenant: str,
    cluster_id: str,
    person: str,
    *,
    source: str,
    scope: str,
    authorized: dict[str, str],
    response: FaceClusterBindResponse | None = None,
    face: str = "",
) -> None:
    """Enroll a card- or reviewer-bound cluster once per person; a conflict is a proposal."""
    result = face_enrollment.enroll_bound_cluster(
        tenant,
        cluster_id,
        person,
        source=source,
        scope_asset_id=scope,
        face=face,
        authorized_by=authorized,
        attached_by=_attached_by(ctx),
        ctx=activity_context(ctx),
        repo=_repo,
    )
    if response is None:
        return
    if result.get("proposal_id"):
        response.proposal_ids.append(str(result["proposal_id"]))
    if int(result.get("enrolled") or 0) > 0:
        response.enrolled.append(
            {"globalFaceId": cluster_id, "personId": person, "faces": int(result["enrolled"])}
        )


def bind(
    ctx: Any,
    scope: str,
    assignment: str,
    bindings: list[Any],
    authorized: dict[str, str],
) -> FaceClusterBindResponse:
    """bind an unbound cluster; split off a face whose card names someone else than
    its cluster's person (the card wins for its scope); count voice evidence per scope."""
    tenant = ctx.tenant_id
    activity = activity_context(ctx)
    collection = _collection(tenant)
    response = FaceClusterBindResponse()
    people = _persons(tenant, [b.person_id for b in bindings])
    for binding in bindings:
        info = people.get(binding.person_id) or {}
        if info.get("status") != "active":
            response.skipped.append({"faceId": binding.face_id, "reason": "person_gone"})
            continue
        person = str(info["resolved_id"])
        ref = _repo.get_ref(tenant, scope, assignment, binding.face_id)
        if ref is None or ref.get("status") == "deleted" or not ref.get("cluster_id"):
            response.skipped.append({"faceId": binding.face_id, "reason": "unresolved"})
            continue
        cluster_id, cluster = _repo.resolve_chain(tenant, str(ref["cluster_id"]))
        if cluster is None or str(cluster.get("status")) not in ops.LIVE_STATUSES:
            response.skipped.append({"faceId": binding.face_id, "reason": "cluster_gone"})
            continue
        if person in _repo.not_person(tenant, cluster_id):
            response.skipped.append({"faceId": binding.face_id, "reason": "not_person"})
            continue
        bound = str(cluster.get("person_id") or "")
        if binding.via == "voice":
            # Never overrides a binding, and never enrolls (rule 3).
            if bound:
                if bound != person:
                    response.skipped.append(
                        {"faceId": binding.face_id, "reason": "bound_elsewhere"}
                    )
                continue
            evidence, ready = record_voice_scope(cluster.get("voice_bind_evidence"), person, scope)

            def note(current: dict[str, Any], _e: dict = evidence) -> dict[str, Any]:
                current["voice_bind_evidence"] = _e
                return current

            _repo.update_cluster(tenant, cluster_id, note)
            if not ready:
                response.skipped.append(
                    {"faceId": binding.face_id, "reason": "voice_needs_second_scope"}
                )
                continue
            ops.bind_cluster(_repo, tenant, cluster_id, person, via="voice", ctx=activity)
            response.bound.append(
                {
                    "faceId": binding.face_id,
                    "globalFaceId": cluster_id,
                    "personId": person,
                    "via": "voice",
                }
            )
            pid = _repo.put_proposal(
                tenant,
                kind="voice_bind",
                a=cluster_id,
                b=person,
                evidence={"scopes": evidence.get(person) or [], **dict(binding.evidence)},
                identity=("voice_bind", cluster_id, person),
            )
            if pid:
                response.proposal_ids.append(pid)
            continue
        if bound == person:
            if cluster.get("bound_via") == "voice":
                # A card now confirms what the voice suggested.
                ops.bind_cluster(_repo, tenant, cluster_id, person, via="card", ctx=activity)
            enroll(
                ctx,
                tenant,
                cluster_id,
                person,
                source="card",
                scope=scope,
                authorized=authorized,
                response=response,
                face=binding.face_id,
            )
            continue
        if not bound:
            ops.bind_cluster(_repo, tenant, cluster_id, person, via="card", ctx=activity)
            response.bound.append(
                {
                    "faceId": binding.face_id,
                    "globalFaceId": cluster_id,
                    "personId": person,
                    "via": "card",
                }
            )
            enroll(
                ctx,
                tenant,
                cluster_id,
                person,
                source="card",
                scope=scope,
                authorized=authorized,
                response=response,
                face=binding.face_id,
            )
            continue
        target = ""
        try:
            target = ops.split_members(
                _repo,
                tenant,
                cluster_id,
                [(scope, assignment, binding.face_id)],
                collection,
                decided_by="face-registry",
                reason="bind_conflict",
            )
        except ValueError:
            # The cluster has no other member: nothing can be split off. A reviewer decides.
            target = ""
        else:
            ops.bind_cluster(_repo, tenant, target, person, via="card", ctx=activity)
            response.split.append(
                {"faceId": binding.face_id, "from": cluster_id, "globalFaceId": target}
            )
        pid = _repo.put_proposal(
            tenant,
            kind="bind_conflict",
            a=cluster_id,
            b=target,
            evidence={
                "scope": scope,
                "assignmentId": assignment,
                "f": binding.face_id,
                "personId": person,
            },
            identity=("bind_conflict", scope, assignment, binding.face_id),
        )
        if pid:
            response.proposal_ids.append(pid)
    if response.proposal_ids:
        _cap_proposals(tenant)
    return response


# ---------------------------------------------------------------- retire


@app.post("/entities/faces/clusters/retire")
@tracer.capture_method
def retire_face_clusters():
    """A re-run replaces, never adds: drop the scope's share under other assignment ids."""
    ctx = get_current_context()
    req = parse_request_body(app, FaceClusterRetireRequest)
    _require_registry_caller(ctx, req.authorization)
    tenant = ctx.tenant_id
    collection = provisioner.active_collection(tenant)
    if not collection:
        return json_response(FaceClusterRetireResponse())
    owner = uuid.uuid4().hex
    _acquire_lease(tenant, owner)
    try:
        counts = _guard(
            lambda: ops.retire_scope(
                _repo, tenant, req.scope_asset_id, req.keep_assignment_id, collection
            )
        )
    finally:
        _repo.release_lease(tenant, owner=owner)
    logger.info("Retired a scope's older face numbering", extra={"tenant_id": tenant, **counts})
    return json_response(FaceClusterRetireResponse(**counts))


# ---------------------------------------------------------------- face.match proposals


@app.post("/entities/faces/proposals")
@tracer.capture_method
def raise_face_match():
    """An identify score in 85–99 for one face becomes a ``face.match`` item."""
    ctx = get_current_context()
    req = parse_request_body(app, FaceMatchProposalRequest)
    _require_registry_caller(ctx, req.authorization)
    for crop in req.crops:
        if not ops.crop_in_tenant(ctx.tenant_id, crop.key):
            raise ForbiddenError("crops: a crop outside the tenant")
    tenant = ctx.tenant_id
    ref = _repo.get_ref(tenant, req.scope_asset_id, req.assignment_id, req.face_id) or {}
    cluster_id = ""
    if ref.get("cluster_id") and ref.get("status") != "deleted":
        cluster_id, row = _repo.resolve_chain(tenant, str(ref["cluster_id"]))
        if row is None:
            cluster_id = ""
    first = (
        {"role": "a", "cluster_id": cluster_id}
        if cluster_id
        else {"role": "a", "hour_asset_id": req.scope_asset_id, "hour_face_id": req.face_id}
    )
    pid = _repo.put_proposal(
        tenant,
        kind="match",
        a=cluster_id or f"{req.scope_asset_id}:{req.face_id}",
        b=req.candidate_person_id,
        score=req.similarity,
        evidence={
            "scope": req.scope_asset_id,
            "assignmentId": req.assignment_id,
            "f": req.face_id,
            "personId": req.candidate_person_id,
        },
        evidence_refs=[
            {"asset_id": req.scope_asset_id, "time_ms": c.frame_time_ms, "crop_key": c.key}
            for c in req.crops
        ],
        subjects=[first, {"role": "b", "entity_id": req.candidate_person_id}],
        identity=(
            "match",
            req.scope_asset_id,
            req.assignment_id,
            req.face_id,
            req.candidate_person_id,
        ),
        corroborated=req.corroborated,
    )
    if pid:
        _cap_proposals(tenant)
    return json_response({"proposalId": pid, "created": bool(pid)})


# ---------------------------------------------------------------- labels


@app.get("/entities/faces/labels")
@tracer.capture_method
def face_labels():
    """Who each face of an asset is now, and the named persons' current names.

    Works in every mode: with no registry rows it answers ``persons`` only. No vectors,
    no scores.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    asset_id = str(params.get("assetId") or "").strip()
    if not asset_id or "#" in asset_id or len(asset_id) > 128:
        raise BadRequestError("assetId is required")
    person_ids = [p.strip() for p in str(params.get("personIds") or "").split(",") if p.strip()]
    if len(person_ids) > MAX_FACE_LABEL_PERSONS:
        raise BadRequestError(f"personIds names at most {MAX_FACE_LABEL_PERSONS} persons")
    if any("#" in p or len(p) > 128 for p in person_ids):
        raise BadRequestError("personIds holds entity ids")
    return json_response(labels(ctx.tenant_id, asset_id, person_ids))


def labels(tenant: str, asset_id: str, person_ids: list[str]) -> FaceLabelsResponse:
    faces: dict[str, FaceLabelFace] = {}
    cache: dict[str, dict[str, Any]] = {}
    bound: dict[str, str] = {}
    for row in _repo.refs(tenant, asset_id):
        key = _key(str(row["assignment_id"]), str(row["hour_face_id"]))
        if row.get("status") == "deleted" or not row.get("cluster_id"):
            faces[key] = FaceLabelFace(status="deleted")
            continue
        cluster_id, cluster = _repo.resolve_chain(tenant, str(row["cluster_id"]), cache)
        if cluster is None or str(cluster.get("status")) == "deleted":
            faces[key] = FaceLabelFace(status="deleted")
            continue
        faces[key] = FaceLabelFace(
            status="active", global_face_id=cluster_id, number=int(cluster.get("number") or 0)
        )
        if cluster.get("person_id"):
            bound[key] = str(cluster["person_id"])
            faces[key].bound_via = str(cluster.get("bound_via") or "") or None
    people = _persons(tenant, list(bound.values()) + person_ids)
    for key, person in bound.items():
        info = people.get(person) or {}
        if info.get("status") == "active":
            faces[key].person_id = info["resolved_id"]
            faces[key].person_name = info.get("name") or None
        else:
            faces[key].bound_via = None
    persons = {
        p: VoiceLabelPerson(
            status=str(people[p]["status"]),
            name=people[p].get("name"),
            resolved_id=people[p].get("resolved_id"),
        )
        for p in person_ids
        if p in people
    }
    return FaceLabelsResponse(
        face_matching=effective_mode_for(tenant) == FACES_PERSISTENT, faces=faces, persons=persons
    )


# ---------------------------------------------------------------- a person's faces

#: Appearances one page of ``GET /entities/{id}/faces/appearances`` carries at most.
MAX_APPEARANCES_PAGE = 100
DEFAULT_APPEARANCES_PAGE = 50


def _offset(cursor: str) -> int:
    if not cursor:
        return 0
    try:
        value = int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise BadRequestError("cursor does not decode") from None
    if value < 0:
        raise BadRequestError("cursor does not decode")
    return value


def _cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def face_source(row: dict[str, Any]) -> str:
    """Where a stored face came from: ``card``, ``review``, ``voice`` or ``unattended``.

    The registry's enrollment records its source in the face's provenance; an older
    face (``POST /entities/{id}/faces``) says only what authorised it: a review id is a
    person's decision, a policy reference an unattended run.
    """
    source = str((row.get("provenance") or {}).get("source") or "")
    if source in ("card", "review", "voice"):
        return source
    authorized = row.get("authorized_by") or {}
    return "review" if authorized.get("review_id") or authorized.get("reviewId") else "unattended"


@app.get("/entities/<entity_id>/faces/appearances")
@tracer.capture_method
def person_face_appearances(entity_id: str):
    """Where a person's face was seen, the global faces bound to them, and each stored
    face's source (person-faces, the person page's face section).

    A read of the person (``entities:read``). The global faces are the live clusters whose
    ``FACEPERSON#`` pointer and own ``person_id`` name the person; "seen in" is every member
    (an hour or an asset under one assignment) of those clusters, then the source asset of
    every stored face, newest first, one entry per (scope, source), paged by ``cursor`` and
    ``pageSize`` (1-100, default 50). No vectors, no scores, no crops.
    """
    ctx = get_current_context()
    if not entity_id or "#" in entity_id or len(entity_id) > 128:
        raise BadRequestError("invalid entity id")
    if _entities.get(ctx.tenant_id, entity_id, with_metadata=False) is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    params = app.current_event.query_string_parameters or {}
    try:
        size = int(params.get("pageSize") or DEFAULT_APPEARANCES_PAGE)
    except ValueError:
        raise BadRequestError("pageSize must be a number") from None
    if not 1 <= size <= MAX_APPEARANCES_PAGE:
        raise BadRequestError(f"pageSize must be from 1 to {MAX_APPEARANCES_PAGE}")
    offset = _offset(str(params.get("cursor") or ""))
    return json_response(appearances_of(ctx.tenant_id, entity_id, offset=offset, size=size))


def appearances_of(
    tenant: str, person_id: str, *, offset: int = 0, size: int = DEFAULT_APPEARANCES_PAGE
) -> PersonFaceAppearancesResponse:
    cache: dict[str, dict[str, Any]] = {}
    clusters: dict[str, dict[str, Any]] = {}
    for pointer in _repo.person_clusters(tenant, person_id):
        cluster_id, row = _repo.resolve_chain(tenant, pointer, cache)
        if row is None or str(row.get("status") or "") not in ops.LIVE_STATUSES:
            continue
        # The pointer row and the binding are two writes; the cluster row is the binding.
        if str(row.get("person_id") or "") != person_id:
            continue
        clusters[cluster_id] = row
    seen: dict[tuple[str, str], PersonFaceAppearance] = {}
    for cluster_id, row in clusters.items():
        for member in _repo.members(tenant, cluster_id):
            scope = str(member.get("scope_asset_id") or "")
            source = str(member.get("source_asset_id") or "")
            if not scope:
                continue
            entry = PersonFaceAppearance(
                scope_asset_id=scope,
                source_asset_id=source or None,
                seen_at=str(member.get("seen_at") or "") or None,
                via="registry",
                global_face_id=cluster_id,
                number=int(row.get("number") or 0) or None,
            )
            old = seen.get((scope, source))
            if old is None or (entry.seen_at or "") > (old.seen_at or ""):
                seen[(scope, source)] = entry
    sources: dict[str, str] = {}
    for face in _identity.list_faces(tenant, person_id):
        sources[str(face.get("rekognition_face_id") or "")] = face_source(face)
        provenance = face.get("provenance") or {}
        scope = str(provenance.get("scopeAssetId") or face.get("source_asset_id") or "")
        source = str(face.get("source_asset_id") or "")
        if not scope:
            continue
        seen_at = str(face.get("indexed_at") or "") or None
        old = seen.get((scope, source))
        if old is None:
            seen[(scope, source)] = PersonFaceAppearance(
                scope_asset_id=scope,
                source_asset_id=source or None,
                seen_at=seen_at,
                via="enrolled",
            )
        elif (seen_at or "") > (old.seen_at or ""):
            # Keep the newest time; a registry entry keeps its global face.
            old.seen_at = seen_at
    ordered = sorted(seen.values(), key=lambda a: (a.seen_at or "", a.scope_asset_id), reverse=True)
    page = ordered[offset : offset + size]
    more = offset + size < len(ordered)
    return PersonFaceAppearancesResponse(
        entity_id=person_id,
        mode=effective_mode_for(tenant),
        clusters=[
            PersonFaceCluster(
                global_face_id=cluster_id,
                number=int(row.get("number") or 0),
                status=str(row.get("status") or ""),
                bound_via=str(row.get("bound_via") or "") or None,
                bound_at=str(row.get("bound_at") or "") or None,
            )
            for cluster_id, row in sorted(
                clusters.items(), key=lambda kv: int(kv[1].get("number") or 0)
            )
        ],
        face_sources={k: v for k, v in sources.items() if k},
        items=page,
        next_cursor=_cursor(offset + size) if more else None,
    )


# ---------------------------------------------------------------- reviewer routes


def _check_cluster_id(cluster_id: str) -> None:
    if not is_cluster_id(cluster_id):
        raise BadRequestError("a global face id is fc_{n}")


def _cluster_view(tenant: str, cluster_id: str) -> FaceClusterResponse:
    row = _repo.get_cluster(tenant, cluster_id)
    if row is None:
        raise NotFoundError(f"face cluster {cluster_id} not found")
    return FaceClusterResponse(
        global_face_id=cluster_id,
        number=int(row.get("number") or 0),
        status=str(row.get("status") or ""),
        person_id=row.get("person_id") or None,
        bound_via=row.get("bound_via") or None,
        merged_into=row.get("merged_into") or None,
    )


@app.get("/entities/faces/proposals")
@tracer.capture_method
def list_face_proposals():
    """Open face proposals, oldest first. They name clusters and persons by id."""
    ctx = get_current_context()
    items = [
        FaceProposalResponse(
            proposal_id=str(r["proposal_id"]),
            kind=str(r.get("proposal_kind") or f"face.{r.get('kind') or ''}"),
            a=str(r.get("a") or ""),
            b=r.get("b") or None,
            score=float(r["score"]) if r.get("score") is not None else None,
            status=str(r.get("status") or ""),
            created_at=str(r.get("created_at") or ""),
            evidence=r.get("evidence") or None,
        )
        for r in _repo.list_proposals(ctx.tenant_id)
    ]
    return json_response(FaceProposalListResponse(items=items))


@app.post("/entities/faces/clusters/<cluster_id>/merge")
@tracer.capture_method
def merge_face_cluster(cluster_id: str):
    """Fold this cluster and ``into`` together (the older survives)."""
    ctx = get_current_context()
    # Design reviewer registry routes need effective mode persistent, so a
    # reviewer cannot rewrite rows or vectors at off or during the leave-persistent purge.
    require_face_mode(ctx, FACES_PERSISTENT)
    _check_cluster_id(cluster_id)
    req = parse_request_body(app, FaceClusterMergeRequest)
    collection = provisioner.active_collection(ctx.tenant_id)
    try:
        keep, _lost = ops.merge_clusters(
            _repo, ctx.tenant_id, cluster_id, req.into, collection, ctx=activity_context(ctx)
        )
    except ops.FaceMergeRefused as exc:
        if exc.code == "FACE_NOT_FOUND":
            raise NotFoundError(str(exc)) from exc
        raise FaceMergeConflictError(exc.code, str(exc)) from exc
    except FaceRegistryConflict as exc:
        raise FaceRegistryBusyError(f"{exc} [FACE_REGISTRY_CONFLICT]") from exc
    return json_response(_cluster_view(ctx.tenant_id, keep))


@app.post("/entities/faces/clusters/<cluster_id>/split")
@tracer.capture_method
def split_face_cluster(cluster_id: str):
    """Move the named faces to a new, unbound cluster kept distinct from this one."""
    ctx = get_current_context()
    # Design reviewer registry routes need effective mode persistent, so a
    # reviewer cannot rewrite rows or vectors at off or during the leave-persistent purge.
    require_face_mode(ctx, FACES_PERSISTENT)
    _check_cluster_id(cluster_id)
    req = parse_request_body(app, FaceClusterSplitRequest)
    row = _repo.get_cluster(ctx.tenant_id, cluster_id)
    if row is None or str(row.get("status")) != "active":
        raise NotFoundError(f"active face cluster {cluster_id} not found")
    try:
        target = ops.split_members(
            _repo,
            ctx.tenant_id,
            cluster_id,
            [(m.scope_asset_id, m.assignment_id, m.face_id) for m in req.members],
            provisioner.active_collection(ctx.tenant_id),
            decided_by=ctx.user_id or "",
            reason="split",
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    except FaceRegistryConflict as exc:
        raise FaceRegistryBusyError(f"{exc} [FACE_REGISTRY_CONFLICT]") from exc
    return json_response(_cluster_view(ctx.tenant_id, target))


@app.post("/entities/faces/clusters/<cluster_id>/person")
@tracer.capture_method
def set_face_person(cluster_id: str):
    """A reviewer binds the cluster to a person (``bound_via: confirmed``) or unbinds it.

    A confirmed binding enrolls the cluster's best crops in the person's default index.
    """
    ctx = get_current_context()
    # Design reviewer registry routes need effective mode persistent, so a
    # reviewer cannot rewrite rows or vectors at off or during the leave-persistent purge.
    require_face_mode(ctx, FACES_PERSISTENT)
    _check_cluster_id(cluster_id)
    req = parse_request_body(app, FaceClusterPersonRequest)
    row = _repo.get_cluster(ctx.tenant_id, cluster_id)
    if row is None or str(row.get("status")) != "active":
        raise NotFoundError(f"active face cluster {cluster_id} not found")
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
    except FaceRegistryConflict as exc:
        raise FaceRegistryBusyError(f"{exc} [FACE_REGISTRY_CONFLICT]") from exc
    if person and effective_mode_for(ctx.tenant_id) == FACES_PERSISTENT:
        enroll(
            ctx,
            ctx.tenant_id,
            cluster_id,
            person,
            source="review",
            scope="",
            # A reviewer's direct decision on this route, not a Reviews item: the face row
            # records who decided under the review-form authorization.
            authorized={"review_id": f"direct:{ctx.user_id or 'reviewer'}"},
        )
    return json_response(_cluster_view(ctx.tenant_id, cluster_id))

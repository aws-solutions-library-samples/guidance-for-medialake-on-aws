"""Retention sweeper — cost and reconciliation on a schedule.

Shares code with erasure and **not its trigger**, because the two are different
obligations. Erasure is on request and must not wait for a schedule; the sweeper is
a cost backstop and a drift reconciler. Confusing them is how "we erased that
person" comes to mean "we will have erased that person within 24 hours".

Nothing user-visible depends on the sweeper having run. There is no expiring row a
reader could observe in a stale state — which is a property the candidate table an
earlier design proposed did not have, and one of the reasons it was dropped in
favour of run artifacts.

Six passes:

1. **Run artifact expiry.** Delete artifact prefixes past ``RUN_ARTIFACT_TTL_DAYS``.
   The prefix holds face crops, so an unbounded lifetime there is a privacy
   liability, not just a storage bill.
2. **Transient collection reaping** (person-faces, the hour-aware rule table).
   Entities-owned ``…-ft-*`` collections are judged by their ``TRANSIENTFACE#`` row (an
   open hour collection lives while touched within 6 h, an open run collection 24 h, a
   closed or reaped one still listed is deleted again, a rowless one after 1 h) and
   deregistered when deleted; released ``face-cluster`` versions' ``…-transient-*``
   collections keep the 24 h age rule. Anything the table does not cover is kept and
   logged at ERROR.
3. **Collection registry reconciliation**, both directions: a registry row with no
   collection is re-provisionable; a collection with no row is flagged for an
   operator rather than silently adopted, because adopting one would mean guessing
   which tenant's vectors it holds.
4. **Face row reconciliation.** An ``IndexFaces`` that succeeded while its DynamoDB
   transaction failed leaves a vector with no row. Erasure enumerates rows to decide
   what to delete, so a vector with no row is a vector erasure would miss. Two-phase
   (record on first sighting, delete once still unowned past the grace period) — see
   :func:`reconcile_face_orphans`. Pass 3 lives in the face-index provisioner's sweep.
5. **Voiceprint retention**. A tenant that sets
   ``identity.voiceprintRetentionDays`` has every voice binding older than that
   detached and its vector deleted, by the binding's ``attached_at``.
6. **Voice registry**, for every tenant whose stored switch is
   ``persistent``: unbound clusters not heard for
   ``identity.voiceClusterUnboundRetentionDays`` (default 30) deleted, bound clusters
   past ``voiceprintRetentionDays`` deleted, pending vectors repaired, interrupted merges
   finished, long tombstone chains compressed.
7. **Face retention** (person-faces). A tenant that sets ``faceRetentionDays`` has every
   enrolled face older than that detached by its ``indexed_at``: the vector first, then
   the row (deactivated, so ``identify`` stops returning it at once), then its crop. A
   ``FACECROPPENDING#`` row written before the detach makes every later run retry a failed
   crop delete, for every active tenant whatever its retention setting becomes. The
   face-cluster registry's retention joins this pass in person-faces.
8. **Identity proposal outbox** (person-faces). Every open identity proposal with no
   ``review_published_at`` (a publish that failed, or rows written before the outbox
   existed, such as the voice registry's) gets ``IdentityProposalOpened`` now, at most 500
   per tenant per run, oldest first; every closed proposal still marked ``close_pending``
   (its ``IdentityProposalClosed`` publish failed) gets that event again.
"""

from __future__ import annotations

import contextlib
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit, single_metric
from aws_lambda_powertools.utilities.typing import LambdaContext

try:
    import clients
except ModuleNotFoundError:
    from workers.erasure import clients

from domain.face_collection import is_cluster_collection_id
from domain.face_settings import stored_face_mode
from infra import face_lifecycle, proposal_outbox, voice_lifecycle
from infra.identity_repository import ORPHAN_REASON_DEACTIVATED, IdentityRepository
from infra.rekognition import environment, resource_prefix

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Thirty days from run completion, deliberately shorter than the pipeline bucket's
#: own 90-day lifecycle — that is the ceiling, not the target. The prefix holds face
#: crops, and a review that needed them has already copied what it needs.
RUN_ARTIFACT_TTL_DAYS = int(os.environ.get("RUN_ARTIFACT_TTL_DAYS", "30"))

#: A transient collection outliving its run by this much is leaked, not in use.
TRANSIENT_COLLECTION_MAX_AGE_HOURS = 24

#: How long a vector may sit with no face row before pass 4 deletes it. The attach
#: path stores the vector BEFORE writing its row, so a fresh sighting may be a row in
#: flight; a day is far past any request and well inside "we erased that person".
ORPHAN_GRACE_HOURS = 24

#: Ceiling on pass-4 deletions per run, so a reconciliation bug cannot empty a
#: tenant's index in one night. The remainder waits for the next sweep.
MAX_ORPHAN_DELETIONS_PER_RUN = 1000

PIPELINE_BUCKET = os.environ.get("PIPELINE_DATA_BUCKET", "")
FACE_CROP_BUCKET = os.environ.get("DERIVED_BUCKET", "")
RESOURCE_PREFIX = os.environ.get("RESOURCE_PREFIX", "")
ENVIRONMENT = os.environ.get("ENVIRONMENT", "")


def _transient_prefix() -> str:
    """``{prefix}-{env}-transient-`` — disjoint from the tenant pattern by the ``t-``
    infix, which is what lets IAM name one without matching the other."""
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-transient-"


def _scoped_prefix() -> str:
    """``{prefix}-{env}-ft-`` — entities-owned transient collections (person-faces)."""
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-ft-"


#: An open hour collection not touched for this long is abandoned (every incremental run
#: touches it through the idempotent POST, so a producing hour is never idle this long).
TRANSIENT_HOUR_IDLE_HOURS = 6

#: An ``ft-`` collection with no row this old is a create whose row write failed.
TRANSIENT_ROWLESS_GRACE_HOURS = 1

#: Pass-2 outcomes. ``reap`` deletes an open collection past its rule (WARNING, row
#: ``reaped``); ``delete`` deletes one already closed, reaped or rowless; ``unmatched``
#: keeps it and logs at ERROR, because a rule nobody wrote must not delete anything.
KEEP, REAP, DELETE, UNMATCHED = "keep", "reap", "delete", "unmatched"


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def classify_transient_collection(
    collection_id: str,
    row: dict[str, Any] | None,
    created: datetime | None,
    now: datetime,
) -> str:
    """The first matching row of the person-faces rule table.

    *row* is the ``TRANSIENTFACE#`` row (``None`` when absent), *created* the collection's
    ``CreationTimestamp``. Unknown age never means delete.
    """
    hour = timedelta(hours=1)
    if row is not None:
        status = str(row.get("status") or "")
        scope = str(row.get("scope") or "")
        if status == "open" and scope == "hour":
            last_used = _parse_time(row.get("last_used_at")) or _parse_time(row.get("opened_at"))
            if last_used is None:
                return UNMATCHED
            return KEEP if now - last_used < TRANSIENT_HOUR_IDLE_HOURS * hour else REAP
        if status == "open" and scope == "run":
            opened = _parse_time(row.get("opened_at")) or created
            if opened is None:
                return UNMATCHED
            return KEEP if now - opened < TRANSIENT_COLLECTION_MAX_AGE_HOURS * hour else REAP
        if status in {"closed", "reaped"}:
            return DELETE
        # A close or create claim: a live one is its owner's to finish; one older than
        # the stale bound was abandoned, and the sweeper takes it over and deletes.
        if status in {"closing", "provisioning"}:
            from infra import transient_collections as transient  # noqa: PLC0415

            return DELETE if transient.is_stale_claim(row, now=now) else KEEP
        return UNMATCHED
    if created is None:
        return KEEP
    age = now - created
    if collection_id.startswith(_transient_prefix()):
        return DELETE if age >= TRANSIENT_COLLECTION_MAX_AGE_HOURS * hour else KEEP
    if collection_id.startswith(_scoped_prefix()):
        return DELETE if age >= TRANSIENT_ROWLESS_GRACE_HOURS * hour else KEEP
    return UNMATCHED


def _tenant_by_hash(identity: Any) -> dict[str, str]:
    """``tenant_hash8 → tenant`` over the active tenants (to deregister a rowless id)."""
    from shared_utilities.identity_features import tenant_hash8  # noqa: PLC0415

    try:
        return {tenant_hash8(t): t for t in identity.list_active_tenants() if t}
    except Exception:  # noqa: BLE001 — deregistration of a rowless id is best effort
        logger.exception("Could not list tenants to deregister rowless transient collections")
        return {}


def _hash_of(collection_id: str) -> str:
    """The tenant hash inside ``…-ft-{hour|run}-{hash8}-{k}``."""
    rest = collection_id[len(_scoped_prefix()) :]
    parts = rest.split("-", 2)
    return parts[1] if len(parts) >= 2 else ""


def reap_transient_collections(
    *, now: datetime | None = None, identity: Any = None
) -> dict[str, int]:
    """Pass 2: the hour-aware rule table over ``…-ft-*`` and ``…-transient-*``.

    Entities-owned (``ft-``) collections are judged by their ``TRANSIENTFACE#`` row: an open
    hour collection lives while it is touched within 6 h, an open run collection for 24 h,
    a closed or reaped one still listed is deleted again. Released ``face-cluster``
    versions' ``transient-`` collections keep the 24 h age rule. Every deletion of an
    ``ft-`` collection deregisters its teardown row.
    """
    from infra import transient_collections as transient  # noqa: PLC0415

    reference = now or datetime.now(UTC)
    rekognition = boto3.client("rekognition")
    rows = transient.list_rows()
    hashes: dict[str, str] | None = None

    counts = {
        "examined": 0,
        "reaped": 0,
        "deleted": 0,
        "kept": 0,
        "unmatched": 0,
        "recovered": 0,
        "rowsDropped": 0,
    }
    reaped_by_scope: dict[str, int] = {}
    #: Every collection id the listing returned, kept or not.
    listed: set[str] = set()
    paginator = rekognition.get_paginator("list_collections")
    for page in paginator.paginate():
        for collection_id in page.get("CollectionIds", []):
            listed.add(collection_id)
            scoped = collection_id.startswith(_scoped_prefix())
            if not scoped and not collection_id.startswith(_transient_prefix()):
                continue
            counts["examined"] += 1
            row = rows.get(collection_id)
            created: datetime | None = None
            # Only a rowless collection or an open run row is judged by its age.
            needs_age = row is None or (
                str(row.get("scope") or "") == "run" and str(row.get("status") or "") == "open"
            )
            if needs_age:
                try:
                    described = rekognition.describe_collection(CollectionId=collection_id)
                except rekognition.exceptions.ResourceNotFoundException:
                    # Deleted since the listing (a close): nothing left to judge.
                    counts["kept"] += 1
                    continue
                created = _parse_time(described.get("CreationTimestamp"))
            action = classify_transient_collection(collection_id, row, created, reference)
            if action == KEEP:
                counts["kept"] += 1
                continue
            if action == UNMATCHED:
                counts["unmatched"] += 1
                logger.error(
                    "Transient collection matched no sweeper rule; kept",
                    extra={"collection_id": collection_id, "row": row},
                )
                continue
            status = str((row or {}).get("status") or "")
            token: str | None = None
            tenant_id = str((row or {}).get("tenant_id") or "")
            if scoped and not tenant_id:
                if hashes is None:
                    hashes = _tenant_by_hash(identity or IdentityRepository())
                tenant_id = hashes.get(_hash_of(collection_id), "")
            reserved = False
            if row is None and scoped:
                # A rowless ft- collection may be adopted by a first open right now: write
                # a closing reservation where no row exists, so the open is refused
                # instead of handed a collection this pass is deleting. Without a
                # reservation the collection is kept for a later pass.
                token = transient.reserve_rowless(collection_id, tenant_id, now=reference)
                if token is None:
                    counts["kept"] += 1
                    continue
                reserved = True
            if row is not None:
                # Claim the row first, conditional on what this pass read: an hour
                # collection touched since, a closed one reopened since, or a claim that
                # its live owner still holds is left alone.
                last_used = row.get("last_used_at") if action == REAP else None
                token = transient.begin_close(
                    collection_id,
                    expect_status=status,
                    expect_last_used=str(last_used) if last_used else None,
                    now=reference,
                )
                if token is None:
                    counts["kept"] += 1
                    continue
            with contextlib.suppress(rekognition.exceptions.ResourceNotFoundException):
                rekognition.delete_collection(CollectionId=collection_id)
            if scoped and tenant_id:
                transient.deregister(tenant_id=tenant_id, collection_id=collection_id)
            if reserved and token is not None:
                # Back to rowless: the reservation was bookkeeping for this delete only.
                transient.release_reservation(collection_id, token)
            elif token is not None:
                if action == REAP or status == transient.REAPED:
                    final = transient.REAPED
                else:
                    final = transient.CLOSED
                transient.finish_close(collection_id, final, token)
            if action == REAP:
                counts["reaped"] += 1
                scope = str((row or {}).get("scope") or "unknown")
                reaped_by_scope[scope] = reaped_by_scope.get(scope, 0) + 1
                logger.warning(
                    "Reaped an abandoned transient face collection",
                    extra={"collection_id": collection_id, "scope": scope},
                )
            else:
                counts["deleted"] += 1
                logger.warning(
                    "Deleted a transient face collection with no open owner",
                    extra={"collection_id": collection_id, "had_row": row is not None},
                )

    # Abandoned claims whose collection is already gone never appear in the listing: a
    # close that deleted and then died before finish_close, or a create that died before
    # CreateCollection. Take each stale claim over and finish it as closed, so the key
    # stops answering busy.
    for collection_id, row in rows.items():
        if collection_id in listed:
            continue
        status = str(row.get("status") or "")
        if status in (transient.CLOSED, transient.REAPED):
            # The collection is gone: drop the terminal row after a day (conditional on
            # it being unchanged, so a reopen keeps its row), so the inventory this pass
            # reads tracks live keys rather than every hour ever opened.
            closed_at = str(row.get("closed_at") or "")
            closed = _parse_time(closed_at)
            if (
                closed is not None
                and reference - closed >= timedelta(hours=24)
                and transient.delete_terminal_row(collection_id, status, closed_at)
            ):
                counts["rowsDropped"] += 1
            continue
        if status not in (transient.CLOSING, transient.PROVISIONING):
            continue
        if not transient.is_stale_claim(row, now=reference):
            continue
        token = transient.begin_close(collection_id, expect_status=status, now=reference)
        if token is None:
            continue
        tenant_id = str(row.get("tenant_id") or "")
        if tenant_id:
            transient.deregister(tenant_id=tenant_id, collection_id=collection_id)
        transient.finish_close(collection_id, transient.CLOSED, token)
        counts["recovered"] += 1
        logger.warning(
            "Finished an abandoned transient collection claim with no collection",
            extra={"collection_id": collection_id, "status": status},
        )

    for scope, value in reaped_by_scope.items():
        # One metric per scope with its own dimension (a dimension added to the shared
        # Metrics object would stamp every other metric of this invocation).
        with single_metric(
            name="TransientCollectionsReaped", unit=MetricUnit.Count, value=value
        ) as metric:
            metric.add_dimension(name="scope", value=scope)
    if counts["deleted"]:
        metrics.add_metric(
            name="TransientCollectionsDeleted", unit=MetricUnit.Count, value=counts["deleted"]
        )
    if counts["unmatched"]:
        metrics.add_metric(
            name="TransientCollectionsUnmatched", unit=MetricUnit.Count, value=counts["unmatched"]
        )
    return counts


def reconcile_face_orphans(
    *,
    now: datetime | None = None,
    grace_seconds: float | None = None,
    identity: Any = None,
) -> dict[str, int]:
    """Pass 4: find vectors no face row owns, and delete them once they stay unowned.

    **Two-phase, because the attach path writes the vector BEFORE its row.** A vector
    seen with no row may be one whose row is being written this second, so the first
    sighting only RECORDS it (``ORPHANFACE#``, ``first_seen``); it is deleted on a later
    sweep once :data:`ORPHAN_GRACE_HOURS` have passed and it is still unowned. The
    attach path pre-records the orphans it knows it left, which starts their clock
    immediately and lets identity erasure find them without this scan.

    **Checked again right before the delete.** A retried attachment of the same crop
    can register the same face id at any time; a vector whose row appeared since the
    snapshot is kept, and its record cleared.

    Only ACTIVE collections are scanned — a provisioning or erasing index belongs to
    another worker. Records for a collection the registry no longer knows are dropped:
    the collection, and every vector in it, is gone. Deletions per run are capped at
    :data:`MAX_ORPHAN_DELETIONS_PER_RUN` so a reconciliation bug cannot empty an index
    in one night; the remainder waits for the next sweep.
    """
    repo = identity if identity is not None else IdentityRepository()
    now_epoch = (now or datetime.now(UTC)).timestamp()
    grace = ORPHAN_GRACE_HOURS * 3600.0 if grace_seconds is None else max(0.0, grace_seconds)
    counts = {
        "tenants": 0,
        "collections_scanned": 0,
        "vectors_scanned": 0,
        "orphans_recorded": 0,
        "orphans_in_grace": 0,
        "orphans_deleted": 0,
        "orphans_deferred": 0,
        "records_cleared": 0,
    }
    budget = MAX_ORPHAN_DELETIONS_PER_RUN

    for tenant_id in repo.list_active_tenants():
        counts["tenants"] += 1
        registered = repo.registered_face_ids(tenant_id)
        recorded = {
            (str(row.get("collection_id") or ""), str(row.get("rekognition_face_id") or "")): row
            for row in repo.list_orphan_faces(tenant_id)
        }
        registry = {
            str(row.get("collection_id") or ""): row for row in repo.list_collections(tenant_id)
        }
        seen: set[tuple[str, str]] = set()
        scanned: set[str] = set()
        to_delete: dict[str, list[tuple[str, str]]] = {}

        for collection_id, row in registry.items():
            if not collection_id or str(row.get("status") or "") != "active":
                continue
            scanned.add(collection_id)
            counts["collections_scanned"] += 1
            for face in clients.list_faces(collection_id):
                counts["vectors_scanned"] += 1
                face_id = face["FaceId"]
                if face_id in registered:
                    continue
                key = (collection_id, face_id)
                seen.add(key)
                record = recorded.get(key)
                if record is None:
                    if repo.record_orphan_face(
                        tenant_id,
                        collection_id=collection_id,
                        face_id=face_id,
                        entity_id=face["ExternalImageId"],
                        reason="sweep_found",
                        first_seen_epoch=now_epoch,
                    ):
                        counts["orphans_recorded"] += 1
                    continue
                age = now_epoch - float(record.get("first_seen_epoch") or now_epoch)
                # A deactivated face's vector will never be claimed again, so it
                # skips the grace that protects an attach still writing its row.
                deactivated = str(record.get("reason") or "") == ORPHAN_REASON_DEACTIVATED
                if grace > 0 and age < grace and not deactivated:
                    counts["orphans_in_grace"] += 1
                    continue
                if budget <= 0:
                    counts["orphans_deferred"] += 1
                    continue
                budget -= 1
                to_delete.setdefault(collection_id, []).append((face_id, face["ExternalImageId"]))

        for collection_id, candidates in to_delete.items():
            doomed: list[str] = []
            for face_id, entity_id in candidates:
                if entity_id and repo.face_row_is_active(tenant_id, entity_id, face_id):
                    # Registered since the snapshot (a retried attach of the same crop).
                    repo.delete_orphan_face(tenant_id, collection_id, face_id)
                    counts["records_cleared"] += 1
                    continue
                doomed.append(face_id)
            if not doomed:
                continue
            counts["orphans_deleted"] += clients.delete_faces(collection_id, doomed)
            for face_id in doomed:
                repo.delete_orphan_face(tenant_id, collection_id, face_id)
            logger.warning(
                "Deleted orphaned face vectors — stored with no face row past the grace period",
                extra={
                    "tenant_id": tenant_id,
                    "collection_id": collection_id,
                    "count": len(doomed),
                },
            )

        for (collection_id, face_id), _record in recorded.items():
            if is_cluster_collection_id(collection_id, resource_prefix(), environment()):
                # The face-cluster registry's own orphans (person-faces): reconciled
                # against FACEVEC# rows below, not against face rows.
                continue
            registered_now = face_id in registered
            vector_gone = collection_id in scanned and (collection_id, face_id) not in seen
            collection_gone = collection_id not in registry
            if registered_now or vector_gone or collection_gone:
                repo.delete_orphan_face(tenant_id, collection_id, face_id)
                counts["records_cleared"] += 1

        # The tenant's face-cluster registry collection (person-faces): a vector
        # with no FACEVEC# row is an orphan. Its own grace and per-run cap.
        try:
            registry_counts = face_lifecycle.reconcile_orphans(
                tenant_id, now_epoch=now_epoch, grace_seconds=grace_seconds
            )
        except Exception:  # noqa: BLE001 — one tenant's registry must not stop the pass
            logger.exception("Registry orphan pass failed", extra={"tenant_id": tenant_id})
            registry_counts = {}
        for name, value in registry_counts.items():
            counts[name] = counts.get(name, 0) + int(value)

    metrics.add_metric(
        name="OrphanFaceVectorsDeleted", unit=MetricUnit.Count, value=counts["orphans_deleted"]
    )
    metrics.add_metric(
        name="OrphanFaceVectorsRecorded", unit=MetricUnit.Count, value=counts["orphans_recorded"]
    )
    return counts


def expire_run_artifacts(*, now: datetime | None = None) -> dict[str, int]:
    """Delete run artifact prefixes past the TTL.

    Walks the run prefixes as **common prefixes** rather than listing every object,
    so the decision is one call per run rather than one per crop — a two-hour
    broadcast's run prefix holds thousands of frames.
    """
    if not PIPELINE_BUCKET:
        return {"examined": 0, "deleted": 0, "objects": 0}

    reference = now or datetime.now(UTC)
    cutoff = reference - timedelta(days=RUN_ARTIFACT_TTL_DAYS)
    s3 = boto3.client("s3")

    examined = 0
    deleted_prefixes = 0
    deleted_objects = 0
    max_lag_days = 0.0

    tenants = s3.get_paginator("list_objects_v2").paginate(
        Bucket=PIPELINE_BUCKET, Prefix="tenants/", Delimiter="/"
    )
    for tenant_page in tenants:
        for tenant_cp in tenant_page.get("CommonPrefixes", []):
            runs = s3.get_paginator("list_objects_v2").paginate(
                Bucket=PIPELINE_BUCKET, Prefix=f"{tenant_cp['Prefix']}runs/", Delimiter="/"
            )
            for run_page in runs:
                for run_cp in run_page.get("CommonPrefixes", []):
                    examined += 1
                    prefix = run_cp["Prefix"]
                    newest = _newest_object_time(s3, prefix)
                    if newest is None or newest > cutoff:
                        continue
                    deleted_objects += clients.delete_prefix(PIPELINE_BUCKET, prefix)
                    deleted_prefixes += 1
                    max_lag_days = max(max_lag_days, (cutoff - newest).days)

    # Reap lag is the metric that matters: it says how far behind the obligation the
    # schedule is running, which a plain "deleted N" count cannot.
    metrics.add_metric(
        name="RunArtifactPrefixesDeleted", unit=MetricUnit.Count, value=deleted_prefixes
    )
    metrics.add_metric(name="RunArtifactReapLagDays", unit=MetricUnit.Count, value=max_lag_days)
    return {
        "examined": examined,
        "deleted": deleted_prefixes,
        "objects": deleted_objects,
        "max_lag_days": int(max_lag_days),
    }


def _newest_object_time(s3: Any, prefix: str) -> datetime | None:
    """Most recent ``LastModified`` under *prefix*.

    The run's completion time is not recorded on the prefix, so the newest object is
    the available proxy — and it is the conservative one: it can only make the
    prefix look younger than it is, which delays a delete rather than performing one
    early.
    """
    newest: datetime | None = None
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=PIPELINE_BUCKET, Prefix=prefix):
        for obj in page.get("Contents", []):
            modified = obj.get("LastModified")
            if modified is None:
                continue
            modified = modified.replace(tzinfo=UTC)
            if newest is None or modified > newest:
                newest = modified
    return newest


def sweep_voice_retention(*, now: datetime | None = None) -> dict[str, int]:
    """Pass 5: detach voice bindings past each tenant's retention.

    One settings read per active tenant; only a tenant with a retention set is
    walked. A tenant's failure is logged and counted, never allowed to skip the rest.
    """
    moment = now or datetime.now(UTC)
    identity = _voice_identity()
    tenants = identity.list_active_tenants()
    swept = detached = failed = 0
    for tenant_id in tenants:
        try:
            settings = identity.get_voice_settings(tenant_id) or {}
            days = settings.get("voiceprint_retention_days")
            if days is None:
                continue
            swept += 1
            detached += voice_lifecycle.sweep_retention(
                identity, tenant_id, retention_days=int(days), now=moment
            )
        except Exception:  # noqa: BLE001 — one tenant must not stop the others
            failed += 1
            logger.exception(
                "Voiceprint retention failed for a tenant", extra={"tenant_id": tenant_id}
            )
    if detached:
        metrics.add_metric(
            name="VoiceprintsRetentionDetached", unit=MetricUnit.Count, value=detached
        )
    return {"tenants": len(tenants), "tenantsSwept": swept, "detached": detached, "failed": failed}


def sweep_voice_registry(*, now: datetime | None = None) -> dict[str, int]:
    """Pass 6: the voice registry's retention and repair.

    Only tenants whose STORED switch is ``persistent`` hold registry rows (leaving it
    purges them). A tenant's failure is logged and counted, never allowed to skip the
    rest.
    """
    moment = now or datetime.now(UTC)
    identity = _voice_identity()
    tenants = identity.list_active_tenants()
    swept = failed = 0
    totals: dict[str, int] = {}
    for tenant_id in tenants:
        try:
            settings = identity.get_voice_settings(tenant_id) or {}
            if settings.get("voiceprints") != "persistent":
                continue
            swept += 1
            unbound = settings.get("voice_cluster_unbound_retention_days")
            bound = settings.get("voiceprint_retention_days")
            counts = voice_lifecycle.sweep_registry(
                tenant_id,
                unbound_days=int(unbound) if unbound is not None else None,
                bound_days=int(bound) if bound is not None else None,
                now=moment,
            )
            for name, value in counts.items():
                totals[name] = totals.get(name, 0) + int(value)
        except Exception:  # noqa: BLE001 — one tenant must not stop the others
            failed += 1
            logger.exception(
                "Voice registry sweep failed for a tenant", extra={"tenant_id": tenant_id}
            )
    deleted = totals.get("unbound_deleted", 0) + totals.get("bound_deleted", 0)
    if deleted:
        metrics.add_metric(
            name="VoiceClustersRetentionDeleted", unit=MetricUnit.Count, value=deleted
        )
    return {"tenants": len(tenants), "tenantsSwept": swept, "failed": failed, **totals}


def sweep_face_retention(*, now: datetime | None = None) -> dict[str, int]:
    """Pass 7: detach enrolled faces past each tenant's ``faceRetentionDays``.

    Also, for every active tenant, the ``HUMANDECISION#`` rows whose assignment id has no
    ``FACEHOURREF#`` or ``VOICEHOUR#`` row left and that are older than 30 days.

    For every active tenant, first the crop deletes an earlier run still owes
    (``FACECROPPENDING#`` rows), whatever the tenant's retention setting is now. Then,
    only for a tenant with a retention set, identity by identity through its indexes'
    ``FACEMEMBER#`` rows: the pending-crop row, the vector, the face row
    (``deactivate_face``: the pointer goes, so ``identify`` and ``faces/resolve`` stop
    returning it at once), then the crop, whose pending row goes once it is deleted. A
    tenant's failure is logged and counted, never allowed to skip the rest.
    """
    from domain.activity import ActivityContext  # noqa: PLC0415

    moment = now or datetime.now(UTC)
    identity = _voice_identity()
    tenants = identity.list_active_tenants()
    swept = detached = failed = crops = 0
    registry: dict[str, int] = {}
    ctx = ActivityContext.system("face-retention-sweeper")
    for tenant_id in tenants:
        try:
            settings = identity.get_face_settings(tenant_id) or {}
            days = settings.get("face_retention_days")
            crops += _retry_pending_crops(identity, tenant_id, retention_set=days is not None)
            # Human decisions (person-faces) serve voice and face subjects alike, so
            # they expire at every face mode once their assignment has no rows left.
            for name, value in face_lifecycle.sweep_human_decisions(tenant_id, now=moment).items():
                registry[name] = registry.get(name, 0) + int(value)
            if stored_face_mode(settings) == "persistent":
                # The face-cluster registry (person-faces): unbound clusters past the
                # unbound retention, bound ones past faceRetentionDays, over-cap vectors,
                # pending rows, interrupted merges and long tombstone chains.
                unbound = settings.get("face_cluster_unbound_retention_days")
                for name, value in face_lifecycle.sweep_registry(
                    tenant_id,
                    unbound_days=int(unbound) if unbound is not None else None,
                    bound_days=int(days) if days is not None else None,
                    now=moment,
                ).items():
                    registry[name] = registry.get(name, 0) + int(value)
            if days is None:
                continue
            swept += 1
            cutoff = (moment - timedelta(days=int(days))).isoformat()
            detached += _detach_expired_faces(identity, tenant_id, cutoff=cutoff, ctx=ctx)
        except Exception:  # noqa: BLE001 — one tenant must not stop the others
            failed += 1
            logger.exception("Face retention failed for a tenant", extra={"tenant_id": tenant_id})
    if detached:
        metrics.add_metric(name="FacesRetentionDetached", unit=MetricUnit.Count, value=detached)
    return {
        "tenants": len(tenants),
        "tenantsSwept": swept,
        "detached": detached,
        "pendingCropsDeleted": crops,
        "failed": failed,
        "registry": registry,
    }


def _delete_pending_crop(
    identity: Any, tenant_id: str, entity_id: str, face_id: str, key: str
) -> bool:
    """Delete one owed crop and its pending row; ``False`` (logged) when the delete failed."""
    try:
        if key and FACE_CROP_BUCKET:
            clients.delete_prefix(FACE_CROP_BUCKET, key)
        identity.delete_face_crop_pending(tenant_id, entity_id, face_id)
    except Exception:  # noqa: BLE001 — the pending row stays, so the next run retries
        logger.exception(
            "Could not delete an expired face crop; retried next run",
            extra={"tenant_id": tenant_id, "entity_id": entity_id},
        )
        return False
    return True


def _retry_pending_crops(identity: Any, tenant_id: str, *, retention_set: bool) -> int:
    """Owed crop deletes, only for a face that is no longer active.

    A pending row whose face is still active belongs to a detach that failed before
    ``deactivate_face``: with a retention set, the detach below runs it again (and writes
    the row again); with none, the face is kept by policy and nothing is owed any more.
    """
    if not FACE_CROP_BUCKET:
        return 0
    deleted = 0
    for row in identity.list_face_crop_pending(tenant_id):
        entity_id = str(row.get("entity_id") or "")
        face_id = str(row.get("rekognition_face_id") or "")
        active = any(
            str(face.get("rekognition_face_id") or "") == face_id
            for face in identity.list_faces(tenant_id, entity_id)
        )
        if active:
            if not retention_set:
                identity.delete_face_crop_pending(tenant_id, entity_id, face_id)
            continue
        if _delete_pending_crop(
            identity, tenant_id, entity_id, face_id, str(row.get("crop_key") or "")
        ):
            deleted += 1
    return deleted


def _detach_expired_faces(identity: Any, tenant_id: str, *, cutoff: str, ctx: Any) -> int:
    detached = 0
    for collection in identity.list_collections(tenant_id):
        collection_id = str(collection.get("collection_id") or "")
        if not collection_id:
            continue
        start_key: dict[str, Any] | None = None
        while True:
            members, start_key = identity.page_profiles_by_collection(
                tenant_id, collection_id, start_key=start_key, limit=50
            )
            for member in members:
                entity_id = str(member.get("entity_id") or "")
                if not entity_id:
                    continue
                for row in identity.list_faces(tenant_id, entity_id):
                    face_id = str(row.get("rekognition_face_id") or "")
                    # attach_face writes ``indexed_at``; ``attached_at`` is the voice
                    # evidence field, read only as a fallback.
                    attached = str(row.get("indexed_at") or row.get("attached_at") or "")
                    if row.get("status") != "active" or not face_id or not attached:
                        continue
                    if attached >= cutoff:
                        continue
                    crop_key = str(row.get("crop_key") or "")
                    if crop_key and FACE_CROP_BUCKET:
                        # Before the detach: a crash or a failed crop delete after it
                        # leaves this row, and every later run retries the crop.
                        identity.put_face_crop_pending(
                            tenant_id, entity_id, face_id, crop_key=crop_key
                        )
                    clients.delete_faces(collection_id, [face_id])
                    if identity.deactivate_face(tenant_id, entity_id, face_id, ctx=ctx):
                        detached += 1
                    if crop_key and FACE_CROP_BUCKET:
                        _delete_pending_crop(identity, tenant_id, entity_id, face_id, crop_key)
            if not start_key:
                break
    return detached


def publish_identity_proposals() -> dict[str, int]:
    """Pass 8: publish open identity proposals the review queue has not seen yet."""
    identity = _voice_identity()
    tenants = identity.list_active_tenants()
    pending = published = failed = 0
    for tenant_id in tenants:
        try:
            counts = proposal_outbox.publish_unpublished(tenant_id)
            pending += counts["pending"]
            published += counts["published"]
            # Closes whose IdentityProposalClosed publish failed (``close_pending``).
            closes = proposal_outbox.publish_pending_closes(tenant_id)
            pending += closes["pending"]
            published += closes["published"]
        except Exception:  # noqa: BLE001 — one tenant must not stop the others
            failed += 1
            logger.exception(
                "Identity proposal publishing failed for a tenant", extra={"tenant_id": tenant_id}
            )
    if published:
        metrics.add_metric(
            name="IdentityProposalsPublished", unit=MetricUnit.Count, value=published
        )
    return {"tenants": len(tenants), "pending": pending, "published": published, "failed": failed}


def _voice_identity() -> IdentityRepository:
    return IdentityRepository()


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Scheduled sweep. Each pass is independent — one failing does not skip the rest.

    Independent on purpose: a Rekognition throttle must not stop artifact expiry, and
    an S3 permission problem must not leave transient collections leaking vectors.
    The failures are logged and surfaced in the result rather than raised, because
    the next scheduled run is the retry.
    """
    result: dict[str, Any] = {}
    # ``orphanGraceSeconds`` is an OPERATOR override for a one-off manual invocation
    # (e.g. clearing known orphans now); the schedule sends none and gets the default.
    grace = (event or {}).get("orphanGraceSeconds")
    for name, pass_fn in (
        ("runArtifacts", expire_run_artifacts),
        ("transientCollections", reap_transient_collections),
        (
            "faceOrphans",
            lambda: reconcile_face_orphans(
                grace_seconds=float(grace) if grace is not None else None
            ),
        ),
        ("voiceRetention", sweep_voice_retention),
        ("voiceRegistry", sweep_voice_registry),
        ("faceRetention", sweep_face_retention),
        ("identityProposals", publish_identity_proposals),
    ):
        try:
            result[name] = pass_fn()
        except Exception as exc:  # noqa: BLE001 — one pass must not sink the others
            logger.exception("Sweeper pass failed", extra={"pass": name})
            result[name] = {"error": str(exc)}
    return result

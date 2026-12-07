"""``/search/providers`` — the tenant's externally-owned retrieval lane.

    GET    /search/providers                the tenant's providers (0 or 1) + availability
    POST   /search/providers                add the Bedrock managed KB provider (202)
    GET    /search/providers/{id}           detail, incl. Bedrock resource + sync state
    DELETE /search/providers/{id}           tear it down (202)
    POST   /search/providers/{id}/sync      start an ingestion job (202)

Every mutation is ACCEPTED, not completed: creating a knowledge base takes minutes,
so the handler records intent on the row, publishes an event, and the provisioning
worker does the work. The row's ``status`` is the operator's progress indicator and
``lastError`` is where a failure lands — never a 5xx from this handler after the
fact, because by then the request that caused it has long returned.

REGION GATING IS ENFORCED HERE, NOT ONLY IN THE UI. ``GET`` reports availability so
the UI can grey the option out with a reason; ``POST`` refuses with
``UNSUPPORTED_REGION`` regardless, because a disabled button is not an access
control.

"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError
from domain.provider_events import (
    SearchProviderDeletionRequested,
    SearchProviderRequested,
    SearchProviderSyncRequested,
)
from domain.search_provider import (
    PROVIDER_BEDROCK_MANAGED_KB,
    KbRerankMode,
    ProviderStatus,
    SearchProvider,
    SearchProviderError,
    SegmentationMethod,
    SegmentationSettings,
    provider_availability,
)
from handler import app, tracer
from infra import provider_store

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    paginated_response,
)
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError


def _region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Wire shapes
# ---------------------------------------------------------------------------


def _segmentation_payload(s: SegmentationSettings) -> dict[str, Any]:
    return {"method": s.method.value, "durationSec": s.duration_sec}


def _provider_payload(p: SearchProvider) -> dict[str, Any]:
    r = p.resources
    return {
        "providerId": p.provider_id,
        "kind": p.kind,
        "name": p.name,
        "description": p.description,
        "region": p.region,
        "status": p.status.value,
        "queryable": p.is_queryable,
        "lastError": p.last_error,
        "settings": {
            "audioSegmentation": _segmentation_payload(p.audio_segmentation),
            "videoSegmentation": _segmentation_payload(p.video_segmentation),
            "includeImages": p.include_images,
            "rerank": p.rerank.value,
            "retrieveDepth": p.retrieve_depth,
        },
        "resources": {
            "knowledgeBaseId": r.knowledge_base_id,
            "knowledgeBaseArn": r.knowledge_base_arn,
            "knowledgeBaseStatus": r.knowledge_base_status,
            "dataSourceId": r.data_source_id,
        },
        "sync": {
            "lastJobId": r.last_ingestion_job_id,
            "lastJobStatus": r.last_ingestion_status,
            "startedAt": r.last_ingestion_started_at,
            "completedAt": r.last_ingestion_completed_at,
            "documentsIndexed": r.documents_indexed,
            "documentsFailed": r.documents_failed,
            "inProgress": p.status in (ProviderStatus.INITIAL_SYNC, ProviderStatus.SYNCING),
        },
        "createdBy": p.created_by,
        "createdAt": p.created_at,
        "updatedAt": p.updated_at,
        "revision": p.revision,
    }


def _segmentation_from_body(raw: Any, *, modality: str) -> SegmentationSettings:
    if raw is None:
        return SegmentationSettings()
    if not isinstance(raw, dict):
        raise SearchProviderError(
            "INVALID_SEGMENTATION", f"{modality}Segmentation must be an object"
        )
    method_raw = raw.get("method", SegmentationMethod.DYNAMIC.value)
    try:
        method = SegmentationMethod(method_raw)
    except ValueError as exc:
        raise SearchProviderError(
            "INVALID_SEGMENTATION", f"{modality}Segmentation.method must be dynamic or fixed"
        ) from exc
    try:
        duration = int(raw.get("durationSec", SegmentationSettings().duration_sec))
    except (TypeError, ValueError) as exc:
        raise SearchProviderError(
            "INVALID_SEGMENTATION", f"{modality}Segmentation.durationSec must be an integer"
        ) from exc
    return SegmentationSettings(method=method, duration_sec=duration)


def _provider_from_body(body: dict[str, Any], *, tenant_id: str, user_id: str) -> SearchProvider:
    kind = body.get("kind") or PROVIDER_BEDROCK_MANAGED_KB
    rerank_raw = body.get("rerank", KbRerankMode.NONE.value)
    try:
        rerank = KbRerankMode(rerank_raw)
    except ValueError as exc:
        raise SearchProviderError("INVALID_RERANK", "rerank must be none or cohere") from exc
    try:
        depth = int(
            body.get("retrieveDepth", SearchProvider.__dataclass_fields__["retrieve_depth"].default)
        )
    except (TypeError, ValueError) as exc:
        raise SearchProviderError(
            "INVALID_RETRIEVE_DEPTH", "retrieveDepth must be an integer"
        ) from exc
    now = _now()
    return SearchProvider(
        tenant_id=tenant_id,
        provider_id=f"sp-{uuid.uuid4().hex[:12]}",
        kind=str(kind),
        name=str(body.get("name") or "").strip(),
        description=str(body.get("description") or "").strip()[:500],
        region=_region(),
        audio_segmentation=_segmentation_from_body(body.get("audioSegmentation"), modality="audio"),
        video_segmentation=_segmentation_from_body(body.get("videoSegmentation"), modality="video"),
        include_images=bool(body.get("includeImages", True)),
        rerank=rerank,
        retrieve_depth=depth,
        created_by=user_id,
        created_at=now,
        updated_at=now,
    )


def _bad_request(exc: SearchProviderError):
    return error_response(code=exc.code, message=exc.message, status_code=400)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/search/providers")
@tracer.capture_method
def list_providers():
    """The tenant's providers plus what this Region can offer.

    ``availability`` rides along so the settings page renders the add button in the
    right state on first paint, without a second round trip.
    """
    ctx = get_current_context()
    providers = provider_store.list_providers(ctx.tenant_id)
    # The settings page reads the LIST, so that is where a stale row is usually seen.
    for provider in providers:
        _nudge_if_stale(provider)
    items = [_provider_payload(p) for p in providers]
    return paginated_response(
        items=items,
        next_cursor=None,
        has_more=False,
        page_size=max(len(items), 1),
        summary={
            "availability": provider_availability(_region()),
            "limits": {"maxProvidersPerTenant": 1},
        },
    )


@app.post("/search/providers")
@tracer.capture_method
def create_provider():
    """Add the provider and start provisioning. 202 with the row in ``provisioning``."""
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    try:
        provider = _provider_from_body(body, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
        provider.validate()
    except SearchProviderError as exc:
        return _bad_request(exc)

    try:
        provider_store.create_provider(provider)
    except ConflictError as exc:
        return error_response(code="PROVIDER_EXISTS", message=str(exc), status_code=409)

    publish_event(
        SearchProviderRequested(
            tenant_id=ctx.tenant_id, provider_id=provider.provider_id, performed_by=ctx.user_id
        )
    )
    return json_response(_provider_payload(provider), status_code=202)


#: How long a row may claim a job is in flight without being touched before a read asks
#: the worker to check. The poll chain re-writes the row every ~30 s while a job runs, so
#: ten minutes of silence means the chain has stopped, not that the job is slow.
_STALE_IN_FLIGHT_SECONDS = 600
_IN_FLIGHT_JOB_STATES = {"STARTING", "IN_PROGRESS", "STOPPING"}


def _nudge_if_stale(provider) -> None:
    """Ask the worker to reconcile a row whose poll chain has evidently stopped.

    The worker learns that a job finished only by polling it; if that chain ends early the
    row says IN_PROGRESS for ever. This has happened two ways: a row left IN_PROGRESS for
    fourteen hours, and a chain that consumed its last poll without re-arming, leaving 82
    indexed documents reported as 21 and "Syncing" in the UI after Bedrock had finished.

    The API still never calls Bedrock on read. It publishes the ordinary sync request,
    and the worker's existing reconciliation (`_start_sync` asks Bedrock before folding
    into an in-flight job) repairs the row — the same path an operator's "Sync now" takes.
    If the job really is still running the worker simply re-arms one poll, so a nudge is
    harmless; the ten-minute threshold only keeps reads from nudging on every call.
    """
    r = provider.resources
    if (r.last_ingestion_status or "") not in _IN_FLIGHT_JOB_STATES or not r.last_ingestion_job_id:
        return
    try:
        age = (datetime.now(UTC) - datetime.fromisoformat(provider.updated_at)).total_seconds()
    except (TypeError, ValueError):
        return
    if age < _STALE_IN_FLIGHT_SECONDS:
        return
    # ONE nudge per stale window, across every reader: without the claim, each GET and
    # each list of a stuck row published another sync request until the worker wrote it.
    since = (datetime.now(UTC) - timedelta(seconds=_STALE_IN_FLIGHT_SECONDS)).isoformat()
    try:
        claimed = provider_store.claim_stale_nudge(
            provider.tenant_id, provider.provider_id, not_before=since
        )
    except ClientError:
        # A read must not fail because the repair hint could not be recorded.
        return
    if not claimed:
        return
    publish_event(
        SearchProviderSyncRequested(
            tenant_id=provider.tenant_id,
            provider_id=provider.provider_id,
            performed_by="system:stale-status-reconcile",
        )
    )


@app.get("/search/providers/<provider_id>")
@tracer.capture_method
def get_provider(provider_id: str):
    ctx = get_current_context()
    provider = provider_store.require_provider(ctx.tenant_id, provider_id)
    _nudge_if_stale(provider)
    return json_response(_provider_payload(provider))


@app.delete("/search/providers/<provider_id>")
@tracer.capture_method
def delete_provider(provider_id: str):
    """Mark deleting and hand off. 202; the row disappears when the worker finishes.

    The row is kept in ``deleting`` rather than removed here for two reasons: it
    holds the tenant's singleton slot until the knowledge base is actually gone, and
    it carries the resource ids the worker needs to tear down.
    """
    ctx = get_current_context()
    provider = provider_store.require_provider(ctx.tenant_id, provider_id)
    if provider.status is not ProviderStatus.DELETING:
        provider = provider_store.update_provider(
            provider.with_status(ProviderStatus.DELETING, updated_at=_now()),
            expected_revision=provider.revision,
        )
    publish_event(
        SearchProviderDeletionRequested(
            tenant_id=ctx.tenant_id, provider_id=provider_id, performed_by=ctx.user_id
        )
    )
    return json_response(_provider_payload(provider), status_code=202)


@app.post("/search/providers/<provider_id>/sync")
@tracer.capture_method
def sync_provider(provider_id: str):
    """Start an ingestion job. 202. A job already running absorbs the request."""
    ctx = get_current_context()
    provider = provider_store.require_provider(ctx.tenant_id, provider_id)
    if provider.status in (ProviderStatus.DELETING, ProviderStatus.FAILED):
        return error_response(
            code="PROVIDER_NOT_SYNCABLE",
            message=f"a provider in status {provider.status.value} cannot be synced",
            status_code=409,
        )
    if provider.status is ProviderStatus.PROVISIONING:
        return error_response(
            code="PROVIDER_NOT_READY",
            message="the knowledge base is still being created; the first sync starts automatically",
            status_code=409,
        )
    publish_event(
        SearchProviderSyncRequested(
            tenant_id=ctx.tenant_id, provider_id=provider_id, performed_by=ctx.user_id
        )
    )
    return json_response(_provider_payload(provider), status_code=202)

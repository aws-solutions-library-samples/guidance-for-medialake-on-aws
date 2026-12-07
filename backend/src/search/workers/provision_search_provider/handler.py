"""Provision, sync and delete the per-tenant Bedrock managed Knowledge Base.

Consumes the three ``SearchProvider*Requested`` events the Search API publishes,
one SQS record per invocation (the queue's batch size is 1: two creates for one
tenant in one batch would race into two knowledge bases).

STATE LIVES ON THE PROVIDER ROW, NOT IN THIS FUNCTION
-----------------------------------------------------
Every step reads the row, does exactly one Bedrock call that moves the resource
forward, writes what it learned back with an optimistic revision, and returns. The
row's ``resources`` block is the checkpoint: a redelivered event finds the KB id
already recorded and does not create a second KB. That is what makes at-least-once
delivery safe here, and it is why the worker never sleeps waiting for Bedrock —
``CREATING → ACTIVE`` takes minutes, so the poll is a re-published event rather
than a loop inside a Lambda that API Gateway is not waiting on but a 5-minute
timeout is.

PROVISION
    row.status == provisioning, no KB id  → CreateKnowledgeBase, record id
    KB id, no data source                  → GetKnowledgeBase; if ACTIVE →
                                             CreateDataSource + StartIngestionJob,
                                             status → initial_sync; if CREATING →
                                             re-publish; if FAILED → status failed
SYNC (poll_job_id set)
    GetIngestionJob → copy statistics; status per ``status_after_ingestion``;
    while the job is still running → re-publish with the same poll_job_id
SYNC (no poll_job_id)
    StartIngestionJob → status syncing (or initial_sync), publish a poll
DELETE
    DeleteDataSource → DeleteKnowledgeBase → purge supplemental prefix →
    deregister both → delete the row (releases the tenant's slot)

EVERY RESOURCE IS REGISTERED THE MOMENT IT EXISTS
-------------------------------------------------
The KB is registered right after CreateKnowledgeBase returns, before anything else
can fail; the data source likewise. A provider that fails half-way is therefore
still fully swept on deprovision (AGENTS.md "Runtime resource registration").

"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import BotoCoreError, ClientError
from domain.provider_events import (
    SOURCE as EVENT_SOURCE,
)
from domain.provider_events import (
    SearchProviderDeleted,
    SearchProviderFailed,
    SearchProviderReady,
    SearchProviderSyncRequested,
)
from domain.search_provider import (
    ProviderResources,
    ProviderStatus,
    SearchProvider,
    status_after_ingestion,
)
from infra import provider_store
from infra.bedrock_kb_gateway import KnowledgeBaseAdmin, KnowledgeBaseSpec, kb_source_prefix
from infra.kb_source_mirror import mirror_tenant_proxies

try:
    import live_assets
except ModuleNotFoundError:  # pytest imports the worker as a package
    from workers.provision_search_provider import live_assets

from shared_utilities import EventTypes, background_middleware
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError
from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry
from shared_utilities.sqs_send import send_message as sqs_send_message

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)

#: Bedrock's KB status strings.
_KB_ACTIVE = "ACTIVE"
_KB_FAILED = "FAILED"
_KB_IN_FLIGHT = {"CREATING", "UPDATING"}
#: Bedrock's ingestion-job status strings that mean "still running".
_JOB_IN_FLIGHT = {"STARTING", "IN_PROGRESS", "STOPPING"}
#: How long the worker waits after the LAST new proxy before syncing automatically.
#: Long enough that a connector landing hundreds of proxies over several minutes
#: collapses into one job; short enough that a single upload is searchable within a few
#: minutes without anyone pressing "Sync now". Measured on a test deployment: eight uploads produced
#: their proxies over a four-second window, and the news programmes over ~30 minutes with
#: gaps under two minutes — so two minutes of quiet is a good reading of "the batch is in".
_AUTO_SYNC_QUIET_SECONDS = 120
#: The asset-domain event that means "a new proxy exists". Not imported from the assets
#: package: this worker must not depend on another service's layer for one string.
_REPRESENTATION_REGISTERED = "RepresentationRegistered"
#: A purpose in the ``proxy/*`` family is what the mirror copies; anything else (a master,
#: a thumbnail derivative, a package) is not indexed and must not arm a sync.
_PROXY_PURPOSE_PREFIX = "proxy/"
#: Bedrock's data-source status strings. A data source is CREATING briefly after
#: CreateDataSource returns; only AVAILABLE accepts StartIngestionJob.
_DS_AVAILABLE = "AVAILABLE"
_DS_IN_FLIGHT = {"CREATING"}

#: Supplemental-bucket prefix Bedrock uses per KB. Mirrors
#: ``SearchService.BedrockKnowledgeBase.SUPPLEMENTAL_KB_PREFIX``.
_SUPPLEMENTAL_KB_PREFIX = "aws/bedrock/knowledge_bases/"

_admin: KnowledgeBaseAdmin | None = None
_s3: Any = None
_sts_account: str | None = None


def _kb_admin() -> KnowledgeBaseAdmin:
    global _admin
    if _admin is None:
        _admin = KnowledgeBaseAdmin()
    return _admin


def _s3_client() -> Any:
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def _account_id() -> str:
    """The bucket owner for the data source. Injected by the stack; falls back to STS
    only when unset so a test can run without a stack."""
    global _sts_account
    if _sts_account is None:
        _sts_account = (
            os.environ.get("AWS_ACCOUNT_ID") or boto3.client("sts").get_caller_identity()["Account"]
        )
    return _sts_account


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _deployment() -> str:
    """``{prefix}-{env}`` — the sweeper's tag value and every physical name's prefix."""
    return os.environ.get("SEARCH_KB_DEPLOYMENT", "")


#: How long a poll waits before the worker looks at Bedrock again. A KB spends
#: minutes in CREATING and an ingestion job minutes to hours in IN_PROGRESS, so a
#: poll that re-entered the queue immediately would burn an invocation a second for
#: nothing. SQS delay caps at 15 minutes; this is well inside it.
_POLL_DELAY_SECONDS = 30


def _spec(provider: SearchProvider) -> KnowledgeBaseSpec:
    return KnowledgeBaseSpec(
        service_role_arn=os.environ["SEARCH_KB_SERVICE_ROLE_ARN"],
        source_bucket=os.environ["SEARCH_KB_SOURCE_BUCKET"],
        supplemental_bucket=os.environ["SEARCH_KB_SUPPLEMENTAL_BUCKET"],
        mirror_bucket=os.environ["SEARCH_KB_MIRROR_BUCKET"],
        account_id=_account_id(),
        deployment=_deployment(),
        # Suffixed with the PROVIDER id, not just the tenant: KB names are unique per
        # account and DeleteKnowledgeBase is asynchronous, so a tenant that deletes its
        # provider and adds a new one within minutes collides with the old name while
        # it is still DELETING (observed live). The tenant is on the tag.
        kb_name=f"{_deployment()}-kb-{provider.tenant_id}-{provider.provider_id}"[:100],
    )


def _registry() -> RuntimeResourceRegistry:
    return RuntimeResourceRegistry(table_name=os.environ["SEARCH_CONFIG_TABLE_NAME"])


# ---------------------------------------------------------------------------
# Runtime resource registration
# ---------------------------------------------------------------------------


def _register_runtime_resources(provider: SearchProvider, resources: ProviderResources) -> None:
    """Record what exists so the deprovision sweeper can delete it. Best-effort: a
    bookkeeping failure must never fail the operator's request."""
    try:
        registry = _registry()
        if resources.knowledge_base_id:
            registry.register(
                tenant_id=provider.tenant_id,
                service="search",
                resource_type=ResourceType.BEDROCK_KNOWLEDGE_BASE,
                physical_id=resources.knowledge_base_id,
                arn=resources.knowledge_base_arn or "",
                parent_entity_id=provider.provider_id,
                extra={"kb_name": _spec(provider).kb_name},
            )
        if resources.data_source_id and resources.knowledge_base_id:
            registry.register(
                tenant_id=provider.tenant_id,
                service="search",
                resource_type=ResourceType.BEDROCK_DATA_SOURCE,
                physical_id=resources.data_source_id,
                arn="",
                parent_entity_id=provider.provider_id,
                # REQUIRED: a data source is addressed as (kb, ds).
                extra={"knowledge_base_id": resources.knowledge_base_id},
            )
    except Exception:  # noqa: BLE001 - bookkeeping must not fail the request
        logger.exception(
            "Runtime resource registration failed",
            extra={"provider_id": provider.provider_id, "tenant_id": provider.tenant_id},
        )


def _deregister_runtime_resources(provider: SearchProvider) -> None:
    try:
        registry = _registry()
        r = provider.resources
        if r.data_source_id:
            registry.deregister(
                tenant_id=provider.tenant_id,
                service="search",
                resource_type=ResourceType.BEDROCK_DATA_SOURCE,
                physical_id=r.data_source_id,
            )
        if r.knowledge_base_id:
            registry.deregister(
                tenant_id=provider.tenant_id,
                service="search",
                resource_type=ResourceType.BEDROCK_KNOWLEDGE_BASE,
                physical_id=r.knowledge_base_id,
            )
    except Exception:  # noqa: BLE001
        logger.exception(
            "Runtime resource deregistration failed", extra={"provider_id": provider.provider_id}
        )


# ---------------------------------------------------------------------------
# Row helpers
# ---------------------------------------------------------------------------


def _save(provider: SearchProvider, updated: SearchProvider) -> SearchProvider:
    """Persist ``updated`` if the row is still at ``provider.revision``.

    A lost race means the operator deleted (or the API otherwise moved) the row
    between our read and our write. The event is NOT retried: the resource state we
    just created is already recorded by the registry, and the next event for this
    provider will read the fresh row.
    """
    try:
        return provider_store.update_provider(updated, expected_revision=provider.revision)
    except ConflictError:
        logger.warning(
            "Provider row moved concurrently; dropping this step's write",
            extra={"provider_id": provider.provider_id, "revision": provider.revision},
        )
        return provider_store.require_provider(provider.tenant_id, provider.provider_id)


def _fail(provider: SearchProvider, *, stage: str, error: str) -> None:
    logger.error(
        "Provider provisioning failed",
        extra={"provider_id": provider.provider_id, "stage": stage, "error": error[:500]},
    )
    _save(
        provider,
        provider.with_status(
            ProviderStatus.FAILED, error=f"{stage}: {error}"[:1000], updated_at=_now()
        ),
    )
    publish_event(
        SearchProviderFailed(
            tenant_id=provider.tenant_id,
            provider_id=provider.provider_id,
            stage=stage,
            error=error[:500],
        )
    )


_sqs: Any = None


def _sqs_client() -> Any:
    global _sqs
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def _republish_poll(provider: SearchProvider, *, job_id: str = "") -> None:
    """Ask for another look in :data:`_POLL_DELAY_SECONDS`.

    Sent STRAIGHT TO THIS WORKER'S QUEUE with a delay, not through EventBridge:
    EventBridge has no delivery delay, so a poll routed that way would be back in
    under a second. The body is the same envelope EventBridge would have written
    (``detail-type`` + ``detail``), so ``record_handler`` needs no second code path.
    """
    event = SearchProviderSyncRequested(
        tenant_id=provider.tenant_id, provider_id=provider.provider_id, poll_job_id=job_id
    )
    queue_url = os.environ.get("SEARCH_KB_PROVISIONER_QUEUE_URL", "")
    if not queue_url:
        # No queue configured (tests, or a misconfigured deploy): fall back to the bus so
        # the poll still happens, just without pacing.
        publish_event(event)
        return
    sqs_send_message(
        queue_url,
        {
            "source": event.source,
            "detail-type": event.detail_type,
            "detail": {
                "tenant_id": event.tenant_id,
                "provider_id": event.provider_id,
                "poll_job_id": event.poll_job_id,
            },
        },
        tenant_id=provider.tenant_id,
        delay_seconds=_POLL_DELAY_SECONDS,
        client=_sqs_client(),
    )


# ---------------------------------------------------------------------------
# Automatic sync after new proxies


def _arm_auto_sync(provider: SearchProvider, *, stamp: str) -> None:
    """Send this worker a delayed ``SearchProviderAutoSyncDue`` carrying ``stamp``."""
    queue_url = os.environ.get("SEARCH_KB_PROVISIONER_QUEUE_URL", "")
    body = {
        "source": EVENT_SOURCE,
        "detail-type": EventTypes.SEARCH_PROVIDER_AUTO_SYNC_DUE,
        "detail": {
            "tenant_id": provider.tenant_id,
            "provider_id": provider.provider_id,
            "stamp": stamp,
        },
    }
    if not queue_url:
        # No queue (tests / misconfiguration): no delay is possible, so run it now rather
        # than lose the sync. The stamp check below still makes this idempotent.
        process_event(body["detail-type"], body["detail"])
        return
    sqs_send_message(
        queue_url,
        body,
        tenant_id=provider.tenant_id,
        delay_seconds=_AUTO_SYNC_QUIET_SECONDS,
        client=_sqs_client(),
    )


def on_representation_registered(detail: dict[str, Any]) -> None:
    """A new representation exists somewhere in a tenant. If it is a PROXY and the tenant
    has a ready knowledge base, re-stamp the provider and arm one delayed sync.

    Why this event and not ``ConnectorCreated``: at connector creation there is nothing to
    index yet — on a test deployment the first proxy landed seven minutes after the connector did — so a
    sync then would index nothing and report success. A proxy is the thing the knowledge
    base actually reads, so its arrival is the fact that makes a sync worth running.

    Why a debounce and not a sync per proxy: an ingestion job is over the WHOLE corpus and
    every newly mirrored document is a paid Marengo call. Hundreds of proxies arriving from
    one connector must become one job, started when they stop arriving.
    """
    tenant_id = detail.get("tenant_id") or ""
    purposes = detail.get("purposes") or []
    if not tenant_id:
        return
    if not any(str(p).startswith(_PROXY_PURPOSE_PREFIX) for p in purposes):
        return
    provider = provider_store.get_active_provider(tenant_id)
    if provider is None:
        return
    if provider.status not in (ProviderStatus.READY, ProviderStatus.SYNCING):
        # Provisioning, initial sync, failed or deleting: the first sync (or the operator)
        # owns the next move. A provider mid-initial-sync will mirror this proxy anyway.
        return
    stamp = _now()
    provider = _save(
        provider,
        provider.with_status(
            provider.status,
            resources=_replace(provider.resources, pending_sync_stamp=stamp),
            updated_at=stamp,
        ),
    )
    _arm_auto_sync(provider, stamp=stamp)
    logger.info(
        "New proxy; automatic sync armed",
        extra={
            "provider_id": provider.provider_id,
            "asset_id": detail.get("asset_id"),
            "stamp": stamp,
        },
    )


def auto_sync_due(provider: SearchProvider, *, stamp: str) -> None:
    """The delayed follow-up. Run the sync only if no newer proxy re-armed it since."""
    current = provider.resources.pending_sync_stamp
    if not current or current != stamp:
        # A later proxy re-stamped the row and armed its own follow-up, which will arrive
        # after ITS quiet period. This one is superseded; do nothing.
        logger.info(
            "Automatic sync superseded by a newer proxy",
            extra={"provider_id": provider.provider_id, "stamp": stamp, "current": current},
        )
        return
    provider = _save(
        provider,
        provider.with_status(
            provider.status,
            resources=_replace(provider.resources, pending_sync_stamp=None),
            updated_at=_now(),
        ),
    )
    logger.info("Automatic sync starting", extra={"provider_id": provider.provider_id})
    sync(provider, poll_job_id="")


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


@tracer.capture_method
def provision(provider: SearchProvider) -> None:
    """Advance a provisioning provider by exactly one Bedrock call."""
    if provider.status is not ProviderStatus.PROVISIONING:
        logger.info(
            "Provision event for a provider no longer provisioning; ignoring",
            extra={"provider_id": provider.provider_id, "status": provider.status.value},
        )
        return

    admin = _kb_admin()
    spec = _spec(provider)
    resources = provider.resources

    # The knowledge base.
    if not resources.knowledge_base_id:
        try:
            created = admin.create_knowledge_base(provider, spec)
        except (ClientError, BotoCoreError) as exc:
            _fail(provider, stage="create_knowledge_base", error=str(exc))
            return
        resources = ProviderResources(
            knowledge_base_id=created["knowledge_base_id"],
            knowledge_base_arn=created["knowledge_base_arn"],
            knowledge_base_status=created.get("status"),
        )
        # Registered BEFORE anything else can fail.
        _register_runtime_resources(provider, resources)
        provider = _save(
            provider,
            provider.with_status(
                ProviderStatus.PROVISIONING, resources=resources, updated_at=_now()
            ),
        )
        _republish_poll(provider)
        return

    # Wait for ACTIVE, then the data source and the first sync.
    try:
        kb = admin.describe_knowledge_base(resources.knowledge_base_id)
    except (ClientError, BotoCoreError) as exc:
        _fail(provider, stage="get_knowledge_base", error=str(exc))
        return

    if kb["status"] in _KB_IN_FLIGHT:
        if kb["status"] != resources.knowledge_base_status:
            provider = _save(
                provider,
                provider.with_status(
                    ProviderStatus.PROVISIONING,
                    resources=_replace(resources, knowledge_base_status=kb["status"]),
                    updated_at=_now(),
                ),
            )
        _republish_poll(provider)
        return
    if kb["status"] != _KB_ACTIVE:
        reasons = "; ".join(kb.get("failure_reasons") or []) or f"status {kb['status']}"
        _fail(provider, stage="knowledge_base", error=reasons)
        return

    if not resources.data_source_id:
        try:
            ds = admin.create_data_source(provider, spec, resources.knowledge_base_id)
        except (ClientError, BotoCoreError) as exc:
            _fail(provider, stage="create_data_source", error=str(exc))
            return
        resources = _replace(
            resources, data_source_id=ds["data_source_id"], knowledge_base_status=_KB_ACTIVE
        )
        _register_runtime_resources(provider, resources)
        provider = _save(
            provider,
            provider.with_status(
                ProviderStatus.PROVISIONING, resources=resources, updated_at=_now()
            ),
        )
        # CreateDataSource returns while the data source is still CREATING, and
        # StartIngestionJob is refused with ConflictException until it is AVAILABLE
        # (observed live on the first provisioning: a few seconds). Poll rather than
        # start now.
        _republish_poll(provider)
        return

    # Wait for the data source, then the first sync.
    try:
        ds = admin.describe_data_source(resources.knowledge_base_id, resources.data_source_id)
    except (ClientError, BotoCoreError) as exc:
        _fail(provider, stage="get_data_source", error=str(exc))
        return
    if ds["status"] in _DS_IN_FLIGHT:
        _republish_poll(provider)
        return
    if ds["status"] != _DS_AVAILABLE:
        reasons = "; ".join(ds.get("failure_reasons") or []) or f"status {ds['status']}"
        _fail(provider, stage="data_source", error=reasons)
        return

    _start_sync(provider, initial=True)


@tracer.capture_method
def sync(provider: SearchProvider, *, poll_job_id: str = "") -> None:
    """Start an ingestion job, or poll the one named."""
    if provider.status in (ProviderStatus.DELETING, ProviderStatus.FAILED):
        logger.info(
            "Sync event for a provider that cannot sync; ignoring",
            extra={"provider_id": provider.provider_id, "status": provider.status.value},
        )
        return
    if provider.status is ProviderStatus.PROVISIONING:
        # A poll re-published during provisioning: keep advancing the create.
        provision(provider)
        return
    if poll_job_id:
        _poll_job(provider, poll_job_id)
        return
    # A mirror pass that ran out of budget re-sends this request without a job id. If
    # that happened during the FIRST sync the provider still reads `initial_sync`, and
    # the resumed pass must keep those semantics — a failure is then `failed`, not "keep
    # the last good index", because there is no last good index yet.
    _start_sync(provider, initial=provider.status is ProviderStatus.INITIAL_SYNC)


def _start_sync(provider: SearchProvider, *, initial: bool) -> None:
    r = provider.resources
    if not (r.knowledge_base_id and r.data_source_id):
        _fail(provider, stage="ingestion", error="knowledge base or data source missing")
        return
    if r.last_ingestion_job_id and (r.last_ingestion_status or "") in _JOB_IN_FLIGHT:
        # The row says a job is running. DO NOT TAKE ITS WORD FOR IT — ask Bedrock.
        #
        # The row is written by the poll chain, and the poll chain is the only thing that
        # ever observes a job finishing. If that chain breaks, the row freezes on
        # `IN_PROGRESS` and every later sync request folds into a job that Bedrock
        # completed long ago — re-polling it forever, never starting a new one, while the
        # provider reads `syncing` indefinitely. Seen live: two poll chains ran in parallel
        # after a mirror requeue and a user re-sync both reached this branch, the last
        # SendMessage was deleted with the wrong batch, and the provider sat on
        # `IN_PROGRESS` / 24 documents for fourteen hours after Bedrock reported COMPLETE
        # with 109.
        #
        # Polling here is the repair: `_poll_job` reads the real status, writes it to the
        # row and, if the job is genuinely still running, re-arms a SINGLE chain. If it
        # has finished, the row is now correct and this request falls through to start
        # the sync that was asked for. Either way one GetIngestionJob is cheaper than a
        # provider that can never sync again.
        _poll_job(provider, r.last_ingestion_job_id)
        refreshed = provider_store.get_provider(provider.tenant_id, provider.provider_id)
        if refreshed is None:
            return
        if (refreshed.resources.last_ingestion_status or "") in _JOB_IN_FLIGHT:
            # Genuinely still running: `_poll_job` has already re-armed the chain. A
            # second `_republish_poll` here is exactly how the parallel chains started.
            return
        provider = refreshed
        r = provider.resources
    # Bring the knowledge base's source prefix up to date FIRST: it reads a mirror of
    # the tenant's proxies, not Derived itself (see infra.kb_source_mirror for why).
    try:
        mirrored = mirror_tenant_proxies(
            tenant_id=provider.tenant_id,
            source_bucket=os.environ["SEARCH_KB_SOURCE_BUCKET"],
            target_bucket=os.environ["SEARCH_KB_MIRROR_BUCKET"],
            include_images=provider.include_images,
            s3=_s3_client(),
            # Only assets that still exist: a purged asset's proxies stay in Derived, and
            # without this they were re-embedded (and billed) on every sync.
            liveness=lambda ids: live_assets.live_among(provider.tenant_id, ids),
        )
    except (ClientError, BotoCoreError, KeyError) as exc:
        if initial:
            _fail(provider, stage="mirror_proxies", error=str(exc))
        else:
            _save(
                provider,
                provider.with_status(
                    ProviderStatus.READY, error=f"mirror_proxies: {exc}"[:1000], updated_at=_now()
                ),
            )
        return
    logger.info(
        "Knowledge base source mirrored",
        extra={"provider_id": provider.provider_id, **mirrored.as_dict()},
    )
    if not mirrored.complete:
        # The copy budget ran out with proxies still to copy. Starting the ingestion job
        # now would index a corpus with holes in it and report COMPLETE — so instead the
        # provider is marked syncing (it IS: the mirror is the first half of a sync) and
        # this same request is re-sent, with no job id, so the next attempt resumes the
        # copy where the ETag skip leaves off. Each pass copies a full budget's worth, so
        # a corpus of any size converges in a bounded number of passes rather than one
        # unbounded invocation the runtime would kill.
        logger.info(
            "Mirror incomplete within the copy budget; scheduling another pass",
            extra={"provider_id": provider.provider_id, "remaining": mirrored.remaining},
        )
        status = ProviderStatus.INITIAL_SYNC if initial else ProviderStatus.SYNCING
        provider = _save(provider, provider.with_status(status, updated_at=_now()))
        _republish_poll(provider)
        return
    try:
        job = _kb_admin().start_ingestion_job(
            r.knowledge_base_id,
            r.data_source_id,
            description="Media Lake initial proxy sync" if initial else "Media Lake proxy sync",
        )
    except (ClientError, BotoCoreError) as exc:
        if initial:
            _fail(provider, stage="start_ingestion_job", error=str(exc))
        else:
            # A failed RE-sync leaves the last good index in service.
            _save(
                provider,
                provider.with_status(
                    ProviderStatus.READY,
                    error=f"start_ingestion_job: {exc}"[:1000],
                    updated_at=_now(),
                ),
            )
        return
    resources = _replace(
        r,
        last_ingestion_job_id=job["job_id"],
        last_ingestion_status=job.get("status") or "STARTING",
        last_ingestion_started_at=job.get("started_at") or _now(),
        last_ingestion_completed_at=None,
    )
    status = ProviderStatus.INITIAL_SYNC if initial else ProviderStatus.SYNCING
    provider = _save(provider, provider.with_status(status, resources=resources, updated_at=_now()))
    _republish_poll(provider, job_id=job["job_id"])


def _poll_job(provider: SearchProvider, job_id: str) -> None:
    r = provider.resources
    if job_id != r.last_ingestion_job_id:
        logger.info(
            "Poll for a superseded ingestion job; ignoring",
            extra={"provider_id": provider.provider_id, "job_id": job_id},
        )
        return
    try:
        job = _kb_admin().describe_ingestion_job(r.knowledge_base_id, r.data_source_id, job_id)
    except (ClientError, BotoCoreError) as exc:
        logger.warning(
            "GetIngestionJob failed; will re-poll",
            extra={"provider_id": provider.provider_id, "error": str(exc)[:300]},
        )
        raise  # let SQS redeliver; the job is still Bedrock's to run

    new_status = status_after_ingestion(provider.status, job["status"])
    finished = job["status"] not in _JOB_IN_FLIGHT
    resources = _replace(
        r,
        last_ingestion_status=job["status"],
        last_ingestion_completed_at=job.get("updated_at") if finished else None,
        documents_indexed=job.get("documents_indexed"),
        documents_failed=job.get("documents_failed"),
    )
    error = None
    if finished and job["status"] != "COMPLETE":
        error = "ingestion: " + ("; ".join(job.get("failure_reasons") or []) or job["status"])
    provider = _save(
        provider,
        provider.with_status(new_status, error=error, resources=resources, updated_at=_now()),
    )

    if not finished:
        _republish_poll(provider, job_id=job_id)
        return
    if new_status is ProviderStatus.READY and job["status"] == "COMPLETE":
        publish_event(
            SearchProviderReady(
                tenant_id=provider.tenant_id,
                provider_id=provider.provider_id,
                knowledge_base_id=r.knowledge_base_id or "",
                documents_indexed=int(job.get("documents_indexed") or 0),
            )
        )
    elif new_status is ProviderStatus.FAILED:
        publish_event(
            SearchProviderFailed(
                tenant_id=provider.tenant_id,
                provider_id=provider.provider_id,
                stage="ingestion",
                error=(error or "")[:500],
            )
        )


@tracer.capture_method
def delete(provider: SearchProvider) -> None:
    """Tear down in dependency order, then release the tenant's slot.

    Each Bedrock delete is idempotent (already-gone is fine), so a redelivery after
    a partial teardown simply continues. The row is deleted LAST, because it is what
    holds the tenant's singleton slot and what the sweeper's registry rows hang off.
    """
    admin = _kb_admin()
    r = provider.resources
    if r.knowledge_base_id and r.data_source_id:
        admin.delete_data_source(r.knowledge_base_id, r.data_source_id)
    if r.knowledge_base_id:
        admin.delete_knowledge_base(r.knowledge_base_id)
        _purge_supplemental(r.knowledge_base_id)
    _purge_prefix(
        os.environ.get("SEARCH_KB_MIRROR_BUCKET", ""), kb_source_prefix(provider.tenant_id)
    )
    _deregister_runtime_resources(provider)
    provider_store.delete_provider(provider.tenant_id, provider.provider_id)
    publish_event(
        SearchProviderDeleted(
            tenant_id=provider.tenant_id,
            provider_id=provider.provider_id,
            knowledge_base_id=r.knowledge_base_id or "",
        )
    )
    logger.info(
        "Search provider deleted",
        extra={"provider_id": provider.provider_id, "knowledge_base_id": r.knowledge_base_id},
    )


def _purge_prefix(bucket: str, prefix: str) -> None:
    """Best-effort delete of everything under ``prefix``."""
    if not (bucket and prefix):
        return
    try:
        s3 = _s3_client()
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            keys = [{"Key": o["Key"]} for o in page.get("Contents", []) or []]
            if keys:
                s3.delete_objects(Bucket=bucket, Delete={"Objects": keys, "Quiet": True})
    except Exception:  # noqa: BLE001
        logger.exception("Prefix purge failed", extra={"bucket": bucket, "prefix": prefix})


def _purge_supplemental(knowledge_base_id: str) -> None:
    """Delete Bedrock's processed content for this KB from the supplemental bucket.

    Best-effort: the KB is already gone and the bucket has no lifecycle rule that
    could reach a mid-path KB id (see the bucket construct), so this is the only
    moment the content is known to be unreferenced. A failure is logged, not raised —
    it must not block releasing the tenant's slot.
    """
    bucket = os.environ.get("SEARCH_KB_SUPPLEMENTAL_BUCKET", "")
    if not bucket:
        return
    prefix = f"{_SUPPLEMENTAL_KB_PREFIX}{knowledge_base_id}/"
    try:
        s3 = _s3_client()
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            keys = [{"Key": o["Key"]} for o in page.get("Contents", []) or []]
            if keys:
                s3.delete_objects(Bucket=bucket, Delete={"Objects": keys, "Quiet": True})
    except Exception:  # noqa: BLE001
        logger.exception(
            "Supplemental content purge failed", extra={"bucket": bucket, "prefix": prefix}
        )


def _replace(resources: ProviderResources, **changes: Any) -> ProviderResources:
    from dataclasses import replace

    return replace(resources, **changes)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


#: The tenants domain's cascade-erasure event. Routed into this worker's queue by
#: the stack so a deleted tenant's knowledge base is torn down with the tenant —
#: otherwise it would keep billing for vectors nobody can query.
_TENANT_DELETION_REQUESTED = "TenantDeletionRequested"


def _deprovision_tenant(tenant_id: str) -> None:
    """Tear down the tenant's provider, if it has one. Idempotent: a second delivery
    finds no active provider and does nothing."""
    provider = provider_store.get_active_provider(tenant_id)
    if provider is None:
        logger.info("Tenant has no search provider to deprovision", extra={"tenant_id": tenant_id})
        return
    if provider.status is not ProviderStatus.DELETING:
        provider = _save(provider, provider.with_status(ProviderStatus.DELETING, updated_at=_now()))
    delete(provider)


@tracer.capture_method
def process_event(detail_type: str, detail: dict[str, Any]) -> None:
    tenant_id = detail.get("tenant_id") or ""
    if detail_type == _TENANT_DELETION_REQUESTED:
        if tenant_id:
            _deprovision_tenant(tenant_id)
        else:
            logger.warning("TenantDeletionRequested without tenant_id; dropping")
        return

    if detail_type == _REPRESENTATION_REGISTERED:
        # An asset-domain event: it names a tenant and an asset, never a provider.
        on_representation_registered(detail)
        return

    provider_id = detail.get("provider_id") or ""
    if not (tenant_id and provider_id):
        logger.warning("Provider event without tenant/provider id; dropping", extra=detail)
        return
    provider = provider_store.get_provider(tenant_id, provider_id)
    if provider is None:
        # Deleted between publish and delivery; nothing to do and nothing to retry.
        logger.info(
            "Provider event for a row that no longer exists; dropping",
            extra={"provider_id": provider_id, "detail_type": detail_type},
        )
        return

    if detail_type == EventTypes.SEARCH_PROVIDER_REQUESTED:
        provision(provider)
    elif detail_type == EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED:
        sync(provider, poll_job_id=detail.get("poll_job_id") or "")
    elif detail_type == EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED:
        delete(provider)
    elif detail_type == EventTypes.SEARCH_PROVIDER_AUTO_SYNC_DUE:
        auto_sync_due(provider, stamp=detail.get("stamp") or "")
    else:
        logger.warning("Unhandled provider detail-type", extra={"detail_type": detail_type})


def record_handler(record: SQSRecord) -> None:
    body = json.loads(record.body)
    process_event(body.get("detail-type", ""), body.get("detail") or {})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Advance the per-tenant knowledge base one step per event."""
    return process_partial_response(
        event=event, record_handler=record_handler, processor=processor, context=context
    )

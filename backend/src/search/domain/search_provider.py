"""Search providers — externally-owned retrieval a profile can declare a channel over.

A *provider* is a retrieval service that owns its own embedding, index and ranking,
and answers a text query with ranked hits. The first and, for now, only provider is
an **Amazon Bedrock managed Knowledge Base** whose embedding model is TwelveLabs
Marengo Embed 3.0: Media Lake points it at the tenant's viewing proxies, Bedrock
ingests them, and ``Retrieve`` returns time-bounded segments.

That is a different SHAPE from the platform's own vector channels, and the difference
is why this is a provider rather than a fourth vector route:

* A vector channel's inputs are a pinned index and a query EMBEDDING that Media Lake
  computes itself, through the Models Service, with the model the index was built
  with. A provider takes the query TEXT; it embeds, retrieves, fuses and ranks inside
  the service, and none of those steps is visible or configurable from here.
* A vector channel's corpus is written by Media Lake's own pipelines, one clip at a
  time. A provider's corpus is SYNCED from S3 by the service, on its schedule, and the
  platform's only lever is "start a sync".

**One provider per tenant.** A Bedrock managed KB is an account-level resource billed
for stored vectors and for every ingestion job, and its data source already covers the
tenant's entire proxy prefix. A second KB for the same tenant would embed the same
proxies twice for the same bill and the same answers. The store enforces the
singleton with a pointer row, the same way the profile store pins the tenant default.

**Where a provider may exist is a REGION fact, not a configuration.** A managed KB with
a native multimodal model invokes the embedding model ASYNCHRONOUSLY to ingest, and
async invoke has no cross-Region inference profile — it is in-Region only. So the
provider can be enabled exactly where Marengo 3.0 is offered in-Region and the
managed-KB service also exists. :data:`SUPPORTED_REGIONS` is that intersection, copied
from ``infra/constants/_services/search.py`` because this module cannot import the CDK
constants; ``backend/tests/search/test_search_provider.py`` asserts the two copies agree.

This module is pure: no AWS imports, no I/O.

"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum

#: The only provider kind today. A string id rather than an enum member because the
#: value is surfaced in the API and stored on the row, and a new kind must be
#: addable without a migration of existing rows.
PROVIDER_BEDROCK_MANAGED_KB = "bedrock_managed_kb"

#: Regions in which a Bedrock managed KB with Marengo Embed 3.0 can be provisioned.
#: The intersection of managed-KB availability and Marengo IN-REGION availability;
#: see the module docstring for why geo inference profiles do not widen this.
SUPPORTED_REGIONS: tuple[str, ...] = ("us-east-1", "eu-west-1")

#: Bedrock's default for audio/video segmentation, and the bounds it enforces.
DEFAULT_SEGMENT_MIN_DURATION_SEC = 4
SEGMENT_DURATION_MIN_SEC = 1
SEGMENT_DURATION_MAX_SEC = 30

#: How many hits one Retrieve call may return. Bedrock's own ceiling is 100.
DEFAULT_RETRIEVE_DEPTH = 50
RETRIEVE_DEPTH_MAX = 100


class ProviderStatus(StrEnum):
    """Where a provider is in its life.

    The states are the resource's, not the request's: a provider is READY when its
    knowledge base is ACTIVE and at least one ingestion job has COMPLETED, because
    before that a Retrieve answers an empty corpus — correct, and indistinguishable
    from a broken one. ``SYNCING`` is a READY provider with a job in flight; it keeps
    answering from the last completed sync.
    """

    #: Row written, event published, worker has not yet created the knowledge base.
    PROVISIONING = "provisioning"
    #: Knowledge base and data source exist; the FIRST ingestion job is running.
    #: Not yet queryable — nothing is indexed.
    INITIAL_SYNC = "initial_sync"
    #: Queryable. The last ingestion job completed.
    READY = "ready"
    #: Queryable from the last completed sync; a newer ingestion job is in flight.
    SYNCING = "syncing"
    #: Provisioning or the initial sync failed. ``last_error`` says why. The
    #: resources that were created are still registered for teardown.
    FAILED = "failed"
    #: Deletion requested; the worker is tearing the resources down.
    DELETING = "deleting"

    @property
    def is_queryable(self) -> bool:
        return self in (ProviderStatus.READY, ProviderStatus.SYNCING)

    @property
    def is_terminal_failure(self) -> bool:
        return self is ProviderStatus.FAILED


class SegmentationMethod(StrEnum):
    """How Bedrock splits audio/video before embedding each piece.

    ``dynamic`` cuts on content boundaries with a MINIMUM duration; ``fixed`` cuts
    into equal lengths. Dynamic is the default because a shot boundary is a better
    place to end a searchable moment than an arbitrary clock tick.
    """

    DYNAMIC = "dynamic"
    FIXED = "fixed"


class KbRerankMode(StrEnum):
    """Reranking INSIDE the knowledge base, at Retrieve time.

    ``none`` is the default and the recommendation. Bedrock's managed reranker is
    not available to a KB with a custom embedding model, and the one Bedrock rerank
    model offered in us-east-1 (Cohere Rerank 3.5) is a TEXT cross-encoder: it scores
    query text against document text, and a native-multimodal chunk has none — its
    content is a video or audio segment. Media Lake's own rerank stage runs later,
    over the asset's rendered text, and already covers provider rows the same way it
    covers vector rows. ``cohere`` is offered for evaluation, off by default.
    """

    NONE = "none"
    COHERE_RERANK_3_5 = "cohere"


class SearchProviderError(ValueError):
    """A provider request that cannot be honoured, with a stable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SegmentationSettings:
    """Per-modality segmentation the KB is created with. Immutable after creation:
    Bedrock fixes the embedding configuration when the KB is made."""

    method: SegmentationMethod = SegmentationMethod.DYNAMIC
    duration_sec: int = DEFAULT_SEGMENT_MIN_DURATION_SEC

    def validate(self, *, modality: str) -> None:
        if not (SEGMENT_DURATION_MIN_SEC <= self.duration_sec <= SEGMENT_DURATION_MAX_SEC):
            raise SearchProviderError(
                "INVALID_SEGMENTATION",
                f"{modality} segment duration must be between {SEGMENT_DURATION_MIN_SEC} and "
                f"{SEGMENT_DURATION_MAX_SEC} seconds, got {self.duration_sec}",
            )


@dataclass(frozen=True)
class ProviderResources:
    """The AWS resources a provider owns, filled in by the provisioning worker.

    All optional because they are learned in order: the knowledge base first, then
    the data source, then the ingestion job. A partially filled record after a
    failure is what lets the deletion path tear down exactly what was created.
    """

    knowledge_base_id: str | None = None
    knowledge_base_arn: str | None = None
    data_source_id: str | None = None
    last_ingestion_job_id: str | None = None
    #: Bedrock's own status string for the KB (CREATING/ACTIVE/FAILED/...), copied so the
    #: detail view can show it without a live call.
    knowledge_base_status: str | None = None
    #: Bedrock's own status for the last ingestion job (STARTING/IN_PROGRESS/COMPLETE/FAILED).
    last_ingestion_status: str | None = None
    last_ingestion_started_at: str | None = None
    last_ingestion_completed_at: str | None = None
    #: Document counts from the last job's statistics, for the detail view.
    documents_indexed: int | None = None
    documents_failed: int | None = None
    #: The debounce stamp for AUTOMATIC syncs. Each new proxy in the tenant re-stamps this
    #: and arms one delayed sync request carrying the stamp; the request that arrives runs a
    #: sync only if its stamp is still current. So a connector that lands three hundred
    #: proxies over ten minutes costs one ingestion job, started once the proxies stop
    #: arriving, rather than three hundred — each an ingestion job over the whole corpus
    #: and a paid Marengo invocation per document. ``None`` means nothing is pending.
    pending_sync_stamp: str | None = None


@dataclass(frozen=True)
class SearchProvider:
    """One tenant's externally-owned retrieval lane."""

    tenant_id: str
    provider_id: str
    #: Which kind of provider. Only :data:`PROVIDER_BEDROCK_MANAGED_KB` exists.
    kind: str
    name: str
    region: str
    status: ProviderStatus = ProviderStatus.PROVISIONING
    description: str = ""
    audio_segmentation: SegmentationSettings = field(default_factory=SegmentationSettings)
    video_segmentation: SegmentationSettings = field(default_factory=SegmentationSettings)
    #: Whether image proxies (``proxy.webp``) are in the data source. Video and audio
    #: always are; images are a switch because a still library can be large and each
    #: image is a separate embedding invocation.
    include_images: bool = True
    rerank: KbRerankMode = KbRerankMode.NONE
    retrieve_depth: int = DEFAULT_RETRIEVE_DEPTH
    resources: ProviderResources = field(default_factory=ProviderResources)
    last_error: str | None = None
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    revision: int = 1

    @property
    def is_queryable(self) -> bool:
        return self.status.is_queryable and self.resources.knowledge_base_id is not None

    def validate(self) -> None:
        """Refuse a provider that could not be provisioned, before anything is written."""
        if self.kind != PROVIDER_BEDROCK_MANAGED_KB:
            raise SearchProviderError(
                "UNKNOWN_PROVIDER_KIND", f"unknown provider kind {self.kind!r}"
            )
        if not self.name.strip():
            raise SearchProviderError("INVALID_NAME", "a provider needs a name")
        require_supported_region(self.region)
        self.audio_segmentation.validate(modality="audio")
        self.video_segmentation.validate(modality="video")
        if not (1 <= self.retrieve_depth <= RETRIEVE_DEPTH_MAX):
            raise SearchProviderError(
                "INVALID_RETRIEVE_DEPTH",
                f"retrieveDepth must be between 1 and {RETRIEVE_DEPTH_MAX}",
            )

    def with_status(
        self,
        status: ProviderStatus,
        *,
        error: str | None = None,
        resources: ProviderResources | None = None,
        updated_at: str | None = None,
    ) -> SearchProvider:
        """A copy one state further along. ``error`` is cleared unless given, so a
        recovered provider does not keep displaying the failure that preceded it."""
        return replace(
            self,
            status=status,
            last_error=error,
            resources=resources if resources is not None else self.resources,
            updated_at=updated_at if updated_at is not None else self.updated_at,
            revision=self.revision + 1,
        )


def is_supported_region(region: str) -> bool:
    return region in SUPPORTED_REGIONS


def require_supported_region(region: str) -> None:
    if not is_supported_region(region):
        raise SearchProviderError(
            "UNSUPPORTED_REGION",
            f"Bedrock managed knowledge bases with Marengo Embed 3.0 are not available in "
            f"{region}; supported Regions are {', '.join(SUPPORTED_REGIONS)}",
        )


def provider_availability(region: str) -> dict:
    """What ``GET /search/capabilities`` reports so the UI can grey the option out
    with a reason rather than let a click fail."""
    supported = is_supported_region(region)
    return {
        "kind": PROVIDER_BEDROCK_MANAGED_KB,
        "available": supported,
        "region": region,
        "supportedRegions": list(SUPPORTED_REGIONS),
        "reason": None
        if supported
        else (
            "TwelveLabs Marengo Embed 3.0 is not offered in-Region here, and a managed "
            "knowledge base needs in-Region asynchronous model invocation to ingest media"
        ),
    }


def status_after_ingestion(current: ProviderStatus, ingestion_status: str | None) -> ProviderStatus:
    """Derive the provider status from Bedrock's ingestion-job status.

    A job is one of STARTING / IN_PROGRESS / COMPLETE / FAILED / STOPPING / STOPPED.
    A completed first sync makes the provider READY; a completed later sync returns
    it from SYNCING to READY; a failed FIRST sync is a failed provider (nothing was
    ever indexed), while a failed LATER sync leaves the provider READY on its last
    good index and records the error separately.
    """
    if ingestion_status is None:
        return current
    finished_ok = ingestion_status == "COMPLETE"
    failed = ingestion_status in ("FAILED", "STOPPED")
    if current is ProviderStatus.INITIAL_SYNC:
        if finished_ok:
            return ProviderStatus.READY
        if failed:
            return ProviderStatus.FAILED
        return current
    if current is ProviderStatus.SYNCING:
        if finished_ok or failed:
            return ProviderStatus.READY
        return current
    return current


#: The channel id the platform uses when it attaches a provider lane to a profile.
#: Fixed so the frontend, the seed and any auto-attach agree on which channel is "the
#: knowledge base one" without a lookup.
PROVIDER_CHANNEL_ID = "knowledge-base"

#: Provider lanes join to the ASSET projection: a segment names its asset in its key
#: and the renderable document is the asset's (see ``infra.provider_retrieval``).
PROVIDER_CHANNEL_PROJECTION = "asset"


def provider_channel_spec(
    provider_id: str, *, retrieve_depth: int = DEFAULT_RETRIEVE_DEPTH
) -> dict:
    """The wire-shape channel a profile author adds to search through a provider.

    Returned as the camelCase dict the Config authoring API accepts, not a
    ``SearchChannel``: this module is the provider's, and the profile model is a sibling
    module with its own mirror in Config. One shape for both callers.

    It is NOT added to the seeded default profile. Every channel that does not run is a
    USER-VISIBLE degradation ("these results are partial"), so a provider channel seeded
    before the tenant has a provider would stamp that warning on every semantic search
    in every tenant. The channel is offered once a provider is READY and added by the
    operator — a profile edit, not a deploy.
    """
    return {
        "channelId": PROVIDER_CHANNEL_ID,
        "projection": PROVIDER_CHANNEL_PROJECTION,
        "kind": "provider",
        "providerId": provider_id,
        "keywordFields": [],
        "namespaces": [],
        "retrieveDepth": retrieve_depth,
        # Unnarrowed: every modality the provider indexed. An author narrows by editing.
        "modalities": [],
        "representationIds": [],
    }

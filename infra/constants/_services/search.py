"""Search Service constants.

Mirrors the event detail-types the Search service emits so CDK can build EventBridge
patterns. CDK cannot import the Lambda layer, so the layer's
``shared_utilities.event_constants.EventTypes`` and this class are two copies of the same
vocabulary — the same arrangement Config and Schema already use. Tests assert they stay in
sync; a drift here silently produces a rule that matches nothing, which is invisible until a
projection goes stale.

Search emits exactly one event today. It is here rather than folded into the schema mirror
because the *source* is Search's: a rule keyed on the wrong source matches nothing, and putting
one service's source under another's namespace is how that mistake gets made.
"""

from __future__ import annotations

from constants._regions import Regions


class SearchService:
    """Search Service event vocabulary."""

    EVENT_SOURCE = "media-lake.search"

    #: Saved matches: the stored rules Search percolates new documents against.
    #:
    #: The percolator index is one per tenant, named ``saved-matches_{tenant}``. It sits outside
    #: ``search-*`` and the content-index families on purpose: the ``search`` role (the query
    #: path) holds write and manage on ``search-*``, and the Indexes reconciler owns the
    #: content families, so a name in neither keeps both out of it. The names are built by
    #: ``backend/src/search/infra/saved_match_mapping.py``; a test holds the two in sync.
    SAVED_MATCH_INDEX_PATTERN = "saved-matches_*"
    #: Registers one saved match in the percolator index from the table stream.
    FGAC_CATEGORY_SAVED_MATCH_REGISTER = "search-saved-match-register"
    #: Rebuilds a tenant's saved matches against the current mapping on a reconcile.
    FGAC_CATEGORY_SAVED_MATCH_REREGISTER = "search-saved-match-reregister"
    #: Backfills a saved match: scans the tenant's content read aliases with the compiled rule.
    #: Read only, on the content indexes and not on the percolator index.
    FGAC_CATEGORY_SAVED_MATCH_BACKFILL = "search-saved-match-backfill"
    #: Erases a deleted tenant's saved matches: deletes its ``saved-matches_{tenant}`` index
    #: (``indices:admin/delete``, which ``create_index``, ``write`` and ``read`` do not carry)
    #: and nothing else in OpenSearch.
    FGAC_CATEGORY_SAVED_MATCH_ERASURE = "search-saved-match-erasure"
    #: The erasure worker's name: its function name, queue name and metric ``service``.
    SAVED_MATCH_ERASURE_NAME = "erase-saved-matches"
    FGAC_CATEGORIES_SAVED_MATCH = (
        FGAC_CATEGORY_SAVED_MATCH_REGISTER,
        FGAC_CATEGORY_SAVED_MATCH_REREGISTER,
    )
    #: Deliveries of a backfill message before its job is failed and the message dead-lettered.
    #: ``backend/src/search/workers/backfill_saved_match/handler.py::MAX_ATTEMPTS`` is the same
    #: number; a test holds the two equal.
    SAVED_MATCH_BACKFILL_MAX_ATTEMPTS = 5
    #: Default saved matches per tenant (design: 500). Deployment setting; a tenant's own
    #: limit is a row of the saved-matches table (``set_tenant_limit``) and wins over it.
    SAVED_MATCH_DEFAULT_TENANT_LIMIT = 500

    #: The match worker: reads a changed document, percolates it, emits hits and misses. Its
    #: function name is also its metric ``service`` dimension and its queue name.
    SAVED_MATCH_EVALUATOR_NAME = "evaluate-saved-matches"
    #: Reads the percolator index and the assets and entities read aliases; writes nothing to
    #: OpenSearch.
    FGAC_CATEGORY_SAVED_MATCH_EVALUATE = "search-saved-match-evaluate"
    #: Upper bound on concurrent evaluator invocations across all tenants. One percolation
    #: costs every saved match of its tenant, so this is what keeps a burst of document
    #: writes (a bulk import, a mapping backfill) from saturating the domain. A queue per
    #: tenant would isolate tenants from each other; this bounds their sum.
    SAVED_MATCH_EVALUATOR_MAX_CONCURRENCY = 10
    #: The event sources that announce documents (Assets and Entities).
    DOCUMENT_EVENT_SOURCES = ("media-lake.assets", "media-lake.entities")
    #: Alarm when the 99th percentile of event time to evaluation stays above this.
    SAVED_MATCH_LAG_ALARM_SECONDS = 120
    #: Namespace of the evaluator's custom metrics (Powertools default for every worker).
    METRIC_NAMESPACE = "MediaLake"

    class EventTypes:
        """Search Service event detail-types (PascalCase)."""

        #: A binding revision became active (``derive_bindings``). Consumed by CONFIG, which
        #: keeps its own copy for the authoring picker and the publish gate's capability
        #: ceiling.
        PROJECTION_REVISION_ACTIVATED = "ProjectionRevisionActivated"
        #: An operator added a Bedrock knowledge-base search provider; the provisioning
        #: worker (same domain) creates the per-tenant KB, its data source and the first
        #: ingestion job. An event rather than a call from the API handler because
        #: CreateKnowledgeBase takes minutes to reach ACTIVE, which does not fit the
        #: API Gateway envelope.
        SEARCH_PROVIDER_REQUESTED = "SearchProviderRequested"
        #: An operator removed a provider; the worker deletes the data source, then the
        #: KB, and deregisters both from the runtime registry.
        SEARCH_PROVIDER_DELETION_REQUESTED = "SearchProviderDeletionRequested"
        #: An operator asked for a re-sync; the worker starts an ingestion job.
        SEARCH_PROVIDER_SYNC_REQUESTED = "SearchProviderSyncRequested"
        #: The worker's own debounced follow-up to a new proxy; see the provisioning worker.
        SEARCH_PROVIDER_AUTO_SYNC_DUE = "SearchProviderAutoSyncDue"
        #: A document newly satisfies a saved match, or no longer does (the match worker).
        #: Consumed by Collections.
        SAVED_MATCH_HIT = "SavedMatchHit"
        SAVED_MATCH_MISS = "SavedMatchMiss"
        #: A saved match whose stored rule no longer validates. Consumed by Collections.
        SAVED_MATCH_FAILED = "SavedMatchFailed"
        #: What the match worker consumes (emitted by Assets and Entities, and by the
        #: Indexes mapping backfill under their sources).
        DOCUMENT_INDEXED = "DocumentIndexed"
        DOCUMENT_DELETED = "DocumentDeleted"

    class BedrockKnowledgeBase:
        """Vocabulary for the per-tenant Bedrock managed Knowledge Base provider.

        One knowledge base per tenant, created AT RUNTIME by the Search Service when an
        operator adds the ``bedrock_managed_kb`` search provider. CDK owns only what every
        tenant's KB shares: the supplemental storage bucket the service writes into while
        it processes media, and the single service role every KB assumes.

        The embedding model is TwelveLabs Marengo Embed 3.0, and that choice fixes the
        Regions: a managed KB with a custom multimodal model needs ASYNCHRONOUS model
        invocation for ingestion, and async invoke is in-Region only — geo inference
        profiles cover synchronous query-time embedding but not the ingestion side. So
        the supported set is the intersection of "managed KB available" and "Marengo 3.0
        offered in-Region", not either list on its own.
        """

        #: The provider id surfaced in the API and stored on the provider row.
        PROVIDER_ID = "bedrock_managed_kb"

        #: Bedrock model id for TwelveLabs Marengo Embed 3.0.
        EMBEDDING_MODEL_ID = "twelvelabs.marengo-embed-3-0-v1:0"

        #: Regions in which the provider may be enabled. Everywhere else the API refuses
        #: creation and the UI renders the option disabled. See the class docstring for
        #: why this is narrower than either underlying availability list.
        SUPPORTED_REGIONS: tuple[str, ...] = Regions.FEATURES["search.bedrock_knowledge_base"]

        #: Default audio/video segmentation the KB is created with (Bedrock's own default).
        #: Dynamic segmentation splits on content boundaries with this minimum duration.
        DEFAULT_SEGMENT_MIN_DURATION_SEC = 4
        SEGMENT_DURATION_MIN_SEC = 1
        SEGMENT_DURATION_MAX_SEC = 30

        #: Logical name of the supplemental storage bucket. Bedrock writes an ``aws/``
        #: prefix here while ingesting; it must NOT be the data-source bucket.
        SUPPLEMENTAL_BUCKET = "search-kb-supplemental"
        #: Logical name of the bucket the worker mirrors proxies into for the knowledge
        #: base to read. A SEPARATE bucket from the supplemental one: Bedrock refuses a
        #: data source in the same bucket as its supplemental storage ("Use separate S3
        #: buckets to avoid re-ingesting processed media" — observed live).
        SOURCE_BUCKET = "search-kb-source"
        #: Where Bedrock keeps a knowledge base's processed content and transient data
        #: inside the supplemental bucket. Purged when the tenant's provider is deleted.
        SUPPLEMENTAL_KB_PREFIX = "aws/bedrock/knowledge_bases/"
        #: Where the worker MIRRORS a tenant's viewing proxies for the knowledge base to
        #: read (``kb-source/{tenant}/…``). The managed S3 connector filters by prefix
        #: only, so a prefix that holds nothing but proxies is the file-type filter.
        KB_SOURCE_PREFIX = "kb-source/"

        #: Logical name of the shared KB service role (one per deployment).
        SERVICE_ROLE = "search-kb-service-role"

        #: The proxy filenames the worker mirrors for the knowledge base. Thumbnail
        #: ladder tiers, sprites, frames and sidecars are never mirrored, which is what
        #: keeps them out of the index — the connector's own pattern filters did not.
        PROXY_FILENAMES: tuple[str, ...] = ("proxy.mp4", "proxy.mp3", "proxy.webp")

        @staticmethod
        def embedding_model_arn(region: str, partition: str = "aws") -> str:
            """Foundation-model ARN for Marengo in ``region``."""
            return (
                f"arn:{partition}:bedrock:{region}::foundation-model/"
                f"{SearchService.BedrockKnowledgeBase.EMBEDDING_MODEL_ID}"
            )

        @staticmethod
        def tenant_inclusion_prefix(tenant_id: str) -> str:
            """The Derived-bucket prefix a tenant's KB may read. Tenant-first by layout."""
            return f"tenant/{tenant_id}/"

        @staticmethod
        def knowledge_base_name(
            resource_prefix: str, environment: str, tenant_id: str, provider_id: str
        ) -> str:
            """Physical KB name: prefixed so the cleanup backstop recognises it, tenant- AND
            provider-suffixed because KB names are unique per account and deletion is
            asynchronous — a replacement added while the old KB is still DELETING would
            otherwise collide on the name."""
            return f"{resource_prefix}-{environment}-kb-{tenant_id}-{provider_id}"[:100]

        class SSMPaths:
            """SSM paths the Search stack publishes for the KB plane."""

            @staticmethod
            def service_role_arn(resource_prefix: str, environment: str) -> str:
                return f"/{resource_prefix}/{environment}/search/kb-service-role-arn"

            @staticmethod
            def supplemental_bucket_name(resource_prefix: str, environment: str) -> str:
                return f"/{resource_prefix}/{environment}/search/kb-supplemental-bucket-name"

            @staticmethod
            def source_bucket_name(resource_prefix: str, environment: str) -> str:
                return f"/{resource_prefix}/{environment}/search/kb-source-bucket-name"

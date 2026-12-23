"""DataPlaneStack — EventBridge, OpenSearchPlatform, S3VectorStore, Neptune graph, and MediaConvert infra.

This stack owns only the shared event bus, the OpenSearch domain with FGAC,
the S3 Vector Bucket for embedding storage, the Neptune Serverless graph
cluster with its sync pipeline, and MediaConvert infrastructure (execution role, queue,
endpoint discovery).
DynamoDB tables and SQS queues belong to their respective domain service stacks.
"""

import os
from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_ssm as ssm

from constants import (
    CollectionsService,
    EventsV2,
    IdentityFeatures,
    NeptuneClusterSizing,
    NeptuneGraph,
    NeptuneServerlessProfiles,
    PlatformConsole,
    PlatformObservability,
    ReviewService,
    SSMPaths,
)
from constants import ContentIndex as ContentIndexConst
from constants import OpenSearch as OsConst
from constants import SearchService as SearchSvcConst
from constants import Vectors as VectorsConst
from constructs._cdk import Construct
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.core.domain_tags import DomainTagAspect
from constructs.data.cold_tier_bucket import (
    ColdTierBucket,
    ColdTierBucketProps,
)
from constructs.data.derived_bucket import (
    DerivedBucket,
    DerivedBucketProps,
)
from constructs.data.display_bucket import (
    DisplayBucket,
    DisplayBucketProps,
)
from constructs.data.downloads_bucket import (
    DownloadsBucket,
    DownloadsBucketProps,
)
from constructs.data.eventsv2 import (
    APP_BUS_V2_ID,
    AppEventBusV2,
    AppEventBusV2Props,
    add_aws_event_sources,
)
from constructs.data.infrastructure_bucket import (
    InfrastructureBucketConstruct,
    InfrastructureBucketProps,
)
from constructs.data.neptune import (
    NeptuneGraphPlatform,
    NeptuneGraphPlatformProps,
)
from constructs.data.platform_dlq_events_table import (
    PlatformDlqEventsTable,
    PlatformDlqEventsTableProps,
)
from constructs.data.platform_health_snapshot_table import (
    PlatformHealthSnapshotTable,
    PlatformHealthSnapshotTableProps,
)
from constructs.data.playback_journal_bucket import (
    PlaybackJournalBucket,
    PlaybackJournalBucketProps,
)
from constructs.data.reports_bucket import ReportsBucket, ReportsBucketProps
from constructs.data.runtime_data_bucket import (
    RuntimeDataBucket,
    RuntimeDataBucketProps,
)
from constructs.data.s3_vector_store import S3VectorStore, S3VectorStoreProps
from constructs.data.search_kb_supplemental_bucket import (
    SearchKbSourceBucket,
    SearchKbSupplementalBucket,
    SearchKbSupplementalBucketProps,
)
from constructs.data.search_platform import (
    OpenSearchCategory,
    OpenSearchPlatform,
    OpenSearchPlatformProps,
)
from constructs.data.tables import (
    DynamoDBTable,
    DynamoDBTableProps,
    EncryptionType,
    GSIConfig,
    ProjectionType,
)
from constructs.data.uploads_bucket import (
    UploadsBucket,
    UploadsBucketProps,
)
from constructs.domain.dlq_escalator import DlqEscalator, DlqEscalatorProps
from constructs.domain.mediaconvert_infra import (
    MediaConvertInfra,
    MediaConvertInfraProps,
)
from stacks.core_stack import CoreStack


def vector_fgac_category() -> OpenSearchCategory:
    """The vector index plane's FGAC identity, with its k-NN indexes attached.

    A module-level factory rather than an inline literal so it is testable:
    ``DataPlaneStack`` cannot be synthesized in the unit suite (it needs assets
    that suite does not resolve — its own test module is quarantined for that
    reason), so an inline category would have no coverage at all. Same pattern
    and same reason as :func:`playback_fgac_categories`.

    Its own identity rather than an extension of ``search``, for the reason
    ``search-mapping`` is also separate: creating a k-NN index and reading its
    ``_meta`` needs ``create_index`` + ``manage``, and the role that serves every
    search query must not carry the ability to bring an index into being or alter
    one. ``search`` gets read-only on ``vec-osm-*-read`` instead.

    The indexes ride on the category so the plane declares its FGAC access and its
    mappings in one place. Each is created at its revision name
    (``vec-osm-0001-r001``) with BOTH aliases attached at creation, because every
    geometry setting in the body — ``index.knn``, the ``knn_vector`` dimension,
    ``space_type``, engine, HNSW parameters — is **creation-time-only** in
    OpenSearch. ``put_mapping`` convergence, the mechanism every other index in
    this repo heals with, physically cannot change any of them. A geometry change
    mints a new revision and repoints the aliases; it never converges in place.
    """
    return OpenSearchCategory(
        name=VectorsConst.CATEGORY_VECTORS,
        index_patterns=[VectorsConst.OPENSEARCH_INDEX_PATTERN],
        allowed_actions=VectorsConst.ALLOWED_ACTIONS,
        indices=list(VectorsConst.OPENSEARCH_INDICES),
    )


def collections_fgac_categories() -> list[OpenSearchCategory]:
    """One FGAC identity per Collections function that touches OpenSearch.

    IAM and FGAC grants attach to a role, so while every Collections Lambda ran as
    the single ``collections`` role, a grant added for one function reached all of
    them. Each category here becomes one role, imported by exactly one function in
    ``CollectionsServiceStack`` (design: Infrastructure). The relay and the lifecycle
    consumer have no category: they never touch OpenSearch.

    No category reaches another domain's index. The old role's read of the tenants'
    asset read aliases went with the rule evaluator: Search owns that match now.

    The indexer owns the schema: both composable templates are registered before any
    index is created, and both indexes are created with the explicit mapping. The
    mappings are strict, so a field they do not declare fails its bulk item.
    """
    coll_index = OsConst.INDEX_COLLECTIONS
    items_index = OsConst.INDEX_COLLECTION_ITEMS
    coll_pattern = OsConst.COLLECTIONS_INDEX_PATTERN
    items_pattern = OsConst.COLLECTION_ITEMS_INDEX_PATTERN
    both = [coll_pattern, items_pattern]
    return [
        # Table stream to both indexes: write and read, never index creation.
        OpenSearchCategory(
            name=CollectionsService.FGAC_CATEGORY_INDEXER,
            index_patterns=both,
            allowed_actions=["write", "read"],
            index_templates=[
                {
                    "name": OsConst.COLLECTIONS_INDEX_TEMPLATE,
                    "body": OsConst.COLLECTIONS_TEMPLATE_BODY,
                },
                {
                    "name": OsConst.COLLECTION_ITEMS_INDEX_TEMPLATE,
                    "body": OsConst.COLLECTION_ITEMS_TEMPLATE_BODY,
                },
            ],
            indices=[
                {
                    "name": coll_index,
                    "body": {
                        "settings": OsConst.COLLECTIONS_INDEX_SETTINGS,
                        "mappings": OsConst.COLLECTIONS_MAPPING,
                    },
                },
                {
                    "name": items_index,
                    "body": {
                        "settings": OsConst.COLLECTIONS_INDEX_SETTINGS,
                        "mappings": OsConst.COLLECTION_ITEMS_MAPPING,
                    },
                },
            ],
        ),
        # The API reads both indexes (list, items, counts) and writes neither.
        OpenSearchCategory(
            name=CollectionsService.FGAC_CATEGORY_API,
            index_patterns=both,
            allowed_actions=["read"],
        ),
        # The path rewrite worker reads the collections index (descendants of the moved
        # collection) and updates item documents' ``path`` with ``update_by_query``.
        OpenSearchCategory(
            name=CollectionsService.FGAC_CATEGORY_PATH_REWRITE,
            index_patterns=[items_pattern],
            allowed_actions=["write", "read"],
            read_only_index_patterns=[coll_pattern],
        ),
        # The saved-match consumer reads the items index to place a new item last.
        OpenSearchCategory(
            name=CollectionsService.FGAC_CATEGORY_SAVED_MATCH,
            index_patterns=[items_pattern],
            allowed_actions=["read"],
        ),
        # The purge worker and the erasure sweeper delete documents from both indexes.
        OpenSearchCategory(
            name=CollectionsService.FGAC_CATEGORY_PURGE,
            index_patterns=both,
            allowed_actions=["write", "read"],
        ),
        OpenSearchCategory(
            name=CollectionsService.FGAC_CATEGORY_ERASURE,
            index_patterns=both,
            allowed_actions=["write", "read"],
        ),
    ]


def search_saved_match_fgac_categories() -> list[OpenSearchCategory]:
    """One FGAC identity per Search worker that writes the saved-match percolator index.

    The percolator index (``saved-matches_{tenant}``) is Search's own and sits in neither the
    ``search-*`` pattern the query path holds nor a content-index family, so these two roles are
    the only identities that reach it. Both create it on first use and write and read it; neither
    deletes an index, and neither reaches a content index or any other domain's.

    The registrar (table stream) and the re-registrar (content-index reconcile) are separate
    functions with separate roles, so a grant added for one never reaches the other.
    """
    pattern = SearchSvcConst.SAVED_MATCH_INDEX_PATTERN
    return [
        OpenSearchCategory(
            name=name,
            index_patterns=[pattern],
            allowed_actions=["create_index", "write", "read"],
        )
        for name in SearchSvcConst.FGAC_CATEGORIES_SAVED_MATCH
    ]


def search_saved_match_evaluator_fgac_category() -> OpenSearchCategory:
    """The match worker's identity: percolate against saved matches, read documents.

    It reads the tenant's percolator index (``saved-matches_*``) and the assets and entities
    **read aliases** (``assets_*_read``, ``entities_*_read``), nothing else: no write, no
    index creation, no segments and no vectors. Search is the one domain allowed to read the
    content indexes directly, and the read aliases are all the query path gets as well.
    """
    return OpenSearchCategory(
        name=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_EVALUATE,
        index_patterns=[SearchSvcConst.SAVED_MATCH_INDEX_PATTERN],
        allowed_actions=["read"],
        read_only_index_patterns=[
            ContentIndexConst.read_alias_pattern("assets_"),
            ContentIndexConst.read_alias_pattern("entities_"),
        ],
    )


def search_saved_match_backfill_fgac_categories() -> list[OpenSearchCategory]:
    """The FGAC identity of Search's backfill worker: it only reads content read aliases.

    A backfill runs a saved match's compiled rule against the tenant's assets or entities
    index, under a point-in-time view. It reads the read aliases, never a write alias or a
    physical index, never the percolator index and never another domain's. It writes no index.
    """
    patterns = [
        pattern
        for family in (ContentIndexConst.FAMILY_ASSETS, ContentIndexConst.FAMILY_ENTITIES)
        for pattern in ContentIndexConst.family_read_alias_patterns(family)
    ]
    return [
        OpenSearchCategory(
            name=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_BACKFILL,
            index_patterns=patterns,
            allowed_actions=["read"],
        )
    ]


def search_saved_match_erasure_fgac_category() -> OpenSearchCategory:
    """The FGAC identity of Search's tenant-erasure worker: it deletes percolator indexes.

    ``indices:admin/delete`` on ``saved-matches_*`` and nothing else: no read, no write, no index
    creation and no existence probe (a ``HEAD`` carries ``indices:admin/exists``, which is not
    granted, so the worker deletes by name and treats 404 as done). The explicit action is used
    instead of ``manage`` because ``manage`` carries every ``indices:admin/*`` action. The
    ``create_index`` group does not carry delete.
    """
    return OpenSearchCategory(
        name=SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_ERASURE,
        index_patterns=[SearchSvcConst.SAVED_MATCH_INDEX_PATTERN],
        allowed_actions=["indices:admin/delete"],
    )


def playback_fgac_categories() -> list[OpenSearchCategory]:
    """One FGAC identity per Playback worker, plus the execution archiver.

    IAM grants attach to a Lambda's ROLE, not to the Lambda. While all seven
    Lambdas in PipelinesServiceStack shared the single ``pipelines`` category
    role, ``journal_bucket.grant_write(writer)`` and ``grant_read(replay)``
    landed on that shared role — handing journal read AND write to the
    pipelines indexer, the execution-stream dispatcher, and the public API
    Lambda. The journal is the authoritative event archive and the source the rebuild tools replay from.

    The execution archiver is here for the same reason, found later: it takes
    ``grant_writer`` on the executions Iceberg table (s3tables PutTableData /
    UpdateTableMetadataLocation, glue UpdateTable) and ``grant_write_data`` on
    the executions DynamoDB table. ``ColdTierTable.grant_writer`` is documented
    as confining one writer to one namespace, and that guarantee does not hold
    when the grantee is a shared role.

    These carry NO index templates, indices, or ISM policies: the ``pipelines``
    category owns the Playback schemas and provisions them exactly once. What
    they add is a separate identity per worker, so S3 and KMS grants can be
    scoped to the one function that needs them.

    Each pattern/action set is derived from the calls the handler actually
    makes, not copied from the shared category. Returned as data so the
    least-privilege claims are testable without synthesizing the stack.
    """
    return [
        OpenSearchCategory(
            name=OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER,
            # playback_event_writer: create-only bulk to the event stream write
            # alias, via project_events_create_only. Never touches
            # state. Holds journal WRITE — the only identity that does.
            index_patterns=[OsConst.PLAYBACK_EVENTS_PATTERN],
            allowed_actions=["create_index", "write", "read"],
        ),
        OpenSearchCategory(
            name=OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY,
            # playback_journal_replay: the same create-only projection
            # as the writer, into the live write alias or a versioned rebuild
            # index. Holds journal READ — the only identity that does.
            index_patterns=[OsConst.PLAYBACK_EVENTS_PATTERN],
            allowed_actions=["create_index", "write", "read"],
        ),
        OpenSearchCategory(
            name=OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD,
            # playback_state_rebuild: provisions the next concrete state
            # index, writes projected docs, then indices.get_alias +
            # indices.update_aliases for the atomic cutover — which is why this
            # is the one identity with "manage" (indices:admin/*). Reads its
            # source rows from DynamoDB, not from the journal.
            index_patterns=[OsConst.PLAYBACK_STATE_PATTERN],
            allowed_actions=["manage", "create_index", "write", "read"],
        ),
        OpenSearchCategory(
            name=OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE,
            # playback_coverage_reconciler: searches the event stream,
            # then get/update on the state document's playback object. No index
            # creation and no alias administration, so neither is granted.
            index_patterns=[
                OsConst.PLAYBACK_EVENTS_PATTERN,
                OsConst.PLAYBACK_STATE_PATTERN,
            ],
            allowed_actions=["write", "read"],
        ),
        OpenSearchCategory(
            name=OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER,
            # execution_archiver step 4: a single 404-tolerant delete of the
            # state document, by execution id, after the cold MERGE is
            # confirmed. It reads its source row from the DynamoDB stream, not
            # from OpenSearch, and creates no index — so neither "read" nor
            # "create_index" is granted. ("write" is the FGAC action group that
            # carries indices:data/write/delete.)
            index_patterns=[OsConst.PLAYBACK_STATE_PATTERN],
            allowed_actions=["write"],
        ),
    ]


@dataclass
class DataPlaneStackProps:
    environment: str
    resource_prefix: str
    core: CoreStack
    #: Warm-tier lifecycle for cost facts, from the ``cost_retention`` config.
    #: The warm index is a searchable PROJECTION of the Iceberg record, so
    #: deleting it loses no cost history — which is what makes a bounded
    #: window safe here.
    #: Days a working artifact survives, from
    #: ``infrastructure.s3.working_artifact_expiration_days``. Shared with the
    #: models async-output bucket so generated media and pipeline data agree.
    working_artifact_expiration_days: int | None = None
    #: ``webhooks.delivery_retention_days`` while the Webhooks service is on, else ``None``.
    #: Drives the ``webhooks/`` expiry rule on the runtime-data bucket.
    webhook_retention_days: int | None = None
    #: Asset-download zip lifecycle, from the ``downloads`` deploy-config block.
    downloads_zip_retention_days: int = 5
    downloads_zip_transitions: tuple[tuple[str, int], ...] = ()
    downloads_abort_incomplete_multipart_days: int = 1
    #: Elemental Inference feeds the MediaConvert pipeline queue runs at once, from the
    #: ``mediaconvert`` deploy-config block. Default 2 = the account quota's default.
    mediaconvert_max_concurrent_feeds: int = 2
    #: ``reframe.enabled``. False: no MediaConvert pipeline queue (jobs use Default)
    #: and no Elemental Inference permissions on the MediaConvert role.
    reframe_enabled: bool = True
    cost_warm_hot_days: int = 30
    cost_warm_total_days: int = 90
    #: ISM windows for the model-invocations fast tier. Separate from the cost
    #: windows above because the two answer different questions: cost aggregates are
    #: worth keeping searchable for as long as a chargeback cycle, while an
    #: invocation list is a live operational view whose long tail lives in Iceberg.
    invocations_warm_hot_days: int = 30
    invocations_warm_total_days: int = 90
    #: Search-telemetry retention, from ``search_telemetry`` in
    #: deploy-config.yaml. Defaults mirror ``OsConst.SEARCH_TELEMETRY_DEFAULT_*`` so a caller
    #: with no config gets the shipped policy rather than an unbounded stream.
    #:
    #: Configurable because the default treats the stream as a quality-MEASUREMENT window, and
    #: fine-tuning a ranking model on implicit judgements wants a much longer, denser history.
    search_telemetry_hot_days: int = OsConst.SEARCH_TELEMETRY_DEFAULT_HOT_DAYS
    search_telemetry_total_days: int = OsConst.SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS
    #: Searchable audit retention, from ``audit`` in deploy-config.yaml.
    audit_index_hot_days: int = OsConst.ACTIVITY_EVENTS_DEFAULT_HOT_DAYS
    audit_index_retention_days: int = OsConst.ACTIVITY_EVENTS_DEFAULT_TOTAL_DAYS
    #: Ensure the account-level ``s3tablescatalog`` Glue catalog exists (see
    #: ``ColdTierBucketProps``). ON by default: the resource behind it is now an
    #: idempotent custom resource that adopts an existing catalog, so a second
    #: environment in the same account no longer fails the deploy. Athena cannot
    #: read the cold tier at all until it is registered.
    register_cold_tier_glue_catalog: bool = True
    data_node_count: int = 1
    data_node_type: str = "t3.medium.search"
    master_node_count: int = 0
    master_node_type: str | None = None
    volume_size_gb: int = 100
    availability_zone_count: int = 1
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Neptune Serverless sizing, resolved from the environment's ``neptune`` block
    #: in deploy-config.yaml (``config.neptune.resolve()``). Defaults to the ``dev``
    #: profile so a caller with no config gets the cheapest working cluster.
    neptune_sizing: NeptuneClusterSizing = NeptuneServerlessProfiles.BY_NAME[
        NeptuneServerlessProfiles.DEFAULT
    ]
    neptune_engine_version: str | None = None


class DataPlaneStack(Stack):
    """Data-plane resources: EventBridge bus and OpenSearchPlatform."""

    def __init__(
        self, scope: Construct, construct_id: str, *, props: DataPlaneStackProps, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # ── EventBridge ──────────────────────────────────────────────
        self.event_bus = events.EventBus(
            self,
            "AppBus",
            event_bus_name=f"{props.resource_prefix}-{props.environment}-events",
        )

        # ── EventsV2 bus ─────────────────────────────────────────────
        # Where the Region offers it, producers publish here and a bridge forwards
        # every event to the classic bus above (added once the DLQ escalator exists,
        # below). Created before any LambdaFactory in this stack: every factory
        # function gets this bus's ARN as EVENT_BUS_ARN. See
        # constructs/data/eventsv2.py and the EventsV2 FIFO event fabric design.
        self.app_bus_v2: AppEventBusV2 | None = None
        if EventsV2.supported(self.region):
            self.app_bus_v2 = AppEventBusV2(
                self,
                APP_BUS_V2_ID,
                props=AppEventBusV2Props(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                ),
            )

        # ── OpenSearchPlatform ───────────────────────────────────────────
        self.search_platform = OpenSearchPlatform(
            self,
            "OpenSearchPlatform",
            props=OpenSearchPlatformProps(
                vpc=props.core.vpc,
                opensearch_sg=props.core.opensearch_sg,
                lambda_sg=props.core.lambda_sg,
                kms_key=props.core.kms_key,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                data_node_count=props.data_node_count,
                data_node_type=props.data_node_type,
                master_node_count=props.master_node_count,
                master_node_type=props.master_node_type,
                volume_size_gb=props.volume_size_gb,
                availability_zone_count=props.availability_zone_count,
                removal_policy=props.removal_policy,
                search_telemetry_hot_days=props.search_telemetry_hot_days,
                search_telemetry_total_days=props.search_telemetry_total_days,
                audit_index_hot_days=props.audit_index_hot_days,
                audit_index_retention_days=props.audit_index_retention_days,
            ),
        )
        DomainTagAspect.tag(self.search_platform, "search")

        # ── Cold Tier Table Bucket ────────────────────────────────────
        # S3 Tables bucket holding every domain's Iceberg namespace — the last
        # tier in hot(DynamoDB) → warm(OpenSearch) → cold(S3 Tables) →
        # conformed(Athena views). Owned here because a table bucket is a
        # stateful, account-quota-limited container (infra rule 7); each domain
        # still creates and owns its own namespace inside it, scoped by IAM.
        self._cold_tier_bucket = ColdTierBucket(
            self,
            "ColdTierBucket",
            props=ColdTierBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                register_glue_catalog=props.register_cold_tier_glue_catalog,
                removal_policy=props.removal_policy,
            ),
        )

        # ── Reports bucket ────────────────────────────────────────────
        # Regenerable output, one top-level prefix per producer: Athena query
        # results for every cold-tier workgroup, the cost-analytics workgroup and
        # the conformed workgroup, and connector sync manifests and reports. Domain
        # stacks resolve it by its deterministic name (``Reports.bucket_name``) and
        # are granted a single prefix each, never the bucket.
        self._reports_bucket = ReportsBucket(
            self,
            "ReportsBucket",
            props=ReportsBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # ── S3 Vector Store ───────────────────────────────────────────
        self._s3_vector_store = S3VectorStore(
            self,
            "S3VectorStore",
            props=S3VectorStoreProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                # The voice registry's cluster index: route-less, so it
                # is not a vector-plane declaration and is passed explicitly.
                extra_indices=(IdentityFeatures.VOICE_CLUSTER_INDEX_SPEC,),
            ),
        )

        # ── Runtime Data Bucket ───────────────────────────────────────
        # Everything services write while they run: per-execution pipeline payloads,
        # agent runs (agent-runs/), model output (models/) and webhook bodies
        # (webhooks/). Tenant-isolated via IAM principal-tag conditions on the bucket
        # policy; each domain's role holds a grant on its own prefix only.
        self._runtime_data_bucket = RuntimeDataBucket(
            self,
            "RuntimeDataBucket",
            props=RuntimeDataBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                kms_key=props.core.kms_key,
                removal_policy=props.removal_policy,
                expiration_days=props.working_artifact_expiration_days,
                webhook_retention_days=props.webhook_retention_days,
                prompt_payload_retention_days=props.invocations_warm_total_days,
            ),
        )

        # ── Uploads (intake) Bucket ───────────────────────────────────
        #
        # The one managed intake bucket: UI uploads, saved and generated media,
        # and agent scratch files. A connector watches it, so an object landing
        # under shared/ or user/ is registered and the default pipelines run, and
        # that object is the asset's original, kept permanently. Versioned because
        # an object arrives pre-registration. Only scratch/ expires; see the construct.
        self._uploads_bucket = UploadsBucket(
            self,
            "UploadsBucket",
            props=UploadsBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                kms_key=props.core.kms_key,
                removal_policy=props.removal_policy,
            ),
        )

        # ── Playback Journal Bucket ───────────────────────────────────
        # Journal-first Playback event archive —
        # dedicated bucket with an INDEPENDENT lifecycle (no expiry), because
        # the runtime-data bucket's 90-day object expiry would silently eat
        # the authoritative archive.
        self._playback_journal_bucket = PlaybackJournalBucket(
            self,
            "PlaybackJournalBucket",
            props=PlaybackJournalBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                kms_key=props.core.kms_key,
                # Deliberately does NOT inherit the stack-wide removal_policy.
                # The other buckets in this stack hold regenerable data, so a
                # stack-wide DESTROY is right for them; the journal is the
                # authoritative archive, and the construct resolves its own
                # policy by environment (RETAIN in prod, DESTROY elsewhere).
                # Pass an explicit policy on the construct to override.
            ),
        )

        # ── Derived Media Bucket ──────────────────────────────────────
        # Managed home for derived Representations (viewing-proxy MP4s,
        # thumbnails, sprites). Reads are served via the CloudFront media
        # plane (OAC + signed cookie/URL); writes are tenant-isolated
        # (write-scoped). Publishes /{prefix}/{env}/media/derived-*.
        # TEMP/test-only: an extra exempt writer ARN (e.g. an admin user) for
        # seeding a real proxy into Derived to verify the delivery plane. Secure
        # by default — unset env → no exemption; a normal deploy reverts it.
        _derived_test_writer = os.environ.get("DERIVED_TEST_WRITER_ARN", "").strip()
        self._derived_bucket = DerivedBucket(
            self,
            "DerivedBucket",
            props=DerivedBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                extra_writer_role_arn_patterns=(
                    (_derived_test_writer,) if _derived_test_writer else ()
                ),
            ),
        )
        # Allow the CloudFront media plane (UserInterfaceStack) to read the
        # Derived bucket via OAC, scoped to CloudFront distributions in THIS
        # account (AWS:SourceArn, ArnLike on .../distribution/*).
        #
        # We intentionally do NOT pin the exact distribution id. The distribution
        # (and its /{prefix}/{env}/cloudfront-distribution-id SSM parameter) is
        # created by UserInterfaceStack, which deploys AFTER this stack and depends
        # on it transitively. Reading that parameter at deploy time would fail on a
        # brand-new account ("Unable to fetch parameters [...] from parameter
        # store") and the ordering can't be inverted without a stack dependency
        # cycle. Account-scoping breaks the bootstrap cycle; the grant is still
        # restricted to the cloudfront.amazonaws.com principal, and reads remain
        # gated by the tenant-scoped signed cookie/URL at the edge.
        self._derived_bucket.grant_cloudfront_oac_read(
            f"arn:aws:cloudfront::{self.account}:distribution/*"
        )

        # ── Display Bucket ────────────────────────────────────────────
        # Managed home for curated PRESENTATION ART (entity key art, collection
        # cover art). Deliberately separate from Derived: a display object is
        # never registered as an Asset/Representation/Location, so it can never
        # appear in asset search or collection membership — that exclusion is
        # structural rather than a filter someone has to remember to apply.
        # Reads are served at /media/display/* by the same CloudFront media plane
        # (the tenant cookie already wildcards the kind segment); writes are
        # tenant-isolated by the same policy as Derived.
        # Publishes /{prefix}/{env}/media/display-*.
        self._display_bucket = DisplayBucket(
            self,
            "DisplayBucket",
            props=DisplayBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )
        # Same account-scoped OAC grant, and for the same bootstrap reason as
        # Derived above: the distribution is created later by UserInterfaceStack.
        self._display_bucket.grant_cloudfront_oac_read(
            f"arn:aws:cloudfront::{self.account}:distribution/*"
        )

        # ── Downloads Bucket ──────────────────────────────────────────
        # Download zips (tenants/) and job scratch (work/), each with its own
        # expiry; see constructs/data/downloads_bucket.py. The Asset Service imports
        # it by its deterministic name. Publishes /{prefix}/{env}/assets/downloads-*.
        self._downloads_bucket = DownloadsBucket(
            self,
            "DownloadsBucket",
            props=DownloadsBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                zip_retention_days=props.downloads_zip_retention_days,
                zip_transitions=props.downloads_zip_transitions,
                abort_incomplete_multipart_days=props.downloads_abort_incomplete_multipart_days,
            ),
        )

        # ── Bedrock KB supplemental storage ───────────────────────────
        # The "multimodal storage destination" every per-tenant Bedrock managed
        # Knowledge Base (Search provider `bedrock_managed_kb`) writes into while
        # ingesting proxies from Derived. Must be a different bucket from the data
        # source, hence a bucket of its own. Publishes
        # /{prefix}/{env}/search/kb-supplemental-bucket-name; the KB service role
        # that writes here is created by SearchServiceStack.
        self._search_kb_supplemental_bucket = SearchKbSupplementalBucket(
            self,
            "SearchKbSupplementalBucket",
            props=SearchKbSupplementalBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )
        # The proxy MIRROR the knowledge base reads as its data source. Must be a
        # different bucket from the supplemental one (Bedrock refuses otherwise).
        self._search_kb_source_bucket = SearchKbSourceBucket(
            self,
            "SearchKbSourceBucket",
            props=SearchKbSupplementalBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # ── Infrastructure Bucket ─────────────────────────────────────
        # Shared bucket for node artifacts, Lambda packages, and build
        # outputs. Publishes ``/{resource_prefix}/{environment}/infrastructure/
        # bucket-{name,arn}`` SSM parameters so downstream services (e.g.
        # the Deploy Lambda in PipelinesServiceStack) can resolve the
        # bucket at deploy time without a direct stack dependency.
        self._infrastructure_bucket = InfrastructureBucketConstruct(
            self,
            "InfrastructureBucket",
            props=InfrastructureBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # ── MediaConvert Infrastructure ───────────────────────────────
        # Execution role, queue and endpoint discovery for the
        # mediaconvert-submit pipeline node. Publishes SSM parameters for the
        # execution role ARN, queue ARN and endpoint URL so PipelinesServiceStack
        # can inject them into pipeline node Lambdas at runtime.
        self._mediaconvert_infra = MediaConvertInfra(
            self,
            "MediaConvertInfra",
            props=MediaConvertInfraProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                max_concurrent_feeds=props.mediaconvert_max_concurrent_feeds,
                reframe_enabled=props.reframe_enabled,
            ),
        )
        # mediaconvert-submit 2.0.0 directs job outputs (proxy + frame
        # sequences) to the execution-scoped scratch area in the pipeline
        # data bucket (executions/{tenant}/{pipeline}/{execution}/nodes/...).
        # Grant the MediaConvert execution role write access (incl. the bucket CMK) or every 2.0.0 job fails with
        # error 1401 "Unable to write to output file ... Access Denied".
        # The tenant-isolation bucket policy only confines TenantId-tagged
        # principals, so this untagged service role is governed by this
        # identity-policy grant alone. Put only, and only under executions/: it must not
        # reach agent-runs/, models/ or webhooks/.
        self._runtime_data_bucket.bucket.grant_put(
            self._mediaconvert_infra.execution_role, "executions/*"
        )

        # ── Platform failed-message store ────────────────────────────
        # Every message that reaches a dead-letter queue is escalated here on
        # arrival. Owned by this stack because it is stateful and outlives any
        # single service, and because one table serving all 22 domains is the
        # whole point — the two per-service stores it replaces existed only for
        # the two services somebody got round to building an inbox for.
        self._platform_dlq_events_table = PlatformDlqEventsTable(
            self,
            "PlatformDlqEventsTable",
            props=PlatformDlqEventsTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # The composed-payload cache for the observability read path. Stateful, so it
        # belongs to this tier — but unlike the store above, everything in it is derived
        # and disposable: emptying it costs the next page load its speed and nothing
        # else. It is here rather than in PlatformConsoleServiceStack so the API stack
        # stays free of stateful resources, matching every other table in the platform.
        self._platform_health_snapshot_table = PlatformHealthSnapshotTable(
            self,
            "PlatformHealthSnapshotTable",
            props=PlatformHealthSnapshotTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # The single consumer for every dead-letter queue in the platform. It lives
        # here, rather than in a stack of its own, because it reads the store above
        # *and* the Neptune queues created later in this stack need to attach their
        # dead-letter queues to it — putting it downstream would make those two facts
        # a dependency cycle. A worker Lambda is a slight stretch of the data tier's
        # remit; a stack that cannot deploy is worse.
        self._dlq_escalator = DlqEscalator(
            self,
            "DlqEscalator",
            props=DlqEscalatorProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                dlq_events_table=self._platform_dlq_events_table.table,
                event_bus=self.event_bus,
            ),
        )
        DomainTagAspect.tag(self._dlq_escalator, "platform_ops")

        # Layer 0 of the durable handoff: the producer. Every domain publishes
        # through ``shared_utilities.events``, which counts each entry EventBridge
        # did not accept on ``MediaLake/Events PublishFailed``. Nothing watched that
        # metric, so a producer-side loss — the one failure no queue, DLQ or
        # escalator can see, because the event never existed downstream — was
        # recorded and ignored. One platform-wide alarm, here beside the escalator
        # because both are the platform's view of other domains' failures. The
        # metric is written with an empty dimension set for exactly this alarm;
        # the (Source, DetailType) series says which producer, afterwards.
        self._publish_failed_alarm = cloudwatch.Alarm(
            self,
            "PublishFailedAlarm",
            alarm_name=f"{props.resource_prefix}-{props.environment}-event-publish-failed",
            alarm_description=(
                "EventBridge did not accept at least one published event (rejected "
                "entry or transport error). The event does not exist downstream: no "
                "queue or dead-letter record will show it. Find the producer on the "
                f"{PlatformObservability.PUBLISH_FAILED_NAMESPACE} "
                f"{PlatformObservability.PUBLISH_FAILED_METRIC} metric by Source and "
                "DetailType, then its ERROR log line."
            ),
            metric=cloudwatch.Metric(
                namespace=PlatformObservability.PUBLISH_FAILED_NAMESPACE,
                metric_name=PlatformObservability.PUBLISH_FAILED_METRIC,
                statistic="Sum",
                period=Duration.minutes(1),
            ),
            threshold=0,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=1,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._publish_failed_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(props.core.alarm_topic)
        )

        # The same kind of blind spot, for release flags. A service that cannot read
        # the flag list answers each flag's catalog default and tells its caller
        # nothing, so a broken reader looks exactly like "every flag is at its
        # default". ``shared_utilities.release_flags`` counts each failed read on
        # ``MediaLake/ReleaseFlags ReadFailed``; this is the one alarm on it, here
        # because it is the platform's view of every service's reader. A lone failure
        # does not alarm (the reader keeps its last good values); a reader that keeps
        # failing does.
        self._release_flag_read_failed_alarm = cloudwatch.Alarm(
            self,
            "ReleaseFlagReadFailedAlarm",
            alarm_name=f"{props.resource_prefix}-{props.environment}-release-flag-read-failed",
            alarm_description=(
                "A service keeps failing to read release flags, so it answers every "
                "flag's catalog default whatever a platform admin has set. Find the "
                f"service on the {PlatformObservability.RELEASE_FLAG_READ_FAILED_NAMESPACE} "
                f"{PlatformObservability.RELEASE_FLAG_READ_FAILED_METRIC} metric by "
                "Service, then its 'Release flag fetch' log line. Usual causes: a worker "
                "passes no tenant, the Config service is down, or the function is one the "
                "deploy does not wire for flags (no PLATFORM_API_BASE_URL, or a role not "
                "bound to release-flags-reader: 401). The runbook lists those."
            ),
            metric=cloudwatch.Metric(
                namespace=PlatformObservability.RELEASE_FLAG_READ_FAILED_NAMESPACE,
                metric_name=PlatformObservability.RELEASE_FLAG_READ_FAILED_METRIC,
                statistic="Sum",
                period=Duration.minutes(
                    PlatformObservability.RELEASE_FLAG_READ_FAILED_PERIOD_MINUTES
                ),
            ),
            threshold=PlatformObservability.RELEASE_FLAG_READ_FAILED_THRESHOLD,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=PlatformObservability.RELEASE_FLAG_READ_FAILED_EVALUATION_PERIODS,
            datapoints_to_alarm=PlatformObservability.RELEASE_FLAG_READ_FAILED_EVALUATION_PERIODS,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._release_flag_read_failed_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(props.core.alarm_topic)
        )

        if self.app_bus_v2 is not None:
            self.app_bus_v2.add_classic_bridge(
                classic_bus_name=self.event_bus.event_bus_name,
                alarm_topic=props.core.alarm_topic,
                # Direct reference: the escalator is created above in this stack.
                escalator_function_arn=self._dlq_escalator.function_arn,
            )
            add_aws_event_sources(
                self.app_bus_v2,
                alarm_topic=props.core.alarm_topic,
                escalator_function_arn=self._dlq_escalator.function_arn,
            )
            DomainTagAspect.tag(self.app_bus_v2, "platform_ops")

        # ── Neptune graph (Serverless cluster) ────────────────────────
        # Entity relationship graph queried with openCypher. Sized from the
        # environment's ``neptune`` block in deploy-config.yaml. Includes the
        # GraphSyncWorker, SQS FIFO queues, EventBridge rules, IAM roles and SSM
        # parameters for cross-stack consumption.
        # The construct id is "Neptune", the id main has deployed since
        # Neptune Serverless replaced Neptune Analytics (fdd6cd81c, 2026-10-29).
        # Its children's logical ids derive from it while their physical names
        # are fixed, so renaming it makes CloudFormation create a second copy
        # of every named child and early validation rejects the stack with
        # "already exists". Do not rename it.
        self._neptune = NeptuneGraphPlatform(
            self,
            "Neptune",
            props=NeptuneGraphPlatformProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                vpc=props.core.vpc,
                lambda_sg=props.core.lambda_sg,
                kms_key=props.core.kms_key,
                event_bus=self.event_bus,
                # Until now this was never passed, so every alarm the construct
                # created — including three DLQ-depth alarms — existed but had no
                # action, and nothing was notified when the graph fell behind.
                # A direct reference is fine here: DataPlaneStack already depends
                # on CoreStack for the VPC and KMS key.
                alarm_topic=props.core.alarm_topic,
                # Direct reference: the escalator is created above in this same
                # stack, so there is nothing to import from SSM.
                escalator_function_arn=self._dlq_escalator.function_arn,
                sizing=props.neptune_sizing,
                engine_version=props.neptune_engine_version,
                removal_policy=props.removal_policy,
            ),
        )
        DomainTagAspect.tag(self._neptune, "entities")

        # ── Reviews table (Review Service) ───────────────────
        # DataPlaneStack owns the reviews table (architecture spine §Structural
        # Seed / addendum §Infra checklist) so the ReviewServiceStack has a
        # deploy target with no cross-domain stack dependency — it consumes the
        # table name + stream ARN from SSM.
        #
        # Single-table design keyed ``TENANT#{t}#REVIEW#{r}`` / SK (review
        # METADATA, ASSIGNMENT#*, DECISION#*, ANNOTATION#*, CHANGE_REQUEST#*,
        # IDEMPOTENCY#*, plus REVIEW_TYPES / REVIEW_QUEUES collection partitions).
        # Exactly TWO GSIs (no others without a design change):
        #   GSI2  PK ``TENANT#{t}#ASSIGNEE#USER#{userId}`` | ``…#TEAM#{teamId}``
        #         SK ``P{ordinal}#DUE#{dueAtISO}#REVIEW#{reviewId}`` — NO status
        #         segment (SUP-2 sparse membership rows: native priority→SLA sort,
        #         rows carry GSI2 keys only while open). Serves My Reviews /
        #         Next Review authoritative queue reads.
        #   GSI4  PK ``TENANT#{t}#ASSET#{assetId}``
        #         SK ``REVIEW#{reviewId}#STATUS#{status}`` — status legitimately
        #         lives here (keys sit on the single review item; a status change
        #         rewrites one item, no fan-out). Serves create-time duplicate
        #         detection + asset-deletion fan-out.
        # DynamoDB Streams ``NEW_AND_OLD_IMAGES`` feed the reviews-indexer ESM
        # (the table, not the event bus, is the projection's
        # source of truth). TTL attribute ``ttl`` reaps 24h idempotency records
        # (the idempotency row).
        self._reviews_table = DynamoDBTable(
            self,
            "ReviewsTable",
            props=DynamoDBTableProps(
                table_name=ReviewService.REVIEWS_TABLE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name=ReviewService.GSI_ASSIGNEE),
                    GSIConfig(index_name=ReviewService.GSI_ASSET),
                ],
                time_to_live_attribute=ReviewService.TTL_ATTRIBUTE,
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                encryption_type=EncryptionType.CUSTOMER_MANAGED,
                encryption_key=props.core.kms_key,
                removal_policy=props.removal_policy,
                # Publish table-name/table-arn under the reviews-service SSM
                # prefix so ReviewServiceStack resolves them without a direct
                # cross-stack reference (AGENTS.md CDK rule 5).
                ssm_path_prefix=(f"/{props.resource_prefix}/{props.environment}/reviews"),
            ),
        )
        # The DynamoDBTable construct publishes table-name/arn but not the stream
        # ARN — the reviews-indexer ESM (ReviewServiceStack) needs it, so publish
        # it here (Streams feed).
        ssm.StringParameter(
            self,
            "ReviewsTableStreamArnParam",
            parameter_name=ReviewService.SSMPaths.table_stream_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._reviews_table.table_stream_arn or "",
            description="Reviews table DynamoDB Streams ARN (reviews-indexer ESM source)",
        )

        # ── Collections table ───────────────────────────────────────
        # Single table (design: Data model). Every partition key starts with
        # ``TENANT#{tenantId}``. Row types: collection core (``META#CORE``), item
        # (``ITEM#{refKey}``), rule (``RULE#{ruleId}``), favorite and type.
        #
        # Four indexes, each with one reader. A row enters an index only if it
        # carries both key attributes, so each row type opts in by writing them:
        #   by-parent   children list by name        (core rows; projection ALL, so
        #                                             permission checks see the grants)
        #   by-owner    rehoming on MemberRemoved,   (core rows; keys only: the
        #               UserDeleted, team deletion    rehoming write is a conditional
        #                                             update by table key)
        #   by-grantee  removing a deleted user's    (keys only, same reason)
        #               or team's grants
        #   by-ref      item cleanup when an asset   (item rows; keys only)
        #               or entity is deleted
        #
        # Streams are NEW_AND_OLD_IMAGES: the indexer projects a REMOVE as a delete and
        # the relay compares images to decide which events a write produced.
        self._collections_table = DynamoDBTable(
            self,
            "CollectionsTable",
            props=DynamoDBTableProps(
                table_name=CollectionsService.COLLECTIONS_TABLE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(
                        index_name=index_name,
                        partition_key_name=CollectionsService.GSI_KEYS[index_name][0],
                        sort_key_name=CollectionsService.GSI_KEYS[index_name][1],
                        projection_type=projection,
                    )
                    for index_name, projection in (
                        (CollectionsService.GSI_BY_PARENT, ProjectionType.ALL),
                        (CollectionsService.GSI_BY_OWNER, ProjectionType.KEYS_ONLY),
                        (CollectionsService.GSI_BY_GRANTEE, ProjectionType.KEYS_ONLY),
                        (CollectionsService.GSI_BY_REF, ProjectionType.KEYS_ONLY),
                    )
                ],
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                encryption_type=EncryptionType.CUSTOMER_MANAGED,
                encryption_key=props.core.kms_key,
                removal_policy=props.removal_policy,
                ssm_path_prefix=(f"/{props.resource_prefix}/{props.environment}/collections"),
            ),
        )
        ssm.StringParameter(
            self,
            "CollectionsTableStreamArnParam",
            parameter_name=CollectionsService.SSMPaths.table_stream_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._collections_table.table_stream_arn or "",
            description="Collections table DynamoDB Streams ARN (indexer and relay ESM source)",
        )

        # ── FGAC categories ─────────────────────────────────────────
        self.activity_audit_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_ACTIVITY_AUDIT,
                index_patterns=["activity-*", "audit-*"],
                allowed_actions=["create_index", "write", "read"],
            )
        )
        # Assets category — the asset and segment indexers write the tenant's assets
        # index (asset and segment documents) through its write aliases, and read it for
        # their by-query deletes. Read and write only: the indexes reconciler creates the
        # index, so a write to a missing one fails `index_not_found` and is parked.
        self.assets_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_ASSETS,
                index_patterns=ContentIndexConst.family_patterns(ContentIndexConst.FAMILY_ASSETS),
                allowed_actions=list(ContentIndexConst.WRITER_ALLOWED_ACTIONS),
            )
        )
        # Entities category — the entity indexer and the read-plane projector write the
        # tenant's entities index; the Entity Service API Lambda's own role (created in
        # EntityServiceStack, mapped by its deterministic ARN because this stack deploys
        # first) is FGAC-mapped here too so it can read it, and the NeptuneReadRole stays
        # mapped for the identity resolution worker's keyword match. `entities-*` covers
        # the entity vectors (semantic entity search) and the Activity index, which keep
        # their own indexes.
        self.entities_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_ENTITIES,
                index_patterns=[
                    "entities-*",
                    # Entity Activity: written by the relay, read by the Entity API.
                    OsConst.ENTITY_ACTIVITY_INDEX_PATTERN,
                ],
                allowed_actions=["create_index", "write", "read"],
                lambda_role_arns=[
                    self._neptune.read_role.role_arn,
                    f"arn:{self.partition}:iam::{self.account}:role/"
                    + NeptuneGraph.entities_api_role_name(props.resource_prefix, props.environment),
                    # The indexer's own role (EntityServiceStack): it may delete the search
                    # sequence row of an entity that is gone, which this category's role may not.
                    f"arn:{self.partition}:iam::{self.account}:role/"
                    + NeptuneGraph.entities_indexer_role_name(
                        props.resource_prefix, props.environment
                    ),
                ],
                # The tenant's entities index: entity documents (the entity indexer) and
                # relationship documents (the read-plane projector), and every read of
                # them by the Entity API. Read and write only: the indexes reconciler
                # creates the index. The projector no longer reads any assets index: the
                # asset snapshot comes from the assets API.
                content_index_patterns=ContentIndexConst.family_patterns(
                    ContentIndexConst.FAMILY_ENTITIES
                ),
                # Explicit mappings for the indexes this category still owns, registered
                # before they are created and converged on every deploy.
                index_templates=[
                    # k-NN entity embeddings for semantic entity search. Its own
                    # template above the generic `entities-*` one, so an index
                    # auto-created by a plain write still gets the vector mapping.
                    {
                        "name": OsConst.ENTITY_VECTORS_INDEX_TEMPLATE,
                        "body": OsConst.ENTITY_VECTORS_TEMPLATE_BODY,
                    },
                    {
                        "name": OsConst.ENTITY_ACTIVITY_INDEX_TEMPLATE,
                        "body": OsConst.ENTITY_ACTIVITY_TEMPLATE_BODY,
                    },
                ],
                indices=[
                    {
                        "name": OsConst.INDEX_ENTITY_VECTORS,
                        "body": OsConst.ENTITY_VECTORS_TEMPLATE_BODY["template"],
                    },
                    {
                        "name": OsConst.INDEX_ENTITY_ACTIVITY,
                        "body": OsConst.ENTITY_ACTIVITY_TEMPLATE_BODY["template"],
                        "aliases": [
                            OsConst.ENTITY_ACTIVITY_READ_ALIAS,
                            OsConst.ENTITY_ACTIVITY_WRITE_ALIAS,
                        ],
                    },
                ],
            )
        )
        self.search_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_SEARCH,
                index_patterns=[
                    # Also covers `search-telemetry-*`, which the
                    # search API writes its impression/click events to. Named here rather than
                    # left to be noticed: the coverage is real but incidental, and a future
                    # narrowing of this pattern would silence a fire-and-forget write with no
                    # error anywhere. `TestSearchTelemetryGrant` pins it.
                    "search-*",
                    OsConst.DYNAMIC_KEYWORD_PATTERN,
                ],
                allowed_actions=OsConst.DYNAMIC_INDEX_WRITE_ACTIONS,
                # k-NN search on the vector plane, READ-ONLY, and only through the
                # read aliases. `vec-osm-*-read` rather than `vec-osm-*` on purpose:
                # the narrower pattern excludes the concrete revision indexes and
                # the write aliases, so the query path cannot be pointed at a
                # revision directly (bypassing a cutover mid-flight) and cannot
                # write to the plane at all. Writes go through the vector plane's
                # own category.
                #
                # The tenants' content indexes, READ-ONLY and only through their read
                # aliases (`assets_*_read`, `segments_*_read`, `entities_*_read`): the
                # query path, the by-id page fetch and the graph reads.
                read_only_index_patterns=[
                    VectorsConst.READ_ALIAS_PATTERN,
                    *ContentIndexConst.family_read_alias_patterns(ContentIndexConst.FAMILY_ASSETS),
                    *ContentIndexConst.family_read_alias_patterns(
                        ContentIndexConst.FAMILY_ENTITIES
                    ),
                ],
            )
        )
        # The per-tenant content index reconciler (indexes service). The only identity
        # that creates, maps or deletes `assets_*`/`segments_*`/`entities_*`/`vectors_*`;
        # the document writers get write and read only. `.tasks` is read-only so a
        # completed backfill's stored result can be read back instead of looking lost.
        self.indexes_reconcile_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=ContentIndexConst.CATEGORY_INDEXES_RECONCILE,
                index_patterns=ContentIndexConst.all_patterns(),
                allowed_actions=list(ContentIndexConst.RECONCILE_ALLOWED_ACTIONS),
                cluster_permissions=list(ContentIndexConst.RECONCILE_CLUSTER_PERMISSIONS),
                read_only_index_patterns=list(ContentIndexConst.RECONCILE_TASK_RESULT_PATTERNS),
            )
        )
        # Collections: one category, and so one IAM role, per function that touches
        # OpenSearch. See collections_fgac_categories().
        self._collections_os_roles = {
            category.name: self.search_platform.register_category(category)
            for category in collections_fgac_categories()
        }
        # Search's saved matches: one category, and so one role, per worker that writes the
        # percolator index. See search_saved_match_fgac_categories().
        self._saved_match_os_roles = {
            category.name: self.search_platform.register_category(category)
            for category in search_saved_match_fgac_categories()
        }
        self._saved_match_os_roles[SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_EVALUATE] = (
            self.search_platform.register_category(search_saved_match_evaluator_fgac_category())
        )
        self._saved_match_os_roles[SearchSvcConst.FGAC_CATEGORY_SAVED_MATCH_ERASURE] = (
            self.search_platform.register_category(search_saved_match_erasure_fgac_category())
        )
        self._saved_match_backfill_os_roles = {
            category.name: self.search_platform.register_category(category)
            for category in search_saved_match_backfill_fgac_categories()
        }
        self.connectors_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_CONNECTORS,
                index_patterns=["connectors-*"],
                allowed_actions=["create_index", "write", "read"],
            )
        )
        self.chat_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_CHAT,
                index_patterns=["chat-*"],
                allowed_actions=["create_index", "write", "read"],
            )
        )
        self.pipelines_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_PIPELINES,
                index_patterns=[
                    "ml-pipelines*",
                    # Playback targets: the state
                    # alias pair + the event rollover stream. The legacy
                    # ml-pipeline-executions* pattern is REMOVED with the
                    # legacy index/indexer — it matches neither target.
                    OsConst.PLAYBACK_STATE_PATTERN,
                    OsConst.PLAYBACK_EVENTS_PATTERN,
                ],
                # "manage" (built-in FGAC action group = indices:admin/*) lets the
                # pipelines indexer's on-demand reindex path drop+recreate its
                # index to self-heal a drifted field mapping (e.g. end_time
                # dynamically mapped as long, which then rejects ISO strings).
                # create_index alone lacks exists/delete.
                allowed_actions=["manage", "create_index", "write", "read"],
                # ensure_index_mappings ALSO puts these templates from the
                # indexers (defence in depth). Template ops are CLUSTER-level
                # in the security plugin despite the indices: prefix —
                # index-level "manage" does not cover them (the July 2026
                # rebuild poisoned both pipeline indexes with dynamic mappings
                # partly because of this).
                cluster_permissions=[
                    "cluster_composite_ops",
                    "indices:admin/index_template/put",
                ],
                # Domain-owned schemas (single source of truth:
                # backend/src/pipelines/infra/search_mappings.py, loaded into
                # these constants at synth). Templates cover ANY creation path
                # (incl. doc-write auto-create); indices are created with the
                # explicit body and converged via put_mapping on every deploy.
                index_templates=[
                    {
                        "name": OsConst.PIPELINES_INDEX_TEMPLATE,
                        "body": OsConst.PIPELINES_TEMPLATE_BODY,
                    },
                    # Playback strict mappings — registered
                    # before the alias-fronted indexes are created so a
                    # Playback index can never come into being dynamic-mapped.
                    {
                        "name": OsConst.PLAYBACK_STATE_TEMPLATE,
                        "body": OsConst.PLAYBACK_STATE_TEMPLATE_BODY,
                    },
                    {
                        "name": OsConst.PLAYBACK_EVENTS_TEMPLATE,
                        "body": OsConst.PLAYBACK_EVENTS_TEMPLATE_BODY,
                    },
                ],
                # Playback event-stream lifecycle: rollover 30GiB/7d,
                # hot 30d, warm +60d, delete at 90d. Registered before the
                # template so the rollover alias setting resolves.
                ism_policies=[
                    {
                        "id": OsConst.PLAYBACK_EVENTS_ISM_POLICY,
                        "body": OsConst.PLAYBACK_EVENTS_ISM_POLICY_BODY,
                    },
                ],
                rollover_indices=[
                    # State: a plain index behind a write/read alias pair
                    # (blue/green cutover — no ISM policy matches its pattern).
                    #
                    # Both entries carry `mappings` so the provisioner converges the
                    # LIVE index on every deploy (put_mapping), as audit-logs and
                    # search-telemetry already do. The template governs creation only,
                    # and both mappings are `dynamic: strict`: when the cause-edge
                    # fields (cause_resolution, trigger_event_id, ...) were added, every
                    # environment whose state index predated them started rejecting
                    # EVERY execution-state write with strict_dynamic_mapping_exception
                    # — seen on a test deployment on the first run after deploying them.
                    {
                        "name": OsConst.PLAYBACK_STATE_INDEX,
                        "alias_write": OsConst.PLAYBACK_STATE_WRITE_ALIAS,
                        "alias_read": OsConst.PLAYBACK_STATE_READ_ALIAS,
                        "mappings": OsConst.PLAYBACK_STATE_TEMPLATE_BODY["template"]["mappings"],
                    },
                    # Events: the initial backing index of the ISM rollover
                    # stream.
                    {
                        "name": OsConst.PLAYBACK_EVENTS_INITIAL_INDEX,
                        "alias_write": OsConst.PLAYBACK_EVENTS_WRITE_ALIAS,
                        "alias_read": OsConst.PLAYBACK_EVENTS_READ_ALIAS,
                        "mappings": OsConst.PLAYBACK_EVENTS_TEMPLATE_BODY["template"]["mappings"],
                    },
                ],
                indices=[
                    {
                        "name": OsConst.INDEX_ML_PIPELINES,
                        "body": OsConst.PIPELINES_INDEX_BODY,
                    },
                    # The legacy ml-pipeline-executions index is deleted
                    # execution state lives behind the
                    # PLAYBACK_STATE alias pair registered above.
                ],
            )
        )
        # --- Playback worker identities (least privilege for the journal) ---
        #
        # See playback_fgac_categories() for why these exist and what each one
        # is allowed to do. Registered here so the platform creates one IAM
        # role per worker and publishes each ARN to SSM for the service stack.
        self._playback_os_roles = {
            category.name: self.search_platform.register_category(category)
            for category in playback_fgac_categories()
        }
        self.playback_writer_os_role = self._playback_os_roles[
            OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER
        ]
        self.playback_replay_os_role = self._playback_os_roles[
            OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY
        ]
        self.playback_rebuild_os_role = self._playback_os_roles[
            OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD
        ]
        self.playback_coverage_os_role = self._playback_os_roles[
            OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE
        ]
        self.execution_archiver_os_role = self._playback_os_roles[
            OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER
        ]
        self.models_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_MODELS,
                index_patterns=[
                    "models-*",
                    # Invocations: the FAST tier. A searchable projection of the
                    # domain's Iceberg export — "last X for this model", plus
                    # recent status and cost filtering, at UI latencies rather
                    # than Athena's seconds. Deleting an index loses no history,
                    # because the export is written continuously from the same
                    # stream and the read facade falls back to Athena beyond the
                    # window.
                    OsConst.MODEL_INVOCATIONS_PATTERN,
                ],
                # ``manage`` is required for ISM rollover to act on the stream.
                allowed_actions=["create_index", "manage", "write", "read"],
                index_templates=[
                    {
                        "name": OsConst.MODEL_INVOCATIONS_TEMPLATE,
                        # Composable, so NO creation path yields a dynamic mapping.
                        # The mapping is `dynamic: strict`, which turns a drifted
                        # template into a REJECTED write rather than a mis-mapped
                        # field — the fast tier would silently stop receiving
                        # invocations while the export kept them.
                        "body": OsConst.MODEL_INVOCATIONS_TEMPLATE_BODY,
                    },
                ],
                ism_policies=[
                    {
                        "id": OsConst.MODEL_INVOCATIONS_ISM_POLICY,
                        # Durations from config, so dev keeps days where production
                        # keeps months.
                        "body": OsConst.model_invocations_ism_policy_body(
                            hot_days=props.invocations_warm_hot_days,
                            total_days=props.invocations_warm_total_days,
                        ),
                    },
                ],
                rollover_indices=[
                    {
                        "name": OsConst.MODEL_INVOCATIONS_INITIAL_INDEX,
                        "alias_write": OsConst.MODEL_INVOCATIONS_WRITE_ALIAS,
                        "alias_read": OsConst.MODEL_INVOCATIONS_READ_ALIAS,
                        # Converges the mapping on the LIVE write index, not just the
                        # template. A template governs index CREATION only, so adding a
                        # field to it fixes fresh accounts and does nothing for a deployed
                        # one until the next rollover - which on a low-volume stream may be
                        # months away. Measured in a dev account: four usage quantities
                        # were added to the mapping and every document carrying one was
                        # rejected with strict_dynamic_mapping_exception on the index that
                        # already existed.
                        "mappings": OsConst.MODEL_INVOCATIONS_TEMPLATE_BODY["template"]["mappings"],
                    },
                ],
            )
        )
        self.nodes_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_NODES,
                index_patterns=["nodes", "nodes-*"],
                allowed_actions=["create_index", "manage", "write", "read"],
            )
        )
        self.agents_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_AGENTS,
                index_patterns=[
                    "agents",
                    "agents-*",
                    # Cost facts: the WARM tier. A searchable projection of the
                    # domain's Iceberg record — aggregate spend by agent, model
                    # or dimension over weeks at UI latencies, without paying
                    # Athena per query. Deleting a warm index loses no history,
                    # because the cold tier already holds every fact.
                    OsConst.AGENT_COST_PATTERN,
                    # Invocations: the FAST tier. A searchable projection of this
                    # domain's Iceberg export — "last X for this agent", plus recent
                    # status filtering, at UI latencies rather than Athena's seconds.
                    # Its own stream rather than sharing the models one: per-domain
                    # indexes are the directive, and sharing would make one domain's
                    # write volume determine the other's rollover point.
                    OsConst.AGENT_INVOCATIONS_PATTERN,
                ],
                # ``manage`` is required for ISM rollover to act on the streams.
                allowed_actions=["create_index", "manage", "write", "read"],
                index_templates=[
                    {
                        "name": OsConst.AGENT_COST_TEMPLATE,
                        # Strict mapping, installed as a composable template so
                        # NO creation path can produce a dynamic one. A
                        # dynamically-mapped cost index infers `amount` from
                        # whichever fact arrives first — an unpriced null or an
                        # integer zero — and every aggregation after that is
                        # wrong or silently truncating.
                        "body": OsConst.AGENT_COST_TEMPLATE_BODY,
                    },
                    {
                        "name": OsConst.AGENT_INVOCATIONS_TEMPLATE,
                        # Composable, so NO creation path yields a dynamic mapping. The
                        # mapping is `dynamic: strict`, which turns a drifted template
                        # into a REJECTED write rather than a mis-mapped field — the fast
                        # tier would silently stop receiving invocations while the export
                        # kept them.
                        "body": OsConst.AGENT_INVOCATIONS_TEMPLATE_BODY,
                    },
                ],
                ism_policies=[
                    {
                        "id": OsConst.AGENT_COST_ISM_POLICY,
                        # Durations come from config, so dev keeps days where
                        # production keeps months.
                        "body": OsConst.agent_cost_ism_policy_body(
                            hot_days=props.cost_warm_hot_days,
                            total_days=props.cost_warm_total_days,
                        ),
                    },
                    {
                        "id": OsConst.AGENT_INVOCATIONS_ISM_POLICY,
                        # The same windows the models stream uses: both are projections
                        # of the same contract, and two different retention windows for
                        # one concept is a difference an operator has to remember.
                        "body": OsConst.agent_invocations_ism_policy_body(
                            hot_days=props.invocations_warm_hot_days,
                            total_days=props.invocations_warm_total_days,
                        ),
                    },
                ],
                rollover_indices=[
                    {
                        "name": OsConst.AGENT_COST_INITIAL_INDEX,
                        "alias_write": OsConst.AGENT_COST_WRITE_ALIAS,
                        "alias_read": OsConst.AGENT_COST_READ_ALIAS,
                        # Strict mapping: converge the live index on every deploy (see
                        # the Playback entries above for the failure this prevents).
                        "mappings": OsConst.AGENT_COST_TEMPLATE_BODY["template"]["mappings"],
                    },
                    {
                        "name": OsConst.AGENT_INVOCATIONS_INITIAL_INDEX,
                        "alias_write": OsConst.AGENT_INVOCATIONS_WRITE_ALIAS,
                        "alias_read": OsConst.AGENT_INVOCATIONS_READ_ALIAS,
                        # Converges the mapping on the LIVE write index, not just the
                        # template. A template governs index CREATION only, so adding a
                        # field to it fixes fresh accounts and does nothing for a deployed
                        # one until the next rollover - which on a low-volume stream may be
                        # months away. Measured in a dev account: four usage quantities
                        # were added to the mapping and every document carrying one was
                        # rejected with strict_dynamic_mapping_exception on the index that
                        # already existed.
                        "mappings": OsConst.AGENT_INVOCATIONS_TEMPLATE_BODY["template"]["mappings"],
                    },
                ],
            )
        )
        # ``manage`` (which carries ``indices:admin/delete``) is required by the
        # projector's on-demand reprojection: the browse document id derives from
        # the catalog key shape, so a key change can only be reconciled by
        # dropping the index and rebuilding it from DynamoDB. The
        # nodes and agents categories already carry the same action set.
        self.templates_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_TEMPLATES,
                index_patterns=["ml-templates*"],
                allowed_actions=["create_index", "manage", "write", "read"],
                # Catalog browse schema rides with the category (single source
                # of truth: backend/src/templates/infra/search_mappings.py,
                # loaded into these constants at synth). The template covers ANY
                # creation path — including auto-create from a doc write after a
                # reprojection's drop — and the index is created with the
                # explicit body (dynamic mapping OFF) and converged via
                # put_mapping on every deploy. A bare ``{"name": ...}`` entry in
                # the platform's shared list is what dynamic-mapped the test deployment's
                # index and 400ed every catalog facet aggregation into the
                # permanently degraded listing.
                index_templates=[
                    {
                        "name": OsConst.TEMPLATES_INDEX_TEMPLATE,
                        "body": OsConst.TEMPLATES_TEMPLATE_BODY,
                    }
                ],
                indices=[
                    {
                        "name": OsConst.INDEX_ML_TEMPLATES,
                        "body": OsConst.TEMPLATES_INDEX_BODY,
                    }
                ],
            )
        )
        # Reviews projection (Review Service). Shared category IAM role
        # (FGAC-mapped to reviews-*) consumed from SSM by the reviews indexer and
        # any projection-reading Lambda. Tenant isolation in the index is the
        # ``tenant_id`` term filter at query time, not FGAC (addendum step 5).
        self.reviews_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_REVIEWS,
                index_patterns=["reviews-*"],
                allowed_actions=["create_index", "write", "read"],
                # Reviews projection schema rides with the category (the composable template is registered before index
                # creation, and reviews-0001 is created with the explicit body
                # (and converged on every deploy) so status/priority/due
                # filters + sorts never fall back to dynamic mapping.
                index_templates=[
                    {
                        "name": OsConst.REVIEWS_INDEX_TEMPLATE,
                        "body": OsConst.REVIEWS_TEMPLATE_BODY,
                    }
                ],
                indices=[
                    {
                        "name": OsConst.INDEX_REVIEWS,
                        "body": {
                            "settings": OsConst.REVIEWS_TEMPLATE_BODY["template"]["settings"],
                            "mappings": OsConst.REVIEWS_TEMPLATE_BODY["template"]["mappings"],
                        },
                    }
                ],
            )
        )
        # Platform service console — broad read + cluster-monitor so the
        # "Service Health & Console" admin area can run diagnostics and
        # Dev Tools-style read queries across all indices. Read-only by design:
        # no write/create/manage actions are granted (least privilege). The
        # returned role is also the execution role for the platform-ops console
        # Lambda, so it is additionally granted read-only Neptune access below.
        self.console_os_role = self.search_platform.register_category(
            OpenSearchCategory(
                name=OsConst.CATEGORY_CONSOLE,
                index_patterns=["*"],
                allowed_actions=["read", "indices_monitor"],
                cluster_permissions=["cluster_composite_ops", "cluster_monitor"],
            )
        )
        # Read-only data actions only: the console's openCypher endpoint is read-only
        # through IAM as well as through the command guard.
        self._neptune.grant_read(self.console_os_role)
        # ── Vector index plane ───────────
        self.vectors_os_role = self.search_platform.register_category(vector_fgac_category())
        self.search_platform.finalize()

        # ── IdentityResolutionWorker ──────────────────────
        # Deferred until after SearchPlatform.finalize() so the OpenSearch
        # domain endpoint and ARN are available for the worker's Pass 1
        # keyword-match queries on the entities-* indices. The worker
        # uses the existing NeptuneReadRole (structural match is
        # read-only) and reads OpenSearch via the opensearch-client layer.
        opensearch_client_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "IdentityResolutionOpenSearchClientLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )
        self._neptune.add_identity_resolution_worker(
            opensearch_endpoint=self.search_platform.domain.domain_endpoint,
            opensearch_domain_arn=self.search_platform.domain.domain_arn,
            opensearch_client_layer=opensearch_client_layer,
        )

        # ── SSM parameters ───────────────────────────────────────────
        ssm.StringParameter(
            self,
            "EventBusNameParam",
            parameter_name=SSMPaths.eventbus_name(props.resource_prefix, props.environment),
            string_value=self.event_bus.event_bus_name,
        )

        ssm.StringParameter(
            self,
            "PlatformConsoleRoleArnParam",
            parameter_name=PlatformConsole.SSMPaths.console_role_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self.console_os_role.role_arn,
            description=(
                "Platform console execution role ARN — OpenSearch read + "
                "cluster-monitor (FGAC 'console' category) and Neptune read"
            ),
        )

    @property
    def cold_tier_bucket(self) -> ColdTierBucket:
        """The environment's S3 Tables bucket holding every domain's cold namespace.

        Domain stacks resolve its ARN from SSM rather than through this property:
        they are not children of this stack, and a direct reference would create
        the CloudFormation export that the SSM-only cross-stack rule exists to
        avoid.
        """
        return self._cold_tier_bucket

    @property
    def reports_bucket(self) -> ReportsBucket:
        """The reports bucket (Athena results, connector sync reports).

        Other stacks resolve it by name or from SSM rather than through this property.
        """
        return self._reports_bucket

    @property
    def reviews_table(self) -> DynamoDBTable:
        """Returns the reviews DynamoDB table construct (Review Service).

        Streams are enabled (``NEW_AND_OLD_IMAGES``); the stream ARN is also
        published to SSM for the cross-stack reviews-indexer ESM.
        """
        return self._reviews_table

    @property
    def collections_table(self) -> DynamoDBTable:
        """Returns the collections DynamoDB table construct.

        Streams are enabled (``NEW_AND_OLD_IMAGES``) to feed the indexer and the
        relay; the stream ARN is published to SSM so ``CollectionsServiceStack``
        can attach its ESMs without a cross-stack reference. The four indexes are
        ``by-parent``, ``by-owner``, ``by-grantee`` and ``by-ref``.
        """
        return self._collections_table

    @property
    def platform_dlq_events_table(self) -> PlatformDlqEventsTable:
        """Returns the platform failed-message store construct.

        Consumers in other stacks should prefer the SSM parameters this construct
        publishes over a direct reference, so DataPlaneStack does not become a
        build-time dependency of the escalator and the observability API.
        """
        return self._platform_dlq_events_table

    @property
    def platform_health_snapshot_table(self) -> PlatformHealthSnapshotTable:
        """Returns the observability composed-payload cache construct.

        Consumers reach it by deterministic name via ``from_ssm_lookup``, for the same
        reason as the store above.
        """
        return self._platform_health_snapshot_table

    @property
    def s3_vector_store(self) -> S3VectorStore:
        """Returns the S3 Vector Store construct."""
        return self._s3_vector_store

    @property
    def runtime_data_bucket(self) -> RuntimeDataBucket:
        """Returns the Runtime Data Bucket construct.

        Downstream service stacks grant their Lambdas access to this bucket
        for reading/writing per-execution payloads, artifacts, and metadata.
        """
        return self._runtime_data_bucket

    @property
    def playback_journal_bucket(self) -> PlaybackJournalBucket:
        """Returns the Playback event-journal bucket construct."""
        return self._playback_journal_bucket

    @property
    def derived_bucket(self) -> DerivedBucket:
        """Returns the Derived Media Bucket construct (managed proxies/thumbnails)."""
        return self._derived_bucket

    @property
    def display_bucket(self) -> DisplayBucket:
        """Returns the Display Bucket construct (curated presentation art)."""
        return self._display_bucket

    @property
    def uploads_bucket(self) -> UploadsBucket:
        """Returns the managed intake bucket (direct uploads, saved media)."""
        return self._uploads_bucket

    @property
    def infrastructure_bucket(self) -> InfrastructureBucketConstruct:
        """Returns the shared Infrastructure Bucket construct.

        Publishes ``/{resource_prefix}/{environment}/infrastructure/bucket-name``
        and ``/{resource_prefix}/{environment}/infrastructure/bucket-arn`` to SSM
        for cross-stack lookup by downstream services.
        """
        return self._infrastructure_bucket

    @property
    def mediaconvert_infra(self) -> MediaConvertInfra:
        """Returns the MediaConvert Infrastructure construct.

        Provides execution role, queue and endpoint discovery. SSM parameters are published for cross-stack lookup by
        PipelinesServiceStack and pipeline node Lambdas.
        """
        return self._mediaconvert_infra

    @property
    def neptune(self) -> NeptuneGraphPlatform:
        """Returns the Neptune graph platform construct.

        Provides the cluster, writer/read endpoints, read/write IAM roles,
        security group, GraphSyncWorker and SQS queues. SSM parameters are
        published for cross-stack lookup by domain service Lambdas.
        """
        return self._neptune

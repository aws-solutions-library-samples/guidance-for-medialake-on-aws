"""Neptune (entity graph) constants.

The entity graph runs on a Neptune Database Serverless cluster queried with openCypher
over HTTPS and IAM SigV4 (``neptune-db``). Edit the classes here; they are re-exported
from the ``constants`` package unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass

# =============================================================================
# Neptune graph constants
# =============================================================================


class NeptuneGraph:
    """Neptune entity-graph integration constants."""

    # Network configuration. Neptune Database serves HTTPS (openCypher, status,
    # statistics) on this one port.
    PORT = 8182

    # Serverless instances use this instance class; capacity comes from the
    # cluster's ServerlessScalingConfiguration.
    SERVERLESS_INSTANCE_CLASS = "db.serverless"

    # CloudWatch log types exported from the cluster. Audit logging also needs the
    # ``neptune_enable_audit_log`` cluster parameter, set in the parameter group.
    CLOUDWATCH_LOG_EXPORTS = ["audit"]

    # Engine the cluster runs when deploy-config.yaml pins none. Pinned rather than
    # left to the AWS default because the cluster parameter group's family is
    # derived from it: an unpinned cluster created after AWS moves its default to a
    # new major line (1.5.0.0 shipped 2026-10-13) would no longer match a hard-coded
    # family and the deploy would fail. Minor versions within the line still
    # arrive through AutoMinorVersionUpgrade.
    DEFAULT_ENGINE_VERSION = "1.4.8.1"

    # Query timeout (ms). Matches the neptune-client read timeout (30 s) so the
    # server gives up no later than the client does.
    QUERY_TIMEOUT_MS = 30000

    # Alarm thresholds. NCUUtilization is current capacity as a percentage of the
    # configured maximum, so sustained values near 100% mean max_capacity_ncu is
    # too low.
    NCU_UTILIZATION_ALARM_PERCENT = 80
    BUFFER_CACHE_HIT_RATIO_ALARM_PERCENT = 90

    # Lambda environment variable names (read by the neptune-client layer).
    ENV_ENDPOINT = "NEPTUNE_ENDPOINT"
    ENV_PORT = "NEPTUNE_PORT"

    # SQS configuration
    MAX_RECEIVE_COUNT = 3  # Max retries before DLQ
    BATCH_SIZE = 10  # SQS event source batch size

    # EventBridge event sources
    EVENT_SOURCES = [
        "media-lake.entities",
        "media-lake.assets",
        "media-lake.collections",
    ]

    # All 18 domain event types routed to GraphSyncQueue.
    # NOTE: the hard-purge event is ``AssetPermanentlyDeleted`` (emitted by the trash-purge
    # worker); the old ``AssetDeleted`` was never emitted (a connector fix).
    GRAPH_SYNC_EVENT_TYPES = [
        "AssetCreated",
        "AssetUpdated",
        "AssetPermanentlyDeleted",
        "EntityCreated",
        "EntityUpdated",
        "EntityDeleted",
        "EntityMerged",
        "RelationshipCreated",
        # An open-identity link's description rewritten in place.
        "RelationshipUpdated",
        "RelationshipDeleted",
        # Asset -> ENTITY links, from the entities service.
        "AssetRelationshipCreated",
        "AssetRelationshipDeleted",
        # Asset -> ASSET relationships, from the ASSETS service. Near-identical names
        # for a different edge class, which is how these went unrouted: the assets
        # domain published them and nothing subscribed, so the relationship graph
        # never contained an asset-to-asset edge while the Related tab list — which
        # reads DynamoDB directly — showed them all along.
        "AssetRelationshipAdded",
        "AssetRelationshipRemoved",
        "ComponentCreated",
        "ComponentDeleted",
    ]

    # IdentityResolutionWorker — only EntityCreated events trigger 3-pass resolution.
    # ``EntityUpdated`` and ``EntityMerged`` are intentionally excluded because the
    # algorithm matches a brand-new entity against the existing graph; once an entity
    # has been merged or updated, re-running resolution would not yield meaningful
    # new candidates.
    IDENTITY_RESOLUTION_EVENT_TYPES = [
        "EntityCreated",
    ]

    #: The one-off name-variant scan, routed to the same resolution
    #: queue by its own rule.
    IDENTITY_NAME_SCAN_EVENT_TYPES = [
        "IdentityNameScanRequested",
    ]

    # Entities domain DynamoDB tables. The key layout and these
    # index tuples are defined in shared_utilities.entity_keys; infra cannot import the
    # layer, so they are repeated here and a synth test asserts the two are identical.
    #: Entity-lifetime data: one partition per entity, plus asset-side link rows.
    ENTITIES_DATA_TABLE_NAME = "entities-data"
    #: Tenant/system-lifetime records: catalogs, pointers, leases, jobs, idempotency.
    ENTITIES_CONTROL_TABLE_NAME = "entities-control"
    #: (index, partition attribute, sort attribute); all sparse and KEYS_ONLY.
    ENTITIES_DATA_INDEXES = (
        ("GSI_ENTITY_ENUM", "ENUM_PK", "ENUM_SK"),
        ("GSI_TRASH", "TRASH_PK", "TRASH_SK"),
        ("GSI_RELAY_EVENT", "RELAY_EVENT_PK", "RELAY_EVENT_SK"),
        ("GSI_RELAY_INDEX", "RELAY_INDEX_PK", "RELAY_INDEX_SK"),
    )
    ENTITIES_CONTROL_INDEXES = (("GSI_JOB", "JOB_PK", "JOB_SK"),)
    #: DynamoDB TTL attribute on the control table (idempotency rows only).
    ENTITIES_CONTROL_TTL_ATTRIBUTE = "ttl"

    # Entity-views table name (View Definitions — entities domain).
    # Lives beside the entities tables because the entities domain's table
    # constants are established here (historical home of the domain's stack
    # constants); both feed EntityServiceStack.
    ENTITY_VIEWS_TABLE_NAME = "entity-views"

    #: The Entity Service API Lambda's own execution role, created in EntityServiceStack
    #: so the per-stack tag loop gives it the stack's ``medialake:service-ids``. Named
    #: deterministically because DataPlaneStack, which deploys first, maps it into the
    #: entities OpenSearch FGAC category by ARN.
    ENTITIES_API_ROLE_SUFFIX = "entities-api-role"

    @staticmethod
    def entities_api_role_name(resource_prefix: str, environment: str) -> str:
        """``{prefix}-{env}-entities-api-role``."""
        return f"{resource_prefix}-{environment}-{NeptuneGraph.ENTITIES_API_ROLE_SUFFIX}"

    #: The Entities indexer's own execution role, created in EntityServiceStack and mapped
    #: into the entities OpenSearch FGAC category by ARN (see ``ENTITIES_API_ROLE_SUFFIX``).
    #: It is the only entities worker that may delete a row (the search sequence of an
    #: entity that is gone); the shared category role the other workers run as may not.
    ENTITIES_INDEXER_ROLE_SUFFIX = "entities-indexer-role"

    @staticmethod
    def entities_indexer_role_name(resource_prefix: str, environment: str) -> str:
        """``{prefix}-{env}-entities-indexer-role``."""
        return f"{resource_prefix}-{environment}-{NeptuneGraph.ENTITIES_INDEXER_ROLE_SUFFIX}"

    class SSMPaths:
        """SSM parameter paths for the Neptune cluster."""

        @staticmethod
        def writer_endpoint(resource_prefix: str, environment: str) -> str:
            """Cluster (writer) endpoint host. Used by every Lambda that writes."""
            return f"/{resource_prefix}/{environment}/neptune/writer-endpoint"

        @staticmethod
        def read_endpoint(resource_prefix: str, environment: str) -> str:
            """Endpoint host read-only Lambdas query.

            The reader endpoint when the sizing routes reads to readers, otherwise the
            writer endpoint. Resolved once here so consumers never choose.
            """
            return f"/{resource_prefix}/{environment}/neptune/read-endpoint"

        @staticmethod
        def port(resource_prefix: str, environment: str) -> str:
            """Cluster port."""
            return f"/{resource_prefix}/{environment}/neptune/port"

        @staticmethod
        def cluster_resource_id(resource_prefix: str, environment: str) -> str:
            """Cluster resource id (``cluster-XXXX``), the IAM ``neptune-db`` resource."""
            return f"/{resource_prefix}/{environment}/neptune/cluster-resource-id"

        @staticmethod
        def read_role_arn(resource_prefix: str, environment: str) -> str:
            """Read role ARN for API Lambdas."""
            return f"/{resource_prefix}/{environment}/neptune/read-role-arn"

        @staticmethod
        def write_role_arn(resource_prefix: str, environment: str) -> str:
            """Write role ARN for sync workers."""
            return f"/{resource_prefix}/{environment}/neptune/write-role-arn"

        @staticmethod
        def identity_review_queue_arn(resource_prefix: str, environment: str) -> str:
            """ARN of ``EntitiesIdentityResolutionReview``, read by the entities stack's
            ``identity_proposals`` worker. An SSM handoff, because a
            grant made here would make the data plane reference the entities stack."""
            return f"/{resource_prefix}/{environment}/neptune/identity-review-queue-arn"

        @staticmethod
        def identity_review_queue_url(resource_prefix: str, environment: str) -> str:
            """URL of ``EntitiesIdentityResolutionReview`` (same handoff as the ARN)."""
            return f"/{resource_prefix}/{environment}/neptune/identity-review-queue-url"

    # IAM data-plane actions (``neptune-db``), granted on the cluster resource id.
    READ_ACTIONS = [
        "neptune-db:ReadDataViaQuery",
        "neptune-db:GetQueryStatus",
        "neptune-db:GetGraphSummary",
    ]
    WRITE_ACTIONS = [
        "neptune-db:ReadDataViaQuery",
        "neptune-db:WriteDataViaQuery",
        "neptune-db:DeleteDataViaQuery",
        "neptune-db:GetQueryStatus",
        "neptune-db:CancelQuery",
    ]


# =============================================================================
# Neptune Serverless cluster sizing profiles
# =============================================================================


@dataclass(frozen=True)
class NeptuneClusterSizing:
    """Resolved capacity and resilience settings for the Neptune Serverless cluster.

    Produced by ``config.models.yaml_models.NeptuneConfig.resolve()`` from a named
    profile plus any per-field overrides, and consumed by the cluster construct. Every
    field is concrete here; the optional/override handling lives in the config model.

    Attributes:
        min_capacity_ncu: Floor each serverless instance scales down to (NCUs, 2 GiB each).
        max_capacity_ncu: Ceiling each serverless instance scales up to.
        reader_count: Serverless reader instances in addition to the writer. ``0`` means a
            single-AZ, writer-only cluster; ``>= 1`` places readers in other AZs for
            failover.
        backup_retention_days: Automated backup retention.
        deletion_protection: Block cluster deletion; also switches the CDK removal policy
            to SNAPSHOT so a stack delete keeps a final snapshot.
        route_reads_to_readers: Point API and console reads at the reader endpoint. Only
            meaningful when ``reader_count >= 1``.
    """

    min_capacity_ncu: float
    max_capacity_ncu: float
    reader_count: int
    backup_retention_days: int
    deletion_protection: bool
    route_reads_to_readers: bool


class NeptuneServerlessProfiles:
    """Named sizing profiles selectable from deploy-config.yaml (``neptune.profile``).

    ``dev`` is the cheapest working shape: writer only, one AZ, smallest floor. It is the
    default when an environment omits the block. ``production`` adds a reader in a second
    AZ (promotion tier 1, so it scales with the writer and can take over at once), longer
    backups and deletion protection. ``custom`` has no values of its own: every field must
    be set explicitly.
    """

    DEV = "dev"
    PRODUCTION = "production"
    CUSTOM = "custom"
    NAMES = (DEV, PRODUCTION, CUSTOM)
    DEFAULT = DEV

    BY_NAME: dict[str, NeptuneClusterSizing] = {
        DEV: NeptuneClusterSizing(
            min_capacity_ncu=1.0,
            max_capacity_ncu=8.0,
            reader_count=0,
            backup_retention_days=1,
            deletion_protection=False,
            route_reads_to_readers=False,
        ),
        PRODUCTION: NeptuneClusterSizing(
            min_capacity_ncu=2.5,
            max_capacity_ncu=64.0,
            reader_count=1,
            backup_retention_days=14,
            deletion_protection=True,
            route_reads_to_readers=True,
        ),
    }

    # Service limits (Neptune Serverless capacity scaling docs). Capacity is set in
    # half-NCU steps.
    MIN_CAPACITY_FLOOR_NCU = 1.0
    MAX_CAPACITY_CEILING_NCU = 128.0
    MAX_CAPACITY_FLOOR_NCU = 2.5
    CAPACITY_STEP_NCU = 0.5
    MAX_READER_COUNT = 15
    MIN_BACKUP_RETENTION_DAYS = 1
    MAX_BACKUP_RETENTION_DAYS = 35

    # Readers are created at Neptune's default promotion tier (1). Tiers 0 and 1 scale
    # together with the writer, so a failover target is already sized for the
    # writer's load. CloudFormation has no PromotionTier property for
    # AWS::Neptune::DBInstance, so the default is what every reader gets.

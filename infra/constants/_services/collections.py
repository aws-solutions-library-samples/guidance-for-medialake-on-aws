"""Collections service constants.

Follows the ``constants`` package convention (see ``constants/__init__``): the
class is defined here and re-exported unchanged from the package root.

The key names here are authoritative for the table and its four indexes. The
design is ``openwiki/records/specs/collections-redesign/design.md`` (Data model,
Infrastructure, Events).
"""

from __future__ import annotations


class CollectionsService:
    """Collections Service constants: the table, its indexes, the event contracts
    and the per-function OpenSearch identities."""

    # DynamoDB single table. Physical name resolves to
    # ``{prefix}-{env}-collections-v2`` via ``ResourceNames.table_name``.
    #
    # The name differs from the former table's (``collections``) on purpose, like the
    # ``collections-v2-*`` index. The redesign replaces that table's one index with
    # four, and DynamoDB allows one index creation or deletion per table update, so
    # CloudFormation cannot update the former table in place. A new name makes it
    # create this table and remove the former one in the same deploy. No rows are
    # carried over (design: "No migration").
    COLLECTIONS_TABLE = "collections-v2"

    #: Environment variable the Lambdas read for the table name.
    TABLE_ENV_VAR = "COLLECTIONS_TABLE_NAME"

    # ── Row keys. Every partition key starts with ``TENANT#{tenantId}``. ──
    #: The collection core row's sort key.
    CORE_SORT_KEY = "META#CORE"
    #: Item rows: ``ITEM#{refKey}`` under the collection's partition.
    ITEM_SK_PREFIX = "ITEM#"
    #: Rule rows: ``RULE#{ruleId}`` under the collection's partition.
    RULE_SK_PREFIX = "RULE#"
    #: Favorite rows: ``FAVORITE#COLLECTION#{id}`` under the user's partition.
    FAVORITE_SK_PREFIX = "FAVORITE#COLLECTION#"

    # ── Secondary indexes (design: Data model) ──
    #: Children list, sorted by name. Projection ALL so permission checks see the grants.
    GSI_BY_PARENT = "by-parent"
    #: Rehoming on ``MemberRemoved``, ``UserDeleted`` and team deletion.
    GSI_BY_OWNER = "by-owner"
    #: Removing a deleted user's or team's grants.
    GSI_BY_GRANTEE = "by-grantee"
    #: Item cleanup when an asset or entity is deleted, and the reverse lookup.
    GSI_BY_REF = "by-ref"

    #: Key attribute names per index: ``(partition key, sort key)``. The partition
    #: values start with ``TENANT#{tenantId}`` like every other key.
    GSI_KEYS: dict[str, tuple[str, str]] = {
        GSI_BY_PARENT: ("parentKey", "nameKey"),
        GSI_BY_OWNER: ("ownerKey", "collectionKey"),
        GSI_BY_GRANTEE: ("granteeKey", "collectionKey"),
        GSI_BY_REF: ("refLookupKey", "collectionKey"),
    }

    # EventBridge event source.
    EVENT_SOURCE = "media-lake.collections"

    # ── OpenSearch (registered in DataPlaneStack) ──
    #: One FGAC category, and so one IAM role, per function that touches OpenSearch.
    #: The shared ``collections`` category is gone: a grant added for one function
    #: must not reach the others. Functions that do not use OpenSearch (relay,
    #: lifecycle consumer) have none.
    FGAC_CATEGORY_API = "collections-api"
    FGAC_CATEGORY_INDEXER = "collections-indexer"
    FGAC_CATEGORY_PATH_REWRITE = "collections-path-rewrite"
    FGAC_CATEGORY_PURGE = "collections-purge"
    FGAC_CATEGORY_SAVED_MATCH = "collections-saved-match"
    FGAC_CATEGORY_ERASURE = "collections-erasure"
    FGAC_CATEGORIES = (
        FGAC_CATEGORY_API,
        FGAC_CATEGORY_INDEXER,
        FGAC_CATEGORY_PATH_REWRITE,
        FGAC_CATEGORY_PURGE,
        FGAC_CATEGORY_SAVED_MATCH,
        FGAC_CATEGORY_ERASURE,
    )

    # Per-domain Lambda layer name.
    DOMAIN_LAYER = "domain-collections"

    #: Soft-deleted collection roots are purged after this window.
    SOFT_DELETE_RETENTION_DAYS = 30

    #: Suffix of the EventBridge Scheduler group that holds the one-shot purge
    #: schedules (``{prefix}-{env}-collections-purge``). The schedules are created
    #: at runtime and registered with ``RuntimeResourceRegistry``.
    PURGE_SCHEDULE_GROUP_SUFFIX = "collections-purge"

    #: Logical name of the queue the purge schedules deliver to, and stem of its
    #: dead-letter queue (``…-collections-purge-due-dlq``) and alarms. It is not
    #: ``collections-purge``: the former stack owned a dead-letter queue and two alarms
    #: named ``…-collections-purge-dlq*`` under other logical ids, and CloudFormation
    #: creates a renamed resource before it removes the old one. The same physical
    #: name would fail the alarms as "already exists", and the queue would be created
    #: as the existing one and then deleted with it.
    PURGE_QUEUE = "collections-purge-due"

    #: A work queue with more visible messages than this raises its depth alarm.
    QUEUE_DEPTH_ALARM_THRESHOLD = 1000

    #: Path rewrite worker metrics (Powertools). ``PathRewriteLagSeconds`` is the age of the
    #: oldest ``CollectionMoved`` handled in an invocation, taken when the invocation ends.
    PATH_REWRITE_METRIC_NAMESPACE = "MediaLake/CollectionsPathRewrite"
    PATH_REWRITE_METRIC_SERVICE = "collections-path-rewrite"
    PATH_REWRITE_LAG_METRIC = "PathRewriteLagSeconds"
    #: Descendants left on their old path (flagged ``path_rewrite_blocked``) because the new
    #: path would pass the safety depth. Any one is alarmed.
    PATH_REWRITE_DEPTH_METRIC = "DepthLimitExceeded"
    #: A move is rewritten within this many seconds, or the lag alarm fires.
    PATH_REWRITE_LAG_ALARM_SECONDS = 300

    #: Business metrics the Collections API and saved-match worker write
    #: (``backend/src/collections/infra/metrics.py`` holds the same two strings; a test checks).
    METRIC_NAMESPACE = "MediaLake/Collections"
    METRIC_SERVICE = "collections"
    #: A create refused for ``collections.max_per_tenant``.
    QUOTA_EXCEEDED_METRIC = "CollectionQuotaExceeded"
    #: A collection holds more than ``LARGE_COLLECTION_ITEMS`` items. There is no cap on items
    #: per collection (decided), so this alarm is the only signal.
    LARGE_COLLECTION_METRIC = "CollectionItemsOverThreshold"
    LARGE_COLLECTION_ITEMS = 100_000

    class EventTypes:
        """Collections event detail-types, one per schema in ``contracts/events/``.

        Kept here so infra code (rule ``detail_type`` lists) does not import the
        runtime shared-utilities layer.
        """

        COLLECTION_CREATED = "CollectionCreated"
        COLLECTION_UPDATED = "CollectionUpdated"
        COLLECTION_MOVED = "CollectionMoved"
        COLLECTION_DELETED = "CollectionDeleted"
        COLLECTION_RECOVERED = "CollectionRecovered"
        COLLECTION_PURGED = "CollectionPurged"
        COLLECTION_ACCESS_CHANGED = "CollectionAccessChanged"
        COLLECTION_GRANTED = "CollectionGranted"
        COLLECTION_GRANT_REVOKED = "CollectionGrantRevoked"
        COLLECTION_OWNER_CHANGED = "CollectionOwnerChanged"
        COLLECTION_ITEM_ADDED = "CollectionItemAdded"
        COLLECTION_ITEM_REMOVED = "CollectionItemRemoved"
        COLLECTION_RULE_STATE_CHANGED = "CollectionRuleStateChanged"

    class ConsumedEvents:
        """Events the Collections workers subscribe to (design: Events)."""

        # Search: the saved-match consumer.
        SAVED_MATCH_HIT = "SavedMatchHit"
        SAVED_MATCH_MISS = "SavedMatchMiss"
        SAVED_MATCH_BACKFILL_COMPLETED = "SavedMatchBackfillCompleted"
        SAVED_MATCH_FAILED = "SavedMatchFailed"
        SEARCH_EVENT_SOURCE = "media-lake.search"

        # Collections itself: the path rewrite worker.
        COLLECTION_MOVED = "CollectionMoved"

        # Lifecycle consumer.
        ASSET_PERMANENTLY_DELETED = "AssetPermanentlyDeleted"
        OBJECT_DELETED = "ObjectDeleted"
        ENTITY_DELETED = "EntityDeleted"
        ENTITY_MERGED = "EntityMerged"
        MEMBER_REMOVED = "MemberRemoved"
        USER_DELETED = "UserDeleted"
        TEAM_DELETED = "TeamDeleted"

        # The erasure sweeper.
        TENANT_DELETION_REQUESTED = "TenantDeletionRequested"

        ASSET_EVENT_SOURCE = "media-lake.assets"
        CONNECTOR_EVENT_SOURCE = "media-lake.connectors"
        ENTITY_EVENT_SOURCE = "media-lake.entities"
        TENANTS_EVENT_SOURCE = "media-lake.tenants"
        USERS_EVENT_SOURCE = "media-lake.users"
        TEAMS_EVENT_SOURCE = "media-lake.teams"

    class SSMPaths:
        """SSM parameter paths for Collections cross-tier references.

        The collections table lives in ``DataPlaneStack``;
        ``CollectionsServiceStack`` resolves it (name, ARN, stream ARN) from
        these paths rather than a direct cross-stack reference.
        """

        @staticmethod
        def table_name(resource_prefix: str, environment: str) -> str:
            """SSM path for the collections table name."""
            return f"/{resource_prefix}/{environment}/collections/table-name"

        @staticmethod
        def table_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the collections table ARN."""
            return f"/{resource_prefix}/{environment}/collections/table-arn"

        @staticmethod
        def table_stream_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the collections table DynamoDB Streams ARN."""
            return f"/{resource_prefix}/{environment}/collections/table-stream-arn"

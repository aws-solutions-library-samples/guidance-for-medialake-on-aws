"""Collections service constants.

Follows the ``constants`` package convention (see ``constants/__init__``): the
class is defined here and re-exported unchanged from the package root.

The key names here are **authoritative** and must stay in sync with
``backend/src/auth/custom_authorizer/resource_attributes.py`` — the custom
authorizer resolves the collection core row directly, so a drift in the sort key
or the sharing-map attribute names silently breaks Cedar authorization.
"""

from __future__ import annotations


class CollectionsService:
    """Collections Service constants — asset grouping and organization."""

    # DynamoDB single table. Physical name resolves to
    # ``{prefix}-{env}-collections`` via ``ResourceNames.table_name``.
    COLLECTIONS_TABLE = "collections"

    #: Environment variable the Lambdas read for the table name. MUST match
    #: ``resource_attributes.py`` (`table_env_var="COLLECTIONS_TABLE_NAME"`).
    TABLE_ENV_VAR = "COLLECTIONS_TABLE_NAME"

    # ── Key contract (authoritative — mirrors the custom authorizer) ──
    #: The collection core row's sort key. The authorizer reads exactly this.
    CORE_SORT_KEY = "META#CORE"
    #: Asset-membership rows (the ``/collections/{id}/assets`` sub-resource).
    ASSET_SK_PREFIX = "ASSET#"
    #: Dynamic-membership rules.
    RULE_SK_PREFIX = "RULE#"
    #: "Removed and don't re-add" tombstones for rule-added assets.
    EXCLUSION_SK_PREFIX = "EXCLUSION#"
    #: Per-user favorites (stored on the USER partition).
    FAVORITE_SK_PREFIX = "FAVORITE#COLLECTION#"

    #: The table's **only** GSI — deliberately overloaded to serve two disjoint
    #: access patterns, because listing/filtering is served by the OpenSearch
    #: projection and every index here costs write throughput.
    #:
    #: Two lookups, one index (classic single-table GSI overloading):
    #:
    #: * ``TENANT#{t}#ASSET#{assetId}``  → the collections containing an asset.
    #:   Written on ``ASSET#`` membership rows; used by purge cleanup.
    #: * ``TENANT#{t}#PARENT#{parentId}`` → a collection's direct children.
    #:   Written on ``META#CORE`` rows; used by the two correctness-critical
    #:   paths that cannot use an eventually-consistent projection (sibling
    #:   name-uniqueness and cascade delete).
    #:
    #: They cannot collide: an item only enters a GSI if it carries both key
    #: attributes, membership rows and core rows are disjoint, and the partition
    #: values are namespaced by the ``#ASSET#`` / ``#PARENT#`` segment.
    #:
    #: Not strongly consistent — DynamoDB GSIs cannot be read with
    #: ConsistentRead. It is still preferred over the search projection for these
    #: paths because propagation is DynamoDB-native and does not depend on the
    #: Streams→index-worker pipeline being healthy. For purge cleanup, a
    #: membership written moments before an asset purge can fall outside that
    #: window; the cleanup worker's EventBridge retries plus its DLQ cover it.
    GSI_LOOKUP = "GSI4"

    #: Backwards-compatible alias — the asset → collections lookup rides
    #: :data:`GSI_LOOKUP`.
    GSI_ASSET_COLLECTIONS = GSI_LOOKUP

    #: The parent → children lookup rides the same overloaded index.
    GSI_PARENT_CHILDREN = GSI_LOOKUP

    #: Sentinel parent for root-level collections, so top-level siblings form a
    #: queryable group like any other parent.
    ROOT_PARENT_SENTINEL = "ROOT"

    # EventBridge event source.
    EVENT_SOURCE = "media-lake.collections"

    # FGAC category + OpenSearch projection index (registered in DataPlaneStack).
    FGAC_CATEGORY = "collections"
    OPENSEARCH_INDEX = "collections-0001"

    # Per-domain Lambda layer name.
    DOMAIN_LAYER = "domain-collections"

    #: Scheduled rule-evaluation cadence, in minutes. The change-driven
    #: (event-triggered) path is the near-real-time complement to this sweep.
    RULE_EVALUATION_INTERVAL_MINUTES = 15

    #: Soft-deleted collections are purged after this window.
    SOFT_DELETE_RETENTION_DAYS = 30

    #: How often the purge sweep runs (hours).
    PURGE_SWEEP_INTERVAL_HOURS = 24

    class EventTypes:
        """Collections event detail-types.

        Mirrors ``shared_utilities.EventTypes.COLLECTION_*``; kept here so infra
        code (EventBridge rule ``detail_type`` lists) does not import the
        runtime shared-utilities layer.
        """

        COLLECTION_CREATED = "CollectionCreated"
        COLLECTION_UPDATED = "CollectionUpdated"
        COLLECTION_DELETED = "CollectionDeleted"
        COLLECTION_RECOVERED = "CollectionRecovered"
        COLLECTION_MOVED = "CollectionMoved"
        COLLECTION_OWNERSHIP_TRANSFERRED = "CollectionOwnershipTransferred"
        COLLECTION_ITEM_ADDED = "CollectionItemAdded"
        COLLECTION_ITEMS_REMOVED = "CollectionItemsRemoved"
        COLLECTION_SHARED = "CollectionShared"
        SHARE_REVOKED = "ShareRevoked"
        COLLECTION_FAVORITED = "CollectionFavorited"
        COLLECTION_UNFAVORITED = "CollectionUnfavorited"
        DYNAMIC_RULE_EVALUATED = "DynamicRuleEvaluated"

    class ConsumedEvents:
        """Events the Collections workers subscribe to.

        Asset deletion is **two-stage**: trashing is reversible, so membership is
        kept and the contents view hides trashed assets; only a permanent purge
        removes membership rows.
        """

        #: Purge → remove membership (the cleanup trigger).
        ASSET_PERMANENTLY_DELETED = "AssetPermanentlyDeleted"
        #: Connector-side object removal → remove membership.
        OBJECT_DELETED = "ObjectDeleted"
        #: Metadata/embedding change → re-evaluate dynamic rules for that asset.
        ASSET_METADATA_UPDATED = "AssetMetadataUpdated"
        #: Team lifecycle → re-evaluate team-derived access.
        TEAM_ARCHIVED = "TeamArchived"
        TEAM_RESTORED = "TeamRestored"

        ASSET_EVENT_SOURCE = "media-lake.assets"
        CONNECTOR_EVENT_SOURCE = "media-lake.connectors"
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

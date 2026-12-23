"""Canonical EventBridge source and type string constants for all Media Lake domains."""


class EventSources:
    """Standard EventBridge source strings — one per domain."""

    ASSETS: str = "media-lake.assets"
    AUDIT: str = "media-lake.audit"
    AGENTS: str = "media-lake.agents"
    AUTH: str = "media-lake.auth"
    COLLECTIONS: str = "media-lake.collections"
    CONFIGURATION: str = "media-lake.config"
    CONNECTORS: str = "media-lake.connectors"
    DRIFT: str = "media-lake.drift"
    ENTITIES: str = "media-lake.entities"
    INTEGRATIONS: str = "media-lake.integrations"
    MODELS: str = "media-lake.models"
    NODES: str = "media-lake.nodes"
    PERMISSIONS: str = "media-lake.permissions"
    PIPELINES: str = "media-lake.pipelines"
    REVIEWS: str = "media-lake.reviews"
    SCHEMA: str = "media-lake.schema"
    SEARCH: str = "media-lake.search"
    STORAGE: str = "media-lake.storage"
    DASHBOARD: str = "media-lake.dashboard"
    TEAMS: str = "media-lake.teams"
    USERS: str = "media-lake.users"


class EventTypes:
    """Standard EventBridge detail-type strings."""

    # --- Team events ---
    TEAM_CREATED: str = "TeamCreated"
    TEAM_UPDATED: str = "TeamUpdated"
    TEAM_DELETED: str = "TeamDeleted"
    TEAM_RESTORED: str = "TeamRestored"
    TEAM_MEMBER_ADDED: str = "TeamMemberAdded"
    TEAM_MEMBER_REMOVED: str = "TeamMemberRemoved"
    TEAM_PERMISSIONS_UPDATED: str = "TeamPermissionsUpdated"

    # --- Permission events ---
    PERMISSION_SET_CREATED: str = "PermissionSetCreated"
    PERMISSION_SET_UPDATED: str = "PermissionSetUpdated"
    PERMISSION_SET_DELETED: str = "PermissionSetDeleted"

    # --- User events ---
    USER_CREATED: str = "UserCreated"
    USER_UPDATED: str = "UserUpdated"
    USER_DELETED: str = "UserDeleted"
    USER_DISABLED: str = "UserDisabled"
    USER_ENABLED: str = "UserEnabled"
    USER_ROLE_CHANGED: str = "UserRoleChanged"

    # --- API key events ---
    API_KEY_CREATED: str = "ApiKeyCreated"
    API_KEY_ROTATED: str = "ApiKeyRotated"
    API_KEY_REVOKED: str = "ApiKeyRevoked"

    # --- Drift events ---
    DRIFT_DETECTED: str = "DriftDetected"
    DRIFT_REPAIRED: str = "DriftRepaired"

    # --- Asset events ---
    ASSET_CREATED: str = "AssetCreated"
    ASSET_UPDATED: str = "AssetUpdated"
    # A live-source asset's media timeline appeared, completed or reopened.
    ASSET_MEDIA_TIMELINE_CHANGED: str = "AssetMediaTimelineChanged"
    # A live source's renditions snapshot (or a derived asset's own store Source) changed.
    ASSET_SOURCE_RENDITIONS_CHANGED: str = "AssetSourceRenditionsChanged"
    # One window of new media on a growing timeline is ready to analyse
    # (``domain.media_windows``); published as a dict with a deterministic event id.
    MEDIA_WINDOW_READY: str = "MediaWindowReady"
    ASSET_DELETED: str = "AssetDeleted"
    ASSET_VERSION_CREATED: str = "AssetVersionCreated"
    METADATA_UPDATED: str = "MetadataUpdated"
    THUMBNAIL_GENERATED: str = "ThumbnailGenerated"
    # EmbeddingSet readiness: finalize writes the one
    # readiness transition, then announces it — identifiers + provenance
    # only, never vectors (the indexes domain owns materialization).
    EMBEDDING_SET_READY: str = "EmbeddingSetReady"
    # Download jobs (asset-downloads plan). Identifiers and counts only — URLs are
    # minted at click time and never ride an event. The notifications bridge turns
    # these into the owner's bell notifications.
    DOWNLOAD_RESTORE_STARTED: str = "DownloadRestoreStarted"
    DOWNLOAD_READY: str = "DownloadReady"
    DOWNLOAD_FAILED: str = "DownloadFailed"
    # Storage tiering. Identifiers, classes and the
    # request id only. The audit service records every one; the notifications bridge
    # turns completions into the requester's bell; the async-job router correlates
    # ``request_id`` so a task-token node can park on a retrieval.
    STORAGE_TIER_REQUESTED: str = "StorageTierRequested"
    STORAGE_TIER_CHANGED: str = "StorageTierChanged"
    STORAGE_TIER_REQUEST_FAILED: str = "StorageTierRequestFailed"
    STORAGE_TIER_BULK_COMPLETED: str = "StorageTierBulkCompleted"
    ARCHIVE_RETRIEVAL_STARTED: str = "ArchiveRetrievalStarted"
    ARCHIVE_RETRIEVAL_COMPLETED: str = "ArchiveRetrievalCompleted"
    ARCHIVE_RETRIEVAL_EXPIRED: str = "ArchiveRetrievalExpired"
    #: Published by the S3 connector Worker (source ``media-lake.connectors``) when a
    #: lifecycle rule, Intelligent-Tiering or a copy changes an object's class; the
    #: assets service's per-Location rollup announces the catalog-side result.
    ASSET_STORAGE_CLASS_CHANGED: str = "AssetStorageClassChanged"
    EFFECTIVE_STORAGE_CLASS_CHANGED: str = "EffectiveStorageClassChanged"

    # --- Imaging events ---
    # Crop set/cleared on an asset — a presentation attribute change
    # that triggers thumbnail-ladder regeneration; NOT a version event.
    ASSET_THUMBNAIL_CROP_CHANGED: str = "AssetThumbnailCropChanged"
    ASSET_RECLASSIFIED: str = "AssetReclassified"
    # One representation deleted for good (POST /assets/{id}/representations/{repId}/remove).
    REPRESENTATION_REMOVED: str = "RepresentationRemoved"
    # Recipe-replay derivation events (emitted by the imaging replay
    # path; registered now so consumers can wire rules ahead of the emitter).
    ASSET_VERSION_DERIVED: str = "AssetVersionDerived"
    DERIVED_ASSET_CREATED: str = "DerivedAssetCreated"

    # --- Review events (RESERVED for the reviews branch;
    # source EventSources.REVIEWS; names registered now so the branches
    # cannot drift; nothing in this repo emits them yet) ---
    ANNOTATION_CREATED: str = "AnnotationCreated"
    ANNOTATION_RESOLVED: str = "AnnotationResolved"
    REVIEW_SESSION_CREATED: str = "ReviewSessionCreated"
    REVIEW_SESSION_CLOSED: str = "ReviewSessionClosed"
    REVIEW_ROUND_OPENED: str = "ReviewRoundOpened"
    REVIEW_ROUND_SUBMITTED: str = "ReviewRoundSubmitted"
    REVIEW_ROUND_CLOSED: str = "ReviewRoundClosed"
    REVIEW_THREAD_REPLIED: str = "ReviewThreadReplied"
    REVIEW_THREAD_RESOLVED: str = "ReviewThreadResolved"
    REVIEW_THREAD_REOPENED: str = "ReviewThreadReopened"
    REVIEW_EXPORT_COMPLETED: str = "ReviewExportCompleted"

    # --- Segment events ---
    # The per-segment lifecycle family (SegmentCreated/Updated/Deleted/
    # Superseded, SegmentBatchApplied, SegmentLayerRestored) is DELETED with the
    # layer/kind model (timeline-metadata-model): the commit unit is a namespace
    # version, so the segment plane emits the canonical metadata events
    # (grain="segment") instead of a per-row family. Nothing referenced these
    # names; re-adding one would mean re-adding a second write path.

    # --- Collection events ---
    # One per contracts/events/collection-*.schema.json, all published by the Collections
    # relay. The old service's family (CollectionItemsRemoved, CollectionOwnershipTransferred,
    # CollectionShared, ShareRevoked, CollectionFavorited, CollectionUnfavorited,
    # DynamicRuleEvaluated, CollectionType*) has no producer and no constant.
    COLLECTION_CREATED: str = "CollectionCreated"
    COLLECTION_UPDATED: str = "CollectionUpdated"
    COLLECTION_MOVED: str = "CollectionMoved"
    COLLECTION_DELETED: str = "CollectionDeleted"
    COLLECTION_RECOVERED: str = "CollectionRecovered"
    COLLECTION_PURGED: str = "CollectionPurged"
    COLLECTION_ACCESS_CHANGED: str = "CollectionAccessChanged"
    COLLECTION_GRANTED: str = "CollectionGranted"
    COLLECTION_GRANT_REVOKED: str = "CollectionGrantRevoked"
    COLLECTION_OWNER_CHANGED: str = "CollectionOwnerChanged"
    COLLECTION_ITEM_ADDED: str = "CollectionItemAdded"
    COLLECTION_ITEM_REMOVED: str = "CollectionItemRemoved"
    COLLECTION_RULE_STATE_CHANGED: str = "CollectionRuleStateChanged"

    # --- Connector events ---
    CONNECTOR_CREATED: str = "ConnectorCreated"
    CONNECTOR_UPDATED: str = "ConnectorUpdated"
    CONNECTOR_DELETED: str = "ConnectorDeleted"
    CONNECTOR_SYNC_STARTED: str = "ConnectorSyncStarted"
    CONNECTOR_SYNC_COMPLETED: str = "ConnectorSyncCompleted"
    CONNECTOR_SYNC_FAILED: str = "ConnectorSyncFailed"
    CONNECTOR_ENABLED: str = "ConnectorEnabled"
    CONNECTOR_DISABLED: str = "ConnectorDisabled"
    # --- TAMS store events (source ``media-lake.connectors``; live-source-renditions) ---
    # One Media Lake event per TAMS event type, plus the three things the connector itself
    # observes. Every one concerns ONE asset and carries the ordering key
    # ``event_group_id`` and the deduplication key ``deduplication_id``, written only by
    # ``shared_utilities.events.publish_ordered_events``.
    TAMS_FLOW_SEGMENTS_ADDED: str = "TamsFlowSegmentsAdded"
    TAMS_FLOW_SEGMENTS_DELETED: str = "TamsFlowSegmentsDeleted"
    TAMS_FLOW_CREATED: str = "TamsFlowCreated"
    TAMS_FLOW_UPDATED: str = "TamsFlowUpdated"
    TAMS_FLOW_DELETED: str = "TamsFlowDeleted"
    TAMS_SOURCE_CREATED: str = "TamsSourceCreated"
    TAMS_SOURCE_UPDATED: str = "TamsSourceUpdated"
    TAMS_SOURCE_DELETED: str = "TamsSourceDeleted"
    TAMS_SOURCE_WATCHED: str = "TamsSourceWatched"
    TAMS_SOURCE_IDLE: str = "TamsSourceIdle"
    TAMS_RENDITIONS_REFRESH_DUE: str = "TamsRenditionsRefreshDue"
    # From the derived-source-write node (source ``media-lake.pipelines``); informational.
    TAMS_DERIVED_SOURCE_CREATED: str = "TamsDerivedSourceCreated"
    OBJECT_INGESTED: str = "ObjectIngested"
    OBJECT_UPDATED: str = "ObjectUpdated"
    OBJECT_DELETED: str = "ObjectDeleted"
    DUPLICATE_DETECTED: str = "DuplicateDetected"

    # --- Block publication ---
    #
    # A published block major. The indexes service maps it into the tenants' content
    # indexes and the owning services project its catalog. The schema service emits only
    # the `Block*` family.
    BLOCK_VERSION_PUBLISHED: str = "BlockVersionPublished"
    # --- V2 block lifecycle (schema lifecycle contract, story 0.8) ---
    #
    # The frozen contract (`backend/src/schema/domain/lifecycle.json`)
    # declares every transition observable — "a transition that emits nothing
    # cannot be observed" is its own test's words. These four are the deprecate/
    # archive halves. `BLOCK_ARCHIVED` is additionally load-bearing for the
    # Templates lineage consumer: an imported schema is a V2 block, and without
    # a removal signal a tenant-archived block stays badged "imported" forever
    # (the orphaned-schema-imports bug).
    BLOCK_DEPRECATED: str = "BlockDeprecated"
    BLOCK_ARCHIVED: str = "BlockArchived"
    BLOCK_VERSION_DEPRECATED: str = "BlockVersionDeprecated"
    BLOCK_VERSION_ARCHIVED: str = "BlockVersionArchived"
    # A block's MUTABLE presentation changed via PATCH — no new major, no
    # mapping change, no pointer movement. Its own detail-type because reusing
    # `BLOCK_VERSION_PUBLISHED` would drag mapping-rollout and pointer
    # semantics along with a label edit; consumers that only label things
    # (the Entity Service's type catalog and read-plane display bindings)
    # subscribe to this one too.
    BLOCK_PRESENTATION_UPDATED: str = "BlockPresentationUpdated"
    # A block's index-affecting SETTINGS changed in place (`indexing`, `loose_blob_index`,
    # `applies_to`): no new version, but the content-index mapping or the readers' view of
    # the block moved. Raises the block's `publish_seq`, which the index reconcile compares.
    BLOCK_SETTINGS_UPDATED: str = "BlockSettingsUpdated"

    # --- Metadata-versioning events (scope-owner family) ---
    # Emitted by the scope owner (Asset / Entity), never the
    # pipeline. Carry identifiers, namespace, version pointers, and scope+grain
    # — never metadata values. ``MetadataAliasUpdated`` is the canonical
    # alias-move name (the legacy ``MetaVersionAliasUpdated`` was deleted, no
    # dual-accept).
    ASSET_METADATA_UPDATED: str = "AssetMetadataUpdated"
    ENTITY_METADATA_UPDATED: str = "EntityMetadataUpdated"
    METADATA_ALIAS_UPDATED: str = "MetadataAliasUpdated"
    # Erasure redaction of a segment lane. Identifiers, the
    # field NAME and the erasure id — never the redacted value, which is the id of
    # a person being erased and must not land on a bus with its own retention.
    SEGMENTS_REDACTED: str = "SegmentsRedacted"

    # --- Entity-view lifecycle events (entity-view-builder) ---
    # Emitted by the entity-views API (source ``EventSources.ENTITIES``) on the
    # lifecycle verbs. Detail carries identifiers only (tenant, entity type,
    # scope, version, acting principal, superseded_*) — never definition
    # bodies. Contracts: ``contracts/events/entity-view-*.schema.json``.
    ENTITY_VIEW_PUBLISHED: str = "EntityViewPublished"
    ENTITY_VIEW_ARCHIVED: str = "EntityViewArchived"
    ENTITY_VIEW_ROLLED_BACK: str = "EntityViewRolledBack"

    # --- Pipeline events ---
    PIPELINE_CREATED: str = "PipelineCreated"
    PIPELINE_DEPLOYED: str = "PipelineDeployed"
    PIPELINE_UNDEPLOYED: str = "PipelineUndeployed"
    PIPELINE_TRIGGER_REQUESTED: str = "PipelineTriggerRequested"
    EXECUTION_STARTED: str = "ExecutionStarted"
    EXECUTION_COMPLETED: str = "ExecutionCompleted"
    EXECUTION_FAILED: str = "ExecutionFailed"

    # --- Search events ---
    SEARCH_INDEX_UPDATED: str = "SearchIndexUpdated"
    SEARCH_INDEX_REBUILT: str = "SearchIndexRebuilt"
    # Search Profiles are AUTHORED in Config (the tenant-settings owner) and
    # EXECUTED by Search. These events are the boundary between them: Config
    # publishes, a worker inside Search projects a local read model, and the
    # query path then reads only its own store. That keeps another service's
    # latency (and availability) off every search request — the "no
    # synchronous cross-domain call on the query path".
    SEARCH_PROFILE_PUBLISHED: str = "SearchProfilePublished"
    SEARCH_PROFILE_DEGRADED: str = "SearchProfileDegraded"
    SEARCH_PROFILE_BLOCKED: str = "SearchProfileBlocked"
    SEARCH_PROFILE_ARCHIVED: str = "SearchProfileArchived"
    SEARCH_PROFILE_DELETED: str = "SearchProfileDeleted"
    SEARCH_DEFAULT_PROFILE_CHANGED: str = "SearchDefaultProfileChanged"
    # Search PROVIDERS (the per-tenant Bedrock managed Knowledge Base). Published by
    # the Search API and consumed by Search's own provisioning worker: creating a
    # knowledge base takes minutes, which does not fit the API envelope, so the
    # handler records intent and the worker does the work. Mirrored in
    # ``constants._services.search.SearchService.EventTypes`` for the CDK rule.
    SEARCH_PROVIDER_REQUESTED: str = "SearchProviderRequested"
    SEARCH_PROVIDER_DELETION_REQUESTED: str = "SearchProviderDeletionRequested"
    SEARCH_PROVIDER_SYNC_REQUESTED: str = "SearchProviderSyncRequested"
    #: A debounced request the worker sends ITSELF after a new proxy appears: it carries
    #: the stamp that armed it and runs a sync only if that stamp is still current.
    SEARCH_PROVIDER_AUTO_SYNC_DUE: str = "SearchProviderAutoSyncDue"
    # Terminal outcomes, for Activity/Notifications consumers.
    SEARCH_PROVIDER_READY: str = "SearchProviderReady"
    SEARCH_PROVIDER_FAILED: str = "SearchProviderFailed"
    SEARCH_PROVIDER_DELETED: str = "SearchProviderDeleted"
    # Emitted by Search's ``derive_bindings`` when a binding revision becomes active,
    # carrying the field bindings Search compiles clauses from; Config keeps a copy.
    PROJECTION_REVISION_ACTIVATED: str = "ProjectionRevisionActivated"
    # Emitted by the indexes service at the end of every content-index reconcile run
    # (source ``media-lake.indexes``); Search derives its bindings from it and the tenants
    # service counts it toward activation.
    CONTENT_INDEX_RECONCILED: str = "ContentIndexReconciled"
    # Emitted by Assets and Entities (sources ``EventSources.ASSETS`` and
    # ``EventSources.ENTITIES``) after every write of, and every delete of, a search
    # document, from every writer. Search evaluates its saved matches on them
    # (``shared_utilities.document_events``).
    DOCUMENT_INDEXED: str = "DocumentIndexed"
    DOCUMENT_DELETED: str = "DocumentDeleted"
    # Emitted by Search (source ``EventSources.SEARCH``) when a document newly satisfies, or
    # no longer satisfies, a saved match. Collections applies them to rule inclusions.
    SAVED_MATCH_HIT: str = "SavedMatchHit"
    SAVED_MATCH_MISS: str = "SavedMatchMiss"
    SAVED_MATCH_BACKFILL_COMPLETED: str = "SavedMatchBackfillCompleted"
    # A saved match whose stored rule no longer validates (a field it tests was removed).
    SAVED_MATCH_FAILED: str = "SavedMatchFailed"

    # --- Review events (source ``EventSources.REVIEWS``) ---
    # All review lifecycle facts publish to the tenant bus for Activity/Audit,
    # Notifications, and Agents consumers. Config CRUD events carry the concrete
    # verb (create/update/deactivate) in ``detail.action``. Decision outcomes are
    # consolidated into one ``ReviewDecisionSubmitted`` (consumers filter on
    # ``detail.decision``) — there are no separate approved/rejected events.
    REVIEW_CREATED: str = "ReviewCreated"
    REVIEW_UPDATED: str = "ReviewUpdated"
    REVIEW_CANCELLED: str = "ReviewCancelled"
    REVIEW_ASSIGNED: str = "ReviewAssigned"
    REVIEW_REASSIGNED: str = "ReviewReassigned"
    REVIEW_DECISION_SUBMITTED: str = "ReviewDecisionSubmitted"
    REVIEW_CHANGES_REQUESTED: str = "ReviewChangesRequested"
    REVIEW_RESUBMITTED: str = "ReviewResubmitted"
    ANNOTATION_CREATED: str = "AnnotationCreated"
    COMMENT_CREATED: str = "CommentCreated"
    REVIEW_SLA_BREACHED: str = "ReviewSlaBreached"
    REVIEW_ASSET_DELETED: str = "ReviewAssetDeleted"
    REVIEW_TYPE_UPDATED: str = "ReviewTypeUpdated"
    REVIEW_QUEUE_UPDATED: str = "ReviewQueueUpdated"

    # --- Audit events ---
    AUDIT_EVENT_LOGGED: str = "AuditEventLogged"

    # --- Agent Fabric events (; source EventSources.AGENTS). Each domain
    # event gets its own detail-type and schema (contracts/events/agent-*.json,
    # skill-*.json); every unsampled audit record uses the AgentAuditRecorded
    # envelope. These are the messages emitted so far; the rest follow when
    # a component first emits them. All are published by the outbox relay. ---
    AGENT_CREATED: str = "AgentCreated"
    AGENT_VERSION_PUBLISHED: str = "AgentVersionPublished"
    AGENT_DELETED: str = "AgentDeleted"
    SKILL_CREATED: str = "SkillCreated"
    SKILL_VERSION_PUBLISHED: str = "SkillVersionPublished"
    SKILL_DELETED: str = "SkillDeleted"
    MODEL_PROFILE_CHANGED: str = "ModelProfileChanged"
    TENANT_AGENT_POLICY_UPDATED: str = "TenantAgentPolicyUpdated"
    AGENT_TASK_COMPLETED: str = "AgentTaskCompleted"
    AGENT_HUMAN_REVIEW_NEEDED: str = "AgentHumanReviewNeeded"
    AGENT_INTERRUPT_OPENED: str = "AgentInterruptOpened"
    AGENT_INTERRUPT_RESOLVED: str = "AgentInterruptResolved"
    AGENT_AUDIT_RECORDED: str = "AgentAuditRecorded"

    # --- Dashboard events ---
    DASHBOARD_CREATED: str = "DashboardCreated"
    DASHBOARD_DELETED: str = "DashboardDeleted"
    DASHBOARD_LAYOUT_UPDATED: str = "DashboardLayoutUpdated"
    WIDGET_ADDED: str = "WidgetAdded"
    WIDGET_REMOVED: str = "WidgetRemoved"
    TENANT_STANDARD_UPDATED: str = "TenantStandardUpdated"
    TENANT_STANDARD_REMOVED: str = "TenantStandardRemoved"
    PLATFORM_DEFAULT_UPDATED: str = "PlatformDefaultUpdated"

    # --- Authorization decision events ---
    # Emitted by the custom authorizer (source ``EventSources.AUTH``) for every
    # authorization decision — permit or deny — so the audit service
    # ingests it via the ``media-lake.*`` catch-all rule. The authorizer bundle
    # cannot import this layer (Code.from_asset isolation), so it keeps a
    # self-contained copy of these two strings; this class is the canonical
    # registry and both MUST stay in sync (never hardcode inline elsewhere).
    AUTHORIZATION_DECISION: str = "AuthorizationDecision"
    # --- Realtime transport envelope (generalized WebSocket channels) ---
    # ANY domain publishes this (with its own ``source``) to push a message to
    # subscribed WebSocket clients on a typed channel ``{domain}:{scope}:{id}``.
    # Consumed by the notifications realtime fanout — see
    # ``shared_utilities.events.publish_realtime()`` for the envelope contract.
    REALTIME_PUBLISH_REQUESTED: str = "RealtimePublishRequested"


#: Detail types that only ever reach the CLASSIC app bus, so only a classic rule can
#: consume them. The V2 → classic bridge forwards V2 events to classic, never the
#: reverse, so a V2 subscriber filtering on one of these would receive nothing.
#: ``infra/tests/test_eventsv2_consumers.py`` fails if a V2 subscriber matches one.
#: Each entry says who publishes classic and why.
CLASSIC_ONLY_DETAIL_TYPES: frozenset[str] = frozenset(
    {
        # Published by generated state machines through the optimized
        # ``events:putEvents`` integration; Step Functions has no EventsV2 one.
        "StepFailureHandled",
        # AWS service events land on the default bus and are routed by classic rules
        # until the EventsV2 event sources replace them.
        "Step Functions Execution Status Change",
        "MediaConvert Job State Change",
        "Transcribe Job State Change",
        "Rekognition Video Analysis Complete",
        "Batch Inference Job State Change",
    }
)


#: The ``aws.s3`` detail types every connector route admits, on every path an S3 event
#: takes to a connector: the EventsV2 ``aws.s3`` event source
#: (``infra/constants/_events.py`` mirrors this as a literal), the classic same-account
#: rule (``ConnectorProvisioner``, in this account or a satellite's through its
#: provisioning role) and the rule on a customer's bus (``CrossAccountConnector``). One
#: list, so a type added for one path cannot be missing on another;
#: ``backend/tests/guardrails/test_s3_connector_detail_types.py`` pins all three.
#: The annotation types carry explicit version links (``medialake.version-of``).
S3_CONNECTOR_DETAIL_TYPES: tuple[str, ...] = (
    "Object Created",
    "Object Deleted",
    "Object Restore Initiated",
    "Object Restore Completed",
    "Object Restore Expired",
    "Object Tags Added",
    "Object Tags Deleted",
    "Object Storage Class Changed",
    "Object Access Tier Changed",
    "Object ACL Updated",
    "Object Annotation Created",
    "Object Annotation Removed",
)

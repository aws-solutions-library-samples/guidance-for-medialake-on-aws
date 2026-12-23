/**
 * Service event catalog mapping Media Lake service sources
 * to their available EventBridge event types.
 *
 * Used by the service-event-trigger node to populate
 * the event_types multiselect based on the selected service.
 */

export interface EventDefinition {
  /** EventBridge detail-type string */
  value: string;
  /** Human-readable display name */
  label: string;
}

export const SERVICE_EVENT_CATALOG: Record<string, EventDefinition[]> = {
  'media-lake.assets': [
    { value: 'AssetCreated', label: 'Asset Created' },
    { value: 'AssetUpdated', label: 'Asset Updated' },
    { value: 'AssetDeleted', label: 'Asset Deleted' },
    { value: 'AssetVersionCreated', label: 'Asset Version Created' },
    // Versioned metadata (asset-whole and segment lanes). AssetMetadataUpdated fires on
    // every written version — filter `grain` (`asset` | `segment`), `namespace` and
    // `alias` (`production`, or `candidate` for a write a gate held for review); a
    // segment-grain event names the `ranges` a production change touched, so a consumer
    // re-reads those and not the lane. MetadataAliasUpdated fires when production moves
    // without a write: `action` is `promoted`, `rejected`, `reverted` or `restored` on a
    // lane, `rolled_back` on the asset-whole plane. Nothing emits a bare `MetadataUpdated`.
    { value: 'AssetMetadataUpdated', label: 'Asset Metadata Updated' },
    { value: 'MetadataAliasUpdated', label: 'Metadata Alias Updated' },
    { value: 'ThumbnailGenerated', label: 'Thumbnail Generated' },
    // Fires when a derived representation (a viewing proxy, a mezzanine, a stem) is
    // registered on an asset. This is how a pipeline chains off another pipeline's
    // output: the shipped asset-embeddings templates trigger on it, filtered by
    // `purposes` and `components.kind`, to embed a proxy as soon as one exists.
    // There is no separate "proxy created" event — proxy creation IS a representation
    // registration, which is why this entry is the one those templates select.
    { value: 'RepresentationRegistered', label: 'Representation Registered' },
    // Live sources. A connector reports a growing asset's media timeline; the assets
    // service announces each window of new media (MediaWindowReady — the window
    // pipelines' trigger; declare its range and ids as eventParams) and the timeline's
    // open/stalled/complete transitions (AssetMediaTimelineChanged — filter `state: complete`
    // and `derived: true` to run once per completed derived asset).
    { value: 'MediaWindowReady', label: 'Media Window Ready' },
    { value: 'AssetMediaTimelineChanged', label: 'Media Timeline Changed' },
  ],
  // Entities. `EntityCreated` is what lets a pipeline
  // react to a newly created entity — e.g. resolve a location's coordinates from its
  // name. Narrow to one entity type with the trigger's `detail_filter`
  // (`{"entity_type": ["location"]}`), because the event carries the type and a node
  // should not have to re-check what the rule could have matched.
  'media-lake.entities': [
    { value: 'EntityCreated', label: 'Entity Created' },
    { value: 'EntityUpdated', label: 'Entity Updated' },
    { value: 'EntityDeleted', label: 'Entity Deleted' },
    { value: 'EntityMerged', label: 'Entity Merged' },
    { value: 'EntityMetadataUpdated', label: 'Entity Metadata Updated' },
  ],
  'media-lake.connectors': [
    { value: 'ConnectorCreated', label: 'Connector Created' },
    { value: 'ConnectorUpdated', label: 'Connector Updated' },
    { value: 'ConnectorDeleted', label: 'Connector Deleted' },
    { value: 'ConnectorSyncStarted', label: 'Connector Sync Started' },
    { value: 'ConnectorSyncCompleted', label: 'Connector Sync Completed' },
    { value: 'ConnectorSyncFailed', label: 'Connector Sync Failed' },
    { value: 'ObjectIngested', label: 'Object Ingested' },
    { value: 'ObjectUpdated', label: 'Object Updated' },
    { value: 'ObjectDeleted', label: 'Object Deleted' },
    { value: 'DuplicateDetected', label: 'Duplicate Detected' },
    { value: 'ConnectorEnabled', label: 'Connector Enabled' },
    { value: 'ConnectorDisabled', label: 'Connector Disabled' },
    // TAMS store events: one per watched source's asset, filter on provider: ["tams"].
    { value: 'TamsFlowSegmentsAdded', label: 'TAMS Flow Segments Added' },
    { value: 'TamsFlowSegmentsDeleted', label: 'TAMS Flow Segments Deleted' },
    { value: 'TamsFlowCreated', label: 'TAMS Flow Created' },
    { value: 'TamsFlowUpdated', label: 'TAMS Flow Updated' },
    { value: 'TamsFlowDeleted', label: 'TAMS Flow Deleted' },
    { value: 'TamsSourceCreated', label: 'TAMS Source Created' },
    { value: 'TamsSourceUpdated', label: 'TAMS Source Updated' },
    { value: 'TamsSourceDeleted', label: 'TAMS Source Deleted' },
    { value: 'TamsSourceWatched', label: 'TAMS Source Watched' },
    { value: 'TamsSourceIdle', label: 'TAMS Source Idle' },
    { value: 'TamsRenditionsRefreshDue', label: 'TAMS Renditions Refresh Due' },
  ],
  'media-lake.collections': [
    { value: 'CollectionCreated', label: 'Collection Created' },
    { value: 'CollectionUpdated', label: 'Collection Updated' },
    { value: 'CollectionDeleted', label: 'Collection Deleted' },
    { value: 'CollectionItemAdded', label: 'Item Added to Collection' },
    { value: 'CollectionItemRemoved', label: 'Item Removed from Collection' },
    { value: 'CollectionRuleStateChanged', label: 'Collection Rule State Changed' },
  ],
  'media-lake.schema': [
    { value: 'SchemaCreated', label: 'Schema Created' },
    { value: 'SchemaDefinitionUpdated', label: 'Schema Definition Updated' },
    { value: 'SchemaVersionPublished', label: 'Schema Version Published' },
    { value: 'SchemaDeprecated', label: 'Schema Deprecated' },
    { value: 'SchemaArchived', label: 'Schema Archived' },
  ],
  'media-lake.pipelines': [
    { value: 'PipelineCreated', label: 'Pipeline Created' },
    { value: 'PipelineDeployed', label: 'Pipeline Deployed' },
    { value: 'PipelineUndeployed', label: 'Pipeline Undeployed' },
    { value: 'ExecutionStarted', label: 'Execution Started' },
    { value: 'ExecutionCompleted', label: 'Execution Completed' },
    { value: 'ExecutionFailed', label: 'Execution Failed' },
    { value: 'PipelineTriggerRequested', label: 'Pipeline Trigger Requested' },
    { value: 'TamsDerivedSourceCreated', label: 'TAMS Derived Source Created' },
  ],
  'media-lake.search': [
    { value: 'SearchIndexUpdated', label: 'Search Index Updated' },
    { value: 'SearchIndexRebuilt', label: 'Search Index Rebuilt' },
  ],
  'media-lake.audit': [{ value: 'AuditEventLogged', label: 'Audit Event Logged' }],
  // Published by the fan-out-events node ("Publish Event per Item"), one per list item
  // (shared_utilities.fan_out_events). One detail-type for every topic: a consuming
  // trigger narrows to its topic with `detail_filter` ({"topic": ["speaker-clips"]}).
  'media-lake.fanout': [{ value: 'FanOutItem', label: 'Fan-out Item' }],
  // Review events start a run only when the review names one asset (the event then
  // carries `asset_id` and `ref`). A review that opened this pipeline never starts it.
  'media-lake.reviews': [
    { value: 'ReviewCreated', label: 'Review Created' },
    { value: 'ReviewSubjectDecided', label: 'Review Subject Decided' },
    { value: 'ReviewChangesRequested', label: 'Review Changes Requested' },
    { value: 'ReviewSlaBreached', label: 'Review SLA Breached' },
  ],
  'media-lake.users': [
    { value: 'UserCreated', label: 'User Created' },
    { value: 'UserUpdated', label: 'User Updated' },
    { value: 'UserDeleted', label: 'User Deleted' },
    { value: 'UserRoleChanged', label: 'User Role Changed' },
  ],
};

# Event Contracts

* [Event contract: ArchiveRetrievalCompleted](archive-retrieval-completed.md) - A retrieval completed: the representation is readable until restore_expiry.
* [Event contract: ArchiveRetrievalExpired](archive-retrieval-expired.md) - A retrieved copy expired: S3 dropped the readable copy and the representation is offline again.
* [Event contract: ArchiveRetrievalStarted](archive-retrieval-started.md) - A retrieval was accepted: an offline representation's bytes are being made readable for a number of days at a retrieval speed.
* [Event contract: AssetMetadataUpdated](asset-metadata-updated.md) - Emitted by the Asset Service (the scope owner — never the pipeline) when a new MetaVersion is written to an asset-scoped namespace.
* [Event contract: AssetReclassified](asset-reclassified.md) - An asset's exclusive-axis value changed after ingest.
* [Event contract: AssetSourceRenditionsChanged](asset-source-renditions-changed.md) - Emitted by the Asset Service when a watched source's renditions snapshot changed (PUT /assets/{id}/source-renditions, backend/src/assets/api/routes/manage_source_renditions.py), or when a derived asset's own store Source was attached as...
* [Event contract: AssetStorageClassChanged](asset-storage-class-changed.md) - The S3 connector Worker saw an object's storage class change: a lifecycle rule transitioned it (transitionSource lifecycle) or Intelligent-Tiering moved its access tier (transitionSource intelligent_tiering).
* [Event contract: BatchSettled](batch-settled.md) - Every run of a batch (an Asset Bin action) has reached a terminal state.
* [Event contract: BlockArchived](block-archived.md) - A block lineage moved `deprecated -> archived`, which is terminal; no new majors may be drafted on it (SCHEMA-064).
* [Event contract: BlockDeprecated](block-deprecated.md) - A block lineage moved `active -> deprecated`; no new majors may be drafted on it (SCHEMA-064), existing majors keep resolving.
* [Event contract: BlockSettingsUpdated](block-settings-updated.md) - Emitted when a block's index flags, loose-blob switch or applies-to change in place, with the block's new `publish_seq`.
* [Event contract: BlockVersionArchived](block-version-archived.md) - A major moved `deprecated -> archived`, which is terminal.
* [Event contract: BlockVersionDeprecated](block-version-deprecated.md) - A major moved `active -> deprecated`.
* [Event contract: BlockVersionPublished](block-version-published.md) - Emitted when a block major moves `draft -> active`.
* [Event contract: EffectiveStorageClassChanged](effective-storage-class-changed.md) - A per-Location storage change (class, status or delete marker) recomputed the representation's and the asset's effective_storage_class / effective_storage_status rollups.
* [Event contract: EntityMetadataUpdated](entity-metadata-updated.md) - Emitted by the Entity Service (the scope owner — never the pipeline) when a new MetaVersion is written to an entity-scoped namespace.
* [Event contract: EntityViewArchived](entity-view-archived.md) - Emitted by the entity-views API when a published view's ACTIVE pointer is atomically removed — the type re-resolves down the tenant -> platform -> fallback view-resolution ladder afterwards.
* [Event contract: EntityViewPublished](entity-view-published.md) - Emitted by the entity-views API when a View Definition version is published — the VERSION#{n} mint + ACTIVE pointer swap landed atomically.
* [Event contract: EntityViewRolledBack](entity-view-rolled-back.md) - Emitted by the entity-views API when a prior published version is re-promoted as the ACTIVE snapshot.
* [Event contract: FacePurgeRequested](face-purge-requested.md) - Published by PUT /entities/settings/faces when a tenant's face switch leaves persistent; the identity erasure worker deletes the tenant's enrolled faces.
* [Event contract: IdentityNameScanRequested](identity-name-scan-requested.md) - Published by the name-variant scan route; the identity resolution worker proposes every name-variant pair and never merges.
* [Event contract: IdentityProposalApplyFailed](identity-proposal-apply-failed.md) - Published when a reviewer's identity decision cannot be applied; the Reviews service closes or re-opens the item.
* [Event contract: IdentityProposalClosed](identity-proposal-closed.md) - Published when an identity proposal is decided, expired, purged or its subject erased; the Reviews service cancels the item if it is still open.
* [Event contract: IdentityProposalOpened](identity-proposal-opened.md) - Published by the entities proposal outbox when an identity proposal is written; the Reviews service opens one identity.proposal item for it.
* [Event contract: MetadataAliasUpdated](metadata-alias-updated.md) - Emitted by the scope owner (Asset / Entity — Collections deferred; never the pipeline) when a MetaVersion alias moves: a candidate is promoted to production, or production is rolled back.
* [Event contract: NodeRunCompleted](node-run-completed.md) - Emitted by the node middleware when a middleware-wrapped node invocation finishes (succeeded, failed, or reused).
* [Event contract: NodeRunStarted](node-run-started.md) - Emitted by the node middleware when a middleware-wrapped node invocation begins.
* [Event contract: RepresentationRegistered](representation-registered.md) - Emitted by the Asset Service when a representation is registered — the first source_original at ingest, or any later derived variant (proxy/mezzanine/thumbnail) via POST /v1/assets/{id}/representations.
* [Event contract: StorageTierBulkCompleted](storage-tier-bulk-completed.md) - Every item of a bulk placement request reached a terminal outcome (completed, already in class, refused, failed or stalled).
* [Event contract: StorageTierChanged](storage-tier-changed.md) - A placement request completed: every current Location of the representation reports the target storage class.
* [Event contract: StorageTierRequestFailed](storage-tier-request-failed.md) - A placement or retrieval request failed: the connector Worker reported an S3 error (AccessDenied, NoSuchKey, InvalidObjectState ...) or the sweep found nothing restoring past the estimated wait.
* [Event contract: StorageTierRequested](storage-tier-requested.md) - A placement request was accepted: one representation's bytes will move to another S3 storage class.
* [Event contract: TamsDerivedSourceCreated](tams-derived-source-created.md) - Emitted by the derived-source-write pipeline node (source media-lake.pipelines) when it first creates a derived asset's own store Source in the TAMS store: a metadata-only Source whose flows' segments reference the origin's existing...
* [Event contract: TamsFlowCreated](tams-flow-created.md) - A flow in the watched source's scope was created in the store (flows/created).
* [Event contract: TamsFlowDeleted](tams-flow-deleted.md) - A flow in the watched source's scope was deleted in the store (flows/deleted).
* [Event contract: TamsFlowSegmentsAdded](tams-flow-segments-added.md) - New media on one of the watched source's playing flows: a flows/segments_added delivery, a poll, or the webhook-mode missed-segment sweep (at most one per source per poll).
* [Event contract: TamsFlowSegmentsDeleted](tams-flow-segments-deleted.md) - Media left one of the watched source's playing flows (store retention or a delete).
* [Event contract: TamsFlowUpdated](tams-flow-updated.md) - A flow in the watched source's scope was updated in the store (flows/updated).
* [Event contract: TamsRenditionsRefreshDue](tams-renditions-refresh-due.md) - The tick found the watched source's renditions snapshot older than renditionRefreshMinutes.
* [Event contract: TamsSourceCreated](tams-source-created.md) - A Source in the watched source's scope was created in the store (sources/created).
* [Event contract: TamsSourceDeleted](tams-source-deleted.md) - A Source in the watched source's scope was deleted in the store (sources/deleted).
* [Event contract: TamsSourceIdle](tams-source-idle.md) - The tick saw no new media on the watched source for the quiet window (quiet) or for completeAfterSeconds (complete).
* [Event contract: TamsSourceUpdated](tams-source-updated.md) - A Source in the watched source's scope was updated in the store (sources/updated).
* [Event contract: TamsSourceWatched](tams-source-watched.md) - The connector registered a watched source's asset (a watch).
* [Event contract: TenantCreated](tenant-created.md) - A tenant was created.
* [Event contract: TenantDeletionRequested](tenant-deletion-requested.md) - The cascade-erasure contract event: every domain holding tenant-scoped data erases its own TENANT# partition on this.

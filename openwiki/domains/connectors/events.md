---
type: Domain Reference
title: Connectors events
description: The events the Connectors service and its Workers publish, the events and triggers it consumes, and how each is delivered.
status: draft
owners:
- media-platform
sources:
- id: connectors-events
  title: backend/src/connectors/domain/events.py
  resource: ../../../backend/src/connectors/domain/events.py
- id: lifecycle-events
  title: backend/src/connectors/domain/lifecycle_events.py
  resource: ../../../backend/src/connectors/domain/lifecycle_events.py
- id: api-events
  title: backend/src/connectors/api/events.py
  resource: ../../../backend/src/connectors/api/events.py
- id: connector-outbox
  title: backend/src/connectors/infra/connector_outbox.py
  resource: ../../../backend/src/connectors/infra/connector_outbox.py
- id: outbox-sweep
  title: backend/src/connectors/workers/outbox_sweep/handler.py
  resource: ../../../backend/src/connectors/workers/outbox_sweep/handler.py
- id: s3-handler
  title: extensions/connectors/s3/1.0.0/src/handler.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/handler.py
- id: health-worker
  title: backend/src/connectors/workers/health/handler.py
  resource: ../../../backend/src/connectors/workers/health/handler.py
- id: version-retention
  title: backend/src/connectors/domain/version_retention.py
  resource: ../../../backend/src/connectors/domain/version_retention.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Connectors events

## Overview

Every event of the Connectors service has the source `media-lake.connectors`. Where an event has
a schema, the schema in `contracts/events/` is the contract, and its page under
`openwiki/contracts/` documents it. The other events are described here. The service publishes
by detail-type string; the dataclasses in `backend/src/connectors/domain/events.py` document the
names but are not the emission path, so consumers key on the wire detail-type.

Three publishers exist: the Connectors API and its workers, the connector Worker of each
connector, and the lifecycle outbox. The API and workers send a camelCase envelope (`version`
`2.0`, `eventId`, `tenantId`, `correlationId`, `timestamp`, `performedBy`) with the platform's
snake_case envelope (`event_id`, `correlation_id`, `performed_by`) carrying the same values. A
Worker's detail keys are snake_case, and the trigger envelope inside keeps its camelCase keys.

## Delivery

- **Lifecycle events use an outbox.** `ConnectorCreated`, `ConnectorUpdated`,
  `ConnectorEnabled`, `ConnectorDisabled` and `ConnectorDeleted` are recorded in the
  `connector-outbox` table in the same transaction as the change. The route publishes them after
  the commit and clears each row once the bus accepts it. A refused or unsent event keeps its
  row. A sweep runs every minute and publishes what remains. A republished event keeps its
  `event_id`, so consumers deduplicate on it. Delivery is at least once.
- **Other API events are best effort.** A failed publish is logged and does not fail the request.
- **Worker events** are published after the registration or the S3 write they describe. On an
  EventsV2 bus each event is grouped per connector, and a redelivery of the same S3 event carries
  the same deduplication id, so a pipeline starts once. A publish failure is logged and does not
  fail the record.
- **Ordering.** A consumer of the lifecycle events applies one only when its `config_rev` is newer
  than the one it holds.
- Alarms fire on a stuck outbox row, on a row older than 15 minutes and on sweep errors. See
  [overview](overview.md#operations).

## Emitted events

### Connector service

| Event | Published when | Contract |
|---|---|---|
| `ConnectorCreated` | A connector is created, including the managed intake seed. | `connector-created` |
| `ConnectorUpdated` | A connector's configuration changes, or the seed refreshes the managed connector. | `connector-updated` |
| `ConnectorEnabled` | A connector is resumed, or the connectivity gate activates it. | `connector-enabled` |
| `ConnectorDisabled` | A connector is paused, or the connectivity gate leaves it inactive. | `connector-disabled` |
| `ConnectorDeleted` | A connector is deleted, after its resources are removed. | `connector-deleted` |
| `ConnectorSyncStarted` | A manual sync starts. | none |
| `ConnectorSyncCancelled` | A sync is cancelled through the API. | none |
| `ConnectorExternalIdRotated` | An external id is rotated. | none |
| `ConnectorVersionPublished` | A Worker version is published through the API. | none |
| `ConnectorVersionUpgraded` | A connector's Worker is upgraded. | none |
| `ConnectorVersionRolledBack` | A connector's Worker is rolled back. | none |
| `ConnectorVersionRetentionChanged` | A connector's effective version retention changes. | none |
| `ConnectorHealthChanged` | A health alarm moves a connector's status, or an integration it uses loses or regains its sign-in (`newState` `RECONNECT` or `OK`; see [health](health.md#integration-authorization)). | none |

The lifecycle events carry the connector's whole state after the change: `connector_id`,
`tenant_id`, `config_rev`, `connector_type`, `name`, `status`, `ingest_state`
(`enabled`, `paused` or `deleted`), `storage`, `upload_permission`, `prefix_filter` and `tiering`, where the storage, upload permission and filter come from the record's `config`,
plus the camelCase `connectorId`, `tenantId` and `performedBy`. A delete adds `deletion_mode`,
`mode` and `deleted_at`. `ConnectorUpdated` adds `updated_fields`. A status change made by the
connectivity gate adds `reason: connectivity`. Credentials are never included.

`ConnectorVersionRetentionChanged` carries `connector_id`, `tenant_id`, `previous`, `current` and
`trigger`: `connector_change`, `sync` or `scheduled`. The API, the sync engine and the liveness
probe publish it.

`ConnectorSyncCompleted` and `ConnectorSyncFailed` are defined in `domain/events.py` and appear in
the queue-statistics rule's pattern and in the connector event trigger node, but no code
publishes them. A sync's end is visible in its job and history rows.

### Connector Worker

| Event | Published when | Contract |
|---|---|---|
| `ObjectIngested` | A registration brings new content into the catalog. | none |
| `ObjectIngestStarted` | A multipart upload's first part registers a new asset. | none |
| `ObjectPartReceived` | A later part of such an upload arrives. | none |
| `ObjectIngestCompleted` | The upload completes and the asset is finalized. | none |
| `ObjectIngestAborted` | The upload is aborted after its first part registered an asset. | none |
| `GroupingCandidateDetected` | A registered object belongs to a multi-file set. | none |
| `AssetDeleted` | An object is deleted for good, or an upload is aborted. | none |
| `AssetFileDeleteMarkerCreated` | A delete marker hides an object. | none |
| `AssetFileRestored` | An object becomes visible again after a delete marker is removed. | none |
| `AssetVersionRemoved` | A registered object version is removed permanently. | none |
| `AssetRestoreInitiated` | A restore from an archive class starts. | none |
| `AssetRestoreCompleted` | A restored copy becomes readable. | none |
| `AssetRestoreExpired` | A restored copy expires. | none |
| `AssetStorageClassChanged` | A lifecycle rule or Intelligent-Tiering moves an object. | `asset-storage-class-changed` |
| `AssetTagsSynced` | Object tags are added or removed. | none |
| `AssetVersionRestoreFailed` | Restoring an older version by copy failed. | none |
| `StorageTierRequestFailed` | A tiering or retrieval command failed. | `storage-tier-request-failed` |
| `StorageTierRetrievalDowngraded` | S3 refused an `Expedited` retrieval and it ran as `Standard`. | none |

Every Worker event carries `connector_id`, `tenant_id` and the Worker's `version`.
`ObjectIngested` carries the asset id, the storage location, size, `asset_type`, `asset_sub_type`,
`mime_type`, `ingest_phase` (`ingested` or `finalized`), `decision`, `object_version_id`, and the
trigger envelope. When the registration returns a representation and version, the event also
carries `representation_id` and `representation_version_id`, and the envelope pins them. The
start, part, completion and abort events carry `asset_id`, `storage_location` and `upload_id`,
with `ingest_phase` and `ingest_status`. `ObjectIngestStarted` adds `decodable_from_start`, and
`ObjectPartReceived` adds `part_number`, `size` and `etag`. A pipeline trigger can select
`ObjectIngested`, `ObjectIngestStarted` and `ObjectIngestCompleted`. The details are in
[ingest](ingest.md).

### Realtime message

The queue-statistics sampler publishes `connector.queue_stats` on the channel
`connectors:tenant:{tenantId}` through the realtime transport. It is not an event-bus event. See
[health](health.md#queue-statistics).

The provisioning worker (and the stalled-run sweep) publish `connector.provisioning` on the same
channel, coalesced by connector id: `{connectorId, status, state, step, totalSteps, stepKey,
stepKeys, updatedAt, error?}`. See [provisioning](provisioning.md#provisioning-progress).

## Consumed events

| Input | Source | Handled by | Effect |
|---|---|---|---|
| S3 events, matched by each connector's route | `aws.s3` | The connector Worker | Registers, updates or marks objects. See [routing](routing.md). |
| `ObjectIngested`, `ConnectorSyncStarted`, `ConnectorSyncCompleted`, `ConnectorSyncFailed`, `ConnectorSyncCancelled` | `media-lake.connectors` | Queue-statistics sampler, through its queue | Samples the connector's queue depths. |
| `DlqEventEscalated`, `DlqEventReplayed`, `DlqEventDiscarded` | The platform dead-letter inbox | Queue-statistics sampler, through its queue | Samples the connector's queue depths. |
| CloudWatch alarm state changes | The connector health topic | Health worker | Sets the connector's status. |
| `IntegrationAuthorizationLost`; `CredentialRotated` with `reason` `oauth_sign_in` | `media-lake.integrations` | Integration authorization worker | Sets or clears `authorization` on the tenant's connectors that use the integration. See [health](health.md#integration-authorization). |
| `TenantDeletionRequested` | `media-lake.tenants` | Tenant erasure worker, through its queue | For every connector of the tenant, runs the teardown a connector delete runs (queue, dead-letter queue, role, worker function, mappings, rule, schedules, alarm, and Media Lake's own configuration on the bucket), then deletes the tenant's connector rows, storage registries, human-review rows and sync-job rows, and publishes `TenantDataErased` with `domain` set to `connectors`. Before each teardown it runs the type's own `cleanup` (a Box connector's webhooks in the customer's Box account), as a connector delete does ([Cleanup during tenant erasure](lifecycle.md#cleanup-during-tenant-erasure)); a create still provisioning is waited for ([A create still provisioning](provisioning.md#a-create-still-provisioning-during-erasure)). A resource that could not be deleted fails the record. Objects in a connector bucket are never read or deleted. |

`contracts/consumers.json` registers the Connectors domain as the producer of the five lifecycle
contracts, with a conformance test that validates every event the API records, and registers the
Assets storage-root projection as their consumer. It also registers the integration authorization
worker as the consumer of `IntegrationAuthorizationLost` and the producer of
`IntegrationReconnectRequired`, which the notifications service consumes.

## Related

- [Overview](overview.md)
- [Connector lifecycle](lifecycle.md)
- [Ingest](ingest.md)
- [Health and monitoring](health.md)
- [Architecture](architecture.md)
- [Assets events](../assets/events.md)

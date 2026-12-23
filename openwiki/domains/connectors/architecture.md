---
type: Domain Reference
title: Connectors architecture
description: The components of the Connectors service, what triggers each function, the stores and queues it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-connectors
sources:
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
- id: connector-table-construct
  title: infra/constructs/data/connector_table.py
  resource: ../../../infra/constructs/data/connector_table.py
- id: sync-job-table-construct
  title: infra/constructs/data/sync_job_table.py
  resource: ../../../infra/constructs/data/sync_job_table.py
- id: event-outbox-construct
  title: infra/constructs/data/event_outbox.py
  resource: ../../../infra/constructs/data/event_outbox.py
- id: connector-versioning-construct
  title: infra/constructs/domain/connector_versioning.py
  resource: ../../../infra/constructs/domain/connector_versioning.py
- id: connectors-api-handler
  title: backend/src/connectors/api/handler.py
  resource: ../../../backend/src/connectors/api/handler.py
- id: connectors-workers
  title: backend/src/connectors/workers
  resource: ../../../backend/src/connectors/workers
- id: connectors-domain
  title: backend/src/connectors/domain
  resource: ../../../backend/src/connectors/domain
- id: connectors-infra
  title: backend/src/connectors/infra
  resource: ../../../backend/src/connectors/infra
- id: domain-layer
  title: layers/domain-connectors
  resource: ../../../layers/domain-connectors
- id: s3-connector
  title: extensions/connectors/s3
  resource: ../../../extensions/connectors/s3
provenance:
  extracted:
  - '59 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '9 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: injected_publisher, private_publish_helper, custom_event_publisher, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: ConnectorSyncCancelled, ConnectorSyncCompleted, ConnectorSyncFailed, ConnectorSyncStarted, CredentialRotated, IntegrationAuthorizationLost, ObjectIngested, TenantDeletionRequested.'
  - '6 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Connectors service.
---

# Connectors architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Connectors API function]
    api --> table[(connectors table)]
    api --> outbox[(connector-outbox table)]
    api --> versions[(connector-versions table)]
    api --> prov[Provisioning worker]
    prov --> perconn[Per-connector resources]
    outbox --> sweep[Outbox sweep]
    sweep --> bus{{Event bus}}
    api --> bus
    api --> engine[Sync engine]
    engine --> batch[S3 Batch Operations]
    batch --> intake[Per-sync intake function]
    intake --> work[[sync-work queue]]
    work --> consumer[Sync consumer]
    consumer --> relayq[[sync-relay queue]]
    relayq --> relay[Sync relay]
    relay --> ingestq[[Connector ingestion queue]]
    s3[(Customer bucket)] --> ingestq
    ingestq --> worker[Connector Worker]
    worker --> hr[(Human Review table)]
    worker --> bus
    worker --> csq[[checksum-compute queue]]
    csq --> csw[Checksum worker]
    probe[Liveness probe] --> table
    bus --> statsq[[queue-stats queue]]
    statsq --> sampler[Queue-stats sampler]
    alarm[Connector alarms] --> topic[connector-health topic]
    topic --> health[Health worker]
    health --> table
```

The diagram shows the Connectors API and its control path, the data path from a bucket to a
Worker, the sync pipeline, and the monitoring workers that read and write the connectors table.

The stack is `ConnectorServiceStack`. It owns the connectors, Human Review, sync job and outbox
tables, the shared queues, the shared functions and the API function. The connector build stack
owns the version catalog table and writes into the shared `artifacts` bucket (CoreStack), which
the API reaches by its deterministic name. The Worker of each connector is not part of the stack: the Connectors API creates it
at runtime, and the Deprovision service removes what teardown missed.

The API function's code is one bundle served by two entry points. `handler.handler` answers
`/connectors` requests. `provisioning_worker.handler` provisions a connector asynchronously and
shares the API function's role, so the two cannot disagree about permissions. The domain and
infrastructure code of the service is packaged once as the `domain-connectors` layer, and every
connector function excludes its own copies of `domain/` and `infra/`.

## Functions

| Function | Trigger | Profile | Purpose |
|---|---|---|---|
| `ConnectorsApi` | API Gateway, `/connectors` | API, 35 seconds | Every connector route. |
| `connector-provisioning` | Asynchronous invocation by the seed custom resource, or by an operator | Background, 5 minutes | Provisions a connector's resources; refreshes an existing role. |
| `connector-seed-intake` | CloudFormation custom resource | 1 minute | Invokes the provisioning worker to seed the managed intake connector. |
| `connector-sync-engine` | Asynchronous invocation by the start-sync route | Heavy, 15 minutes | Creates the sync job and the S3 Batch Operations job. |
| Sync intake | S3 Batch Operations, one function per sync | 60 seconds, 256 MB | Puts each listed object on the work queue. |
| `connector-sync-processor` | SQS event source on `sync-work`; S3 Batch Operations in chunk mode | One vCPU, 5 minutes | Looks objects up and relays the missing ones. |
| `connector-sync-relay` | SQS event source on `sync-relay`, batch 10, window 5 seconds | 35 seconds, reserved concurrency 5 | Forwards objects to connector queues. |
| `connector-sync-retry` | Asynchronous invocation by the retry route, and by itself | Heavy, 15 minutes | Requeues a sync's failed objects. |
| `connector-sync-completion` | Schedule, every minute | Background, 5 minutes | Closes finished syncs. |
| `connector-health-transition` | SNS subscription on the connector health topic | Background, 5 minutes | Sets connector status from alarms. |
| `connector-liveness-probe` | Schedule, every five minutes | Background, 5 minutes | Verifies delivery, stamps signals, re-filters routes. |
| `connector-queue-stats` | SQS event source on `connector-queue-stats`, batch 25, window 1 second | 35 seconds, 1,024 MB | Samples queue depths and publishes them. |
| `connector-checksum-compute` | SQS event source on `checksum-compute`, batch 1 | Heavy, 15 minutes | Computes CRC64NVME digests. |
| Connector outbox sweep | Schedule, every minute | Background, 5 minutes | Publishes lifecycle events the API did not. |
| Connector Worker | SQS event source on the connector's ingestion queue, batch 10 | 1,024 MB, 300 seconds | Registers objects. One per connector, created at runtime. |

The sync relay, the sync processor and the outbox sweep share one execution role, so the stack's
role count stays within its ceiling.

## Queues and topics

| Resource | Purpose | Settings |
|---|---|---|
| `sync-relay` | Objects bound for connector queues. | Visibility 60 seconds, retention 14 days, 5 receives. |
| `sync-work` | One message per object a sync lists. | Visibility 30 minutes, retention 14 days, 3 receives. |
| `connector-queue-stats` | Triggers for the sampler. | Visibility 60 seconds, retention 10 minutes. |
| `checksum-compute` | Hash requests, continuations and held versions. | Visibility 16 minutes, retention 14 days, 5 receives. |
| `connector-route-dlq` | EventsV2 delivery failures. | A managed dead-letter queue, only where EventsV2 is available. |
| `connector-health` topic | Receives connector alarms. | Encrypted with the core key. |

Each of the first four queues has a dead-letter queue, an alarm on its depth, and an escalator
subscription. A resource policy on the statistics queue lets each connector's classic rule send
to it. Each connector's ingestion queue and dead-letter queue are created at runtime.

## Stores

| Store | Purpose |
|---|---|
| `connectors` table | Connector items, sync history, storage registry items, idempotency items and runtime resource records. |
| `connector-human-review` table | Failed-object items and breaker snapshots, with a 90-day expiry. |
| `connector-sync-jobs` table | Sync jobs, failed objects and retry runs. |
| `connector-outbox` table | Lifecycle events waiting for publication. |
| `connector-versions` table | The Worker version catalog. |
| `connector-sync/` prefix of the `reports` bucket | Generated manifests, chunk files and failed-task reports, expired after 30 days. The sync roles hold only the `sync-manifests/` and `sync-reports/` prefixes they use. |
| `artifacts` bucket, `connectors/` prefix | Worker artifacts, shared with the layer, node Lambda and node content builds under their own prefixes. CoreStack owns the bucket, and it is versioned. |

See the [overview](overview.md#data-model) for keys and relationships.

## Code layout

| Path | Contents |
|---|---|
| `backend/src/connectors/api` | The API function: handler, routes, models, repository, provisioner, provisioning flow, gateways. |
| `backend/src/connectors/domain` | Pure rules: events, tiering, routing, health, traces, storage identity, retention. No AWS imports. |
| `backend/src/connectors/infra` | AWS adapters shared through the layer: satellite directory, routes, outbox, queue statistics, sync gateways. |
| `backend/src/connectors/workers` | The shared functions listed above. |
| `extensions/connectors/s3/{version}` | The S3 Worker package. |

Modules with no caller in deployed code: `domain/dlq_bulk.py`,
the `CrossAccountConnectorProvisioner` class of
`infra/cross_account_connector.py`, and `restore_status_from_head` in `domain/explorer.py`.

## Related

- [Overview](overview.md)
- [Provisioning](provisioning.md)
- [Sync](sync.md)
- [Health and monitoring](health.md)
- [Events](events.md)
- [API](api.md)

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (59 routes, verified from decorators)

- **GET** (28): `/connectors`, `/connectors/<connector_id>`, `/connectors/<connector_id>/debug/invocations`, `/connectors/<connector_id>/debug/trace`, `/connectors/<connector_id>/dlq/summary`, `/connectors/<connector_id>/explorer/objects`, `/connectors/<connector_id>/explorer/registration`, `/connectors/<connector_id>/health`, `/connectors/<connector_id>/metrics`, `/connectors/<connector_id>/setup`, `/connectors/<connector_id>/setup/template`, `/connectors/<connector_id>/sources`, `/connectors/<connector_id>/sources/available`, `/connectors/<connector_id>/stats`, `/connectors/<connector_id>/storage-root`, `/connectors/<connector_id>/sync`, `/connectors/<connector_id>/sync/<job_id>`, `/connectors/<connector_id>/sync/<job_id>/batch`, `/connectors/<connector_id>/sync/<job_id>/failures`, `/connectors/<connector_id>/sync/<job_id>/failures/summary`, `/connectors/<connector_id>/sync/<job_id>/logs`, `/connectors/<connector_id>/sync/<job_id>/pipeline`, `/connectors/<connector_id>/version-status`, `/connectors/available-buckets`, `/connectors/catalog`, `/connectors/metrics/summary`, `/connectors/storage-roots`, `/connectors/sync-consumer`
- **POST** (24): `/connectors`, `/connectors/<connector_id>/asset-updates/retry`, `/connectors/<connector_id>/disable`, `/connectors/<connector_id>/enable`, `/connectors/<connector_id>/explorer/folders`, `/connectors/<connector_id>/provision`, `/connectors/<connector_id>/restore-object`, `/connectors/<connector_id>/rollback`, `/connectors/<connector_id>/rotate-external-id`, `/connectors/<connector_id>/setup/check`, `/connectors/<connector_id>/setup/secret`, `/connectors/<connector_id>/sources/<source_ref>/read`, `/connectors/<connector_id>/sources/<source_ref>/republish`, `/connectors/<connector_id>/sources/<source_ref>/sync`, `/connectors/<connector_id>/sync`, `/connectors/<connector_id>/sync/<job_id>/cancel`, `/connectors/<connector_id>/sync/<job_id>/failures/retry`, `/connectors/<connector_id>/sync/<job_id>/report`, `/connectors/<connector_id>/test`, `/connectors/<connector_id>/tier-object`, `/connectors/<connector_id>/upgrade`, `/connectors/<connector_id>/webhook/activate`, `/connectors/<connector_id>/webhook/rotate`, `/connectors/versions`
- **PUT** (3): `/connectors/<connector_id>/sources/<source_ref>`, `/connectors/<connector_id>/sources/<source_ref>/scope`, `/connectors/sync-consumer`
- **PATCH** (2): `/connectors/<connector_id>`, `/connectors/<connector_id>/explorer/prefixes`
- **DELETE** (2): `/connectors/<connector_id>`, `/connectors/<connector_id>/sources/<source_ref>`

## Events

Defined in `domain/events.py` (9): `ConnectorCreated`, `ConnectorUpdated`, `ConnectorDeleted`, `ConnectorHealthChanged`, `ConnectorSyncStarted`, `ConnectorSyncCompleted`, `ConnectorSyncFailed`, `ConnectorSyncCancelled`, `TenantDataErased`.

No direct `publish_event(Class(...))` call was found.

> Emission also uses indirection (injected_publisher, private_publish_helper, custom_event_publisher, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `connector-created`, `connector-deleted`, `connector-disabled`, `connector-enabled`, `connector-updated`, `integration-authorization-lost`, `integration-reconnect-required`, `tenant-deletion-requested`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`ConnectorSyncCancelled`, `ConnectorSyncCompleted`, `ConnectorSyncFailed`, `ConnectorSyncStarted`, `CredentialRotated`, `IntegrationAuthorizationLost`, `ObjectIngested`, `TenantDeletionRequested`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (6)

`checksum_compute`, `health`, `integration_authorization`, `liveness_probe`, `outbox_sweep`, `queue_stats`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (48)

`box_watch`, `breaker_state`, `connectivity`, `crc64nvme`, `declaration`, `deletion_disposition`, `dlq_bulk`, `events`, `explorer`, `external_id_rotation`, `force_delete`, `hash_outcomes`, `human_review`, `ingest_mode`, `integration_authorization`, `integration_checks`, `integration_fit`, `invocations`, `keys`, `lifecycle_events`, `liveness`, `naming`, `poll_interval`, `prefix_scope`, `profile_context`, `provisioning`, `published_events`, `queue_stats`, `role_policies`, `route_refilter`, `s3_grants`, `satellite_mapping`, `setup_check`, `setup_secret`, `setup_template`, `setup_view`, `sources`, `storage_blocks`, `storage_identity`, `sync_engine`, `sync_keys`, `sync_monitor`, `sync_pipeline`, `tiering`, `trace`, `version_retention`, `webhook_lifecycle`, `worker_settings`

## shared_utilities imports (AST)

`(root)`, `custom_tags`, `dynamo_utils`, `error_taxonomy`, `event_constants`, `events`, `exceptions`, `health`, `health_gauge`, `health_route`, `http_client`, `http_exceptions`, `live_sources`, `live_sources.clock`, `live_sources.metrics`, `models`, `outbox`, `pagination`, `parameters`, `runtime_network`, `runtime_registry`, `sdk_retry`, `service_signing`, `service_urls`, `sqs_send`, `tams`, `trace_capture`
<!-- generated:facts:end -->

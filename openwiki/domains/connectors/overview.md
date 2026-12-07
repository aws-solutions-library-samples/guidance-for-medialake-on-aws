---
type: Domain Overview
id: domain-connectors
title: Connectors
description: The Connectors service watches customer storage, provisions a Worker per connector, registers new objects with the Assets service, and reports connector health.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-connectors
sources:
- id: backend-src-connectors
  title: backend/src/connectors
  resource: ../../../backend/src/connectors
- id: connectors-api-handler
  title: backend/src/connectors/api/handler.py
  resource: ../../../backend/src/connectors/api/handler.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
- id: connector-table-construct
  title: infra/constructs/data/connector_table.py
  resource: ../../../infra/constructs/data/connector_table.py
- id: s3-connector
  title: extensions/connectors/s3/1.0.0/src/handler.py
  resource: ../../../extensions/connectors/s3/1.0.0/src/handler.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Connectors

## Purpose

The Connectors service connects Media Lake to storage that holds media. A connector watches one
S3 bucket, or one prefix of it, and reports every object that appears, changes or disappears to
the Assets service. For each connector the service provisions a dedicated Worker: a Lambda
function with its own queue, event route, dead-letter queue, alarm and least-privilege role. The
service also runs bulk syncs of existing objects, moves bytes between storage classes on the
Assets service's behalf, and reports the health of every connector.

## Responsibilities

The service owns:

- the connector record: creation, configuration, pause and resume, deletion and storage identity;
- provisioning and teardown of each connector's Worker and its AWS resources, in this account or
  in a satellite account;
- the lifecycle events that describe every change to a connector, and the storage-root
  snapshots built from them;
- the S3 connector Worker that classifies objects and registers them;
- full syncs of a bucket, their failure lists and the shared sync consumer;
- storage tiering settings, the lifecycle rules Media Lake writes into a bucket, and the Worker
  commands that tag, copy or restore objects;
- the Worker version catalog and the upgrade and rollback of a deployed Worker;
- connector health, queue statistics, metrics, the Explorer and the Debug Console.

It does not own:

| Concern | Owner |
|---|---|
| Assets, representations, locations and duplicate decisions | [Assets](../assets/overview.md) |
| Satellite accounts and Regions | [Config](../config/overview.md) |
| Pipelines that start from `ObjectIngested` | [Pipelines](../pipelines/overview.md) |
| The failed-message inbox that receives dead-letter queue messages | [Platform operations](../platform_ops/overview.md) |
| Deleting runtime resources when a deployment is removed | [Deprovision](../deprovision/overview.md) |
| Browser uploads into the managed intake bucket | [Uploads](../uploads/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Connector | A record that binds a tenant to one storage location. Its `config` holds the settings that its connector type declares. |
| Storage identity | For an S3 connector, the bucket, Region, account, prefix, access role and upload permission settings, and the ownership. The settings that name them are immutable. |
| Worker | The per-connector Lambda function that reads storage events from the connector's queue and registers objects. |
| Connector type | A kind of connector, such as `s3`. Each type has a published Worker package whose template declares the type's settings and capabilities. See [provisioning](provisioning.md#connector-types-and-declared-settings). |
| Ownership | `customer` for a bucket someone else owns, `managed` for the bucket the platform deploys for uploads. |
| Upload permission | The S3 setting `uploadPermission`: `read_only` or `read_write`. It decides whether the Worker role may write to the bucket. |
| Route | The EventBridge rule or the EventsV2 subscribers that deliver a bucket's S3 events to the connector's queue. |
| Satellite | A customer account and Region in which a connector's resources run. See [satellite Regions](../../concepts/satellite-regions.md). |
| `config_rev` | A revision number that increases with every operator change to a connector. |
| Sync | A run that lists every object in a connector's scope and registers those the catalog lacks. |
| Human Review item | A record of an object whose registration failed permanently. |
| Storage root | The Assets service's view of a connector's storage, identified by the connector's id. |
| Tiering | The opt-in that lets Media Lake write lifecycle rules into a bucket so objects can move to colder classes. |

## Architecture

```mermaid
flowchart LR
    s3[(Customer bucket)] -- S3 events --> route{{Event route}}
    route --> q[[Ingestion queue]]
    q --> worker[Connector Worker]
    worker -- register --> assets[Assets API]
    worker -- ObjectIngested --> bus{{Event bus}}
    worker -- terminal failures --> hr[(Human Review table)]
    ui[Callers] --> api[Connectors API]
    api --> table[(Connectors table)]
    api -- provision --> worker
    api -- outbox --> bus
    api -- start --> sync[Sync engine]
    sync --> batch[S3 Batch Operations]
    batch --> work[[Sync work queue]]
    work --> consumer[Sync consumer]
    consumer --> q
    probe[Liveness probe] --> table
    assets -- tier commands --> api
```

The diagram shows the path of an object from a bucket event through the route and queue to the
Worker, the registration with the Assets service, and the control path through the Connectors
API that provisions Workers and starts syncs.

One Lambda function serves the API under `/connectors`. Each connector adds its own Worker,
queue, dead-letter queue and role at runtime. Shared workers run the sync, health, liveness,
queue-statistics, checksum and outbox functions. See [architecture](architecture.md) for the
components and triggers, and the topic pages for each area:

- [Provisioning](provisioning.md)
- [Connector lifecycle](lifecycle.md)
- [Event routing](routing.md)
- [Ingest](ingest.md)
- [Sync](sync.md)
- [Storage tiering](tiering.md)
- [Worker versions and retention](versions.md)
- [Health and monitoring](health.md)
- [Explorer and Debug Console](explorer.md)

## Data model

A connector is one item in the `connectors` table, keyed by tenant and connector. Sync history
rows share the item's partition. A per-bucket registry item records which connectors of a tenant
watch the bucket, so two connectors cannot overlap. Sync jobs, their failed objects and the
retry run live in the sync job table. Terminal ingest failures and the Asset Service circuit
breaker state live in the Human Review table. Lifecycle events wait in the outbox table until
they are published. Worker versions live in the version catalog table.

```mermaid
erDiagram
    CONNECTOR ||--o{ SYNC_HISTORY : records
    CONNECTOR ||--o| STORAGE_REGISTRY_ENTRY : registers
    CONNECTOR ||--o{ SYNC_JOB : runs
    SYNC_JOB ||--o{ SYNC_FAILURE : lists
    CONNECTOR ||--o{ HUMAN_REVIEW_ITEM : collects
    CONNECTOR ||--o{ OUTBOX_ENTRY : announces
    CONNECTOR }o--|| VERSION_ENTRY : runs
    CONNECTOR {
        string partition_key PK "TENANT#{tenantId}#CONNECTOR#{connectorId}"
        string sort_key "INFO"
        string status "active inactive syncing error deleted"
        int config_rev "revision"
        string ownership "customer managed"
        map config "declared settings"
    }
    SYNC_HISTORY {
        string partition_key PK "connector partition"
        string sort_key "SYNC#{startedAt}"
        string status "running completed failed cancelled"
    }
    STORAGE_REGISTRY_ENTRY {
        string partition_key PK "TENANT#{tenantId}#STORAGE#{bucket}"
        string sort_key "REGISTRY"
        int rev "registry revision"
    }
    SYNC_JOB {
        string partition_key PK "JOB#{jobId}"
        string sort_key "INFO"
        string status "pending discovering processing completed failed cancelled"
    }
    SYNC_FAILURE {
        string partition_key PK "JOB#{jobId}"
        string sort_key "FAILED#{keyHash}"
        string status "failed retrying"
    }
    HUMAN_REVIEW_ITEM {
        string partition_key PK "connector partition"
        string sort_key "HUMAN_REVIEW#{failureClass}#{uriHash}"
        string status "pending replaying resolved discarded"
    }
    OUTBOX_ENTRY {
        string partition_key PK "OUTBOX#{shard}"
        string sort_key "event sort key"
    }
    VERSION_ENTRY {
        string partition_key PK "VERSION"
        string sort_key "{connectorType}#{semver}"
    }
```

The diagram shows the records the service stores and how each relates to a connector. A
sync history row and a sync job share a sync id, and the storage registry holds one entry per
bucket.

| Store | Name | Contents | Read by |
|---|---|---|---|
| `connectors` table | `{prefix}-{env}-connectors` | Connector items, `SYNC#` history, storage registry items, idempotency items, runtime resource records. `GSI1` lists a tenant, `GSI2` filters by status, `GSI3` filters by type. | Connectors API and workers |
| Sync job table | `{prefix}-{env}-connector-sync-jobs` | `JOB#` items, `FAILED#` rows, the `RUN#retry` row. `GSI1` lists jobs per connector. | Connectors API and sync workers |
| Human Review table | `{prefix}-{env}-connector-human-review` | Failed-object items, breaker snapshots. A `ttl` attribute expires an item after 90 days. | Connector Workers, Connectors API, the liveness probe |
| Outbox table | `{prefix}-{env}-connector-outbox` | Lifecycle events waiting for publication. | Outbox sweep |
| Version catalog | `{prefix}-{env}-connector-versions` | One item per published Worker version. Created by the connector build stack. | Connectors API |

A deleted connector keeps its `INFO` item with status `deleted`, so the Assets service can
repair its storage-root projection from a tombstone. The Assets service reads connector state
through the lifecycle events and the storage-root routes, never through the table.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/connectors` | [API](api.md) |
| Events published and consumed | [Events](events.md) |
| Components and triggers | [Architecture](architecture.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |
| Error codes | The error tables in each topic page, and the shared catalog in `layers/shared-utilities/python/shared_utilities/exceptions.py` |

The service's permissions are `connectors:list`, `connectors:read`, `connectors:create`,
`connectors:update`, `connectors:delete` and `connectors:sync`. Two further permissions serve
the Assets service: `connectors:tier_object` for storage-tiering commands and
`connectors:restore_object` for restoring an object version by copy. Changing the shared sync
consumer needs `platform.console:execute`, and the service health route needs
`platform.observability:read`. Pause, resume, test, upgrade, rollback, rotate, cancel, folder
and prefix routes need `connectors:update`. Retrying a sync's failed objects needs
`connectors:sync`.

The handler adds `X-RateLimit-Limit` (100 for reads, 20 for writes) and `X-RateLimit-Window`
(`1s`) to every response. It does not enforce either value.

## Configuration

Deploy-time settings in the deployment configuration:

| Block | Settings | Reference |
|---|---|---|
| `connector_sync` | Intake reserved concurrency, consumer concurrency and batching, lookup concurrency, failed-sync retention | [Sync](sync.md) |
| `asset_versions` | `default_mode`, `default_max_versions`, `match_s3_fallback_max_versions` | [Worker versions and retention](versions.md) |

Runtime configuration lives on each connector record: the declared settings in `config`, version
retention and tiering. The stack passes the API and the provisioning worker the
table names, queue ARNs, the role boundary ARN and the layer ARNs. See
[provisioning](provisioning.md#configuration).

## Dependencies

| Calls | For |
|---|---|
| Assets API | Registration (from the Worker), by-location lookups (sync, Explorer, Debug Console, checksum worker). |
| Config API | The tenant's satellites, through `GET` `/config/settings/regions`. |
| S3, SQS, Lambda, IAM, EventBridge, EventsV2, Scheduler, CloudWatch, S3 Batch Operations | Provisioning, bucket access, sync and metrics. |
| STS | Access to satellite accounts and to a connector's cross-account role. |
| DynamoDB | The stores above. |

| Called by | For |
|---|---|
| The web application | Every connector operation. |
| Assets | Storage-root snapshots, tier commands, restore-by-copy. |
| Uploads | `GET /connectors` and `GET /connectors/{connectorId}` for connector-targeted uploads. |
| Pipelines and nodes | Connector listing for node configuration. |
| The Assets storage-root reconciliation | `GET /connectors/storage-roots`. |

## Security and tenancy

- Every connector key starts with the tenant. Each route reads the tenant from the request
  context and loads the connector with it, so a connector of another tenant answers `404`.
- Two connectors of one tenant cannot watch overlapping storage. The same bucket in two tenants
  is allowed.
- Each Worker runs on its own role. A permissions boundary caps every same-account connector
  role, and the API role can create or widen a connector role only when the boundary is
  attached. See [provisioning](provisioning.md#role-boundary).
- A Worker calls the Assets API as the `connector-worker` service identity. The request carries
  a presigned `sts:GetCallerIdentity` URL inside its signature, which binds the call to the
  connector's own role and tenant.
- A cross-account connector is reached through the satellite's provisioning role with an
  external id. The external id can be rotated; the previous one stays valid for 24 hours.
- Lifecycle events and storage-root snapshots never carry credentials.
- The connectors tables use AWS-managed encryption. The queues the stack declares use
  SQS-managed encryption and accept TLS only.
- The Worker never deletes or overwrites customer objects, except the commands an operator
  requests: restore by copy, class copy and tier tag. Deleting a connector leaves the source
  objects untouched.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Connectors listed per page | 20 by default, at most 100 | [API](api.md) |
| Connector name | 1 to 255 characters | [Connector lifecycle](lifecycle.md) |
| Prefix | 1,024 characters | [Connector lifecycle](lifecycle.md) |
| Worker timeout, memory | 300 seconds, 1,024 MB | [Provisioning](provisioning.md) |
| Ingestion queue retention and redrive | 14 days, 3 receives | [Provisioning](provisioning.md) |
| Sync retry keys per call | 1,000 | [Sync](sync.md) |
| Failed sync rows listed per page | 500 | [Sync](sync.md) |
| Sync age before forced failure | 24 hours | [Sync](sync.md) |
| Tier command `days` | 1 to 365 | [Storage tiering](tiering.md) |
| Version retention `maxVersions` | 0 to 1,000 | [Worker versions and retention](versions.md) |
| Routes re-filtered per liveness run | 20 | [Event routing](routing.md) |
| Explorer page size | 1 to 1,000, default 200 | [Explorer and Debug Console](explorer.md) |

## Operations

- Each connector has an alarm on its Worker's `Errors` metric. More than five errors in five
  minutes publish to the connector health topic, and the health worker sets the connector's
  status to `error`. When the alarm clears, the status returns to `active`.
- Every managed queue and the dead-letter queue of every same-account connector is subscribed to
  the platform failed-message escalator, which records arrivals in the failed-message inbox.
- The outbox raises alarms on a stuck row, on a row older than 15 minutes and on sweep errors.
  The mechanism is the one in `openwiki/runbooks/runbook-asset-outbox.md`.
- `{prefix}-{env}-sync-work-oldest-message` alarms when a sync work-queue message has waited
  10 days.
- The liveness probe publishes the `config-verification` and `human-review-backlog` health
  gauges for the `connectors` domain on every run.
- `openwiki/runbooks/runbook-operations.md` covers the platform alarms.

## Related

- [Provisioning](provisioning.md)
- [Connector lifecycle](lifecycle.md)
- [Event routing](routing.md)
- [Ingest](ingest.md)
- [Sync](sync.md)
- [Storage tiering](tiering.md)
- [Worker versions and retention](versions.md)
- [Health and monitoring](health.md)
- [Explorer and Debug Console](explorer.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Assets](../assets/overview.md)
- [Satellite Regions](../../concepts/satellite-regions.md)
- [Tenancy](../../concepts/tenancy.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)

---
type: Domain Topic
title: Connector lifecycle
description: How a connector record is created, changed, paused, resumed and deleted, how its storage identity is protected, and how each change reaches other services as an event.
status: draft
owners:
- media-platform
sources:
- id: delete-cleanup
  title: backend/src/connectors/infra/delete_cleanup.py
  resource: ../../../backend/src/connectors/infra/delete_cleanup.py
- id: force-delete
  title: backend/src/connectors/domain/force_delete.py
  resource: ../../../backend/src/connectors/domain/force_delete.py
- id: manage-connectors
  title: backend/src/connectors/api/routes/manage_connectors.py
  resource: ../../../backend/src/connectors/api/routes/manage_connectors.py
- id: manage-toggle
  title: backend/src/connectors/api/routes/manage_toggle.py
  resource: ../../../backend/src/connectors/api/routes/manage_toggle.py
- id: storage-roots-route
  title: backend/src/connectors/api/routes/storage_roots.py
  resource: ../../../backend/src/connectors/api/routes/storage_roots.py
- id: repository
  title: backend/src/connectors/api/repository.py
  resource: ../../../backend/src/connectors/api/repository.py
- id: models
  title: backend/src/connectors/api/models.py
  resource: ../../../backend/src/connectors/api/models.py
- id: handler
  title: backend/src/connectors/api/handler.py
  resource: ../../../backend/src/connectors/api/handler.py
- id: storage-identity
  title: backend/src/connectors/domain/storage_identity.py
  resource: ../../../backend/src/connectors/domain/storage_identity.py
- id: lifecycle-events
  title: backend/src/connectors/domain/lifecycle_events.py
  resource: ../../../backend/src/connectors/domain/lifecycle_events.py
- id: connector-outbox
  title: backend/src/connectors/infra/connector_outbox.py
  resource: ../../../backend/src/connectors/infra/connector_outbox.py
- id: keys
  title: backend/src/connectors/domain/keys.py
  resource: ../../../backend/src/connectors/domain/keys.py
- id: deletion-disposition
  title: backend/src/connectors/domain/deletion_disposition.py
  resource: ../../../backend/src/connectors/domain/deletion_disposition.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Connector lifecycle

## Overview

A connector is a tenant's binding to one storage location. This page describes the record, the
rules that protect its storage identity, the operations that change it, and the events that
announce each change. Provisioning of the resources behind the record is described in
[provisioning](provisioning.md).

## Rules and behaviour

### The record

The `INFO` item of a connector holds its identity (`connector_id`, `tenant_id`, `connector_type`,
`name`, `description`), its `ownership` (`customer`, or `managed` when Media Lake owns the
connected system), its `config`, its other configuration (`version_retention`, `part_ingest`,
`tiering`), its state (`status`, `status_message`, `active_sync_job_id`, `config_rev`) and the
identifiers of its provisioned resources. Its three index keys follow the key builders in
`domain/keys.py`:

| Index | Partition | Use |
|---|---|---|
| `GSI1` | `TENANT#{tenantId}` | List a tenant's connectors. |
| `GSI2` | `TENANT#{tenantId}#STATUS#{status}` | Filter by status. |
| `GSI3` | `TENANT#{tenantId}#TYPE#{type}` | Filter by connector type. |

A writer that changes `status` writes `GSI2PK` in the same update, so the status index never
diverges. The API, the sync workers, the health worker and the liveness probe share the key
builders through the domain layer.

The `config` map holds the connector type's declared settings, stored verbatim under the names
the type declares. For an S3 connector these include `bucketName`, `bucketRegion`,
`bucketAccountId`, `prefix`, `iamRoleArn`, `uploadPermission`, `prefixFilter`, `dedupStrategy`,
`maxConcurrency`, `fullSyncSchedule` and `importHistory`. See
[provisioning](provisioning.md#connector-types-and-declared-settings).

Responses use camelCase. Each response carries `config`, the `capabilities` that the deployed
version declares, and `ownership`. The detail adds the `declaration` of the version the connector
runs (the type's newest version while the connector is still provisioning), which the edit form
renders and validates against. The detail also adds `configRev`, the `tiering` view (with `available` and
`unavailableReason`), `partIngest`, the effective version retention and
`bufferedEventCount`, the number of visible messages in the ingestion queue. The count is read
from SQS and is omitted when the read fails. Credentials are never returned.

### Create

`POST /connectors` validates the body against the connector type's declaration, decides where the
Worker runs, writes the record and provisions the infrastructure.

- The body has `name` (1 to 255 characters), `connectorType` (lowercase letters, digits and
  hyphens, at most 63 characters), and optional `description`, `config`, `versionRetention` and
  `partIngest`. `partIngest` decides the Worker's IAM grants and event types, so it is fixed at
  creation.
- The route reads the newest published version of the type. A type with no published version
  answers `400 UNKNOWN_CONNECTOR_TYPE`. A version that declares no settings answers
  `400 UNDECLARED_CONNECTOR_TYPE`.
- `config` is validated against the declaration, with defaults applied. Unknown keys are refused
  at every depth. A failure answers `400 INVALID_CONFIG` with one detail entry per problem, each
  naming the setting by its path. The settings must also fit in the Worker's environment (see
  [provisioning](provisioning.md#how-settings-reach-the-worker)).
- For an S3 connector the route decides the deployment target from the bucket's Region and
  account before the record exists, and settles the detected Region in `bucketRegion`. A
  cross-account bucket that matches no satellite answers `400 UNSUPPORTED_REGION`.
- A request that carries `X-Idempotency-Key` reserves `IDEMPOTENCY#{tenantId}#{key}` in the
  connectors table. A repeat with a completed response returns that response with `202`. A
  repeat while the first request is running answers `409`. A reservation whose request failed
  stays in progress, so a repeat with that key also answers `409`.
- The connector's storage must not overlap another connector of the tenant.
- The record starts at `config_rev` 1 with status `provisioning` and a `provisioning` block (step
  1, `record`), and `ConnectorCreated` is recorded in the same transaction with `ingest_state`
  `paused`. The route answers `202`; the provisioning worker runs and the connectivity gate sets
  the final status (see [provisioning](provisioning.md#provisioning-progress)). A managed intake
  connector is stored `inactive` until provisioning completes.

### Update

`PATCH /connectors/{connectorId}` accepts `name`, `description`, `status` (`active` or
`inactive`), `config`, `versionRetention` and `tiering`. A request with none of them answers
`400`. A field the route does not accept fails validation with `400`.

`config` is a JSON merge patch (RFC 7386) over the stored settings. A `null` clears a setting back
to its default. The merged result is validated as a whole against the declaration of the version
the connector runs.

- A connector whose version declares no settings answers `409 UNDECLARED_VERSION`.
- An invalid result answers `400 INVALID_CONFIG`.
- A change to an immutable setting answers `400 IMMUTABLE_SETTING`. For the S3 connector the
  immutable settings are `bucketName`, `bucketRegion`, `bucketAccountId`, `prefix`, `iamRoleArn`
  and `uploadPermission`. Watching other storage means creating another connector.
- When the merged settings differ from the stored ones, the route applies them to the Worker
  first and records them afterwards. A failure answers `502 WORKER_UPDATE_FAILED` and the record
  is unchanged.

The route applies a settings change in this order. It first checks that a requested
`fullSyncSchedule` can run, because the deployment needs `SYNC_LAMBDA_ARN` and
`SCHEDULER_ROLE_ARN`. It then pushes the new `CONNECTOR_CONFIG` to the Worker. Last, it applies
the settings the platform acts on itself.

| Changed setting | Effect |
|---|---|
| Any setting | The Worker's `CONNECTOR_CONFIG` is replaced. |
| `maxConcurrency` | The ingestion event source mapping's `MaximumConcurrency` is set. |
| `fullSyncSchedule` | A schedule is created, or removed when the value is empty. |

If a step fails, every step already taken is put back to the previous settings and the failure is
reported, so the record and the Worker do not claim different settings. A failure while putting
things back is logged.

One transaction writes the change, increments `config_rev`, and records `ConnectorUpdated`. The
transaction is conditioned on the `config_rev` the route read, so a concurrent change answers
`409` instead of overwriting. After the commit the route applies the side effects:

| Changed field | Effect |
|---|---|
| `versionRetention`, or `config` | The effective version retention is re-evaluated and stored. |
| `status` | The ingestion event source mapping is enabled or disabled, and the status message is set or cleared. |
| `tiering` | Lifecycle rules are written or removed. See [storage tiering](tiering.md). |

A failure of the event source toggle is logged and does not fail the request. The key filter
reaches the Worker through `CONNECTOR_CONFIG`. See [routing](routing.md).

### Pause and resume

`POST /connectors/{connectorId}/disable` and `/enable` set the ingestion event source mapping
and the status, and record `ConnectorDisabled` or `ConnectorEnabled`. A paused connector leaves
its objects on the queue; resuming drains them. A mapping that is changing state answers
`409 CONNECTOR_TRIGGER_PENDING`. A call on a connector already in the requested state answers
`200` with the mapping's current state. The response is the connector
detail with a `trigger` object that carries `esmStatus` and `esmUuid`.

A **landing connector** (one with a landing bucket and an ingest function) moves three
switches together: the public endpoint (`paused` or `active`), the ingest trigger (the ingest
function's mapping) and the tick schedule. Pause closes the endpoint first and resume opens it
last. If a step fails the earlier ones are put back, the record keeps its status, the answer is
`502 CONNECTOR_TRIGGER_FAILED`, and the request can be sent again. `PATCH /connectors/{id}` with
a `status` and a passing `POST /connectors/{id}/setup/check` use the same code. Such a connector
never takes the store-webhook pause, resume or delete path, even though its record carries a
`webhook` block for its endpoint. A connector in `awaiting_setup` refuses pause and resume.

### Delete

`DELETE /connectors/{connectorId}` is a soft delete with a confirmation step.

1. A managed-bucket connector is refused with `400`, and so is a connector that is syncing.
2. Without `confirm: true` the response is a summary: object count, size, status,
   `requiresConfirmation`, and a description of what happens to the connector's assets.
3. With `confirm: true`, a type that declares the `cleanup` capability first prepares
   (see [Cleanup before delete](#cleanup-before-delete)); then one transaction marks the record `deleted`, stores `deleted_at` and the
   `mode`, removes the connector from its bucket's storage registry, and records
   `ConnectorDeleted`.
4. The route deprovisions the connector's resources, removes its sync schedule, and publishes
   `ConnectorDeleted` after deprovisioning, so the Assets service acts on a connector whose
   intake has stopped.

A landing connector's delete removes everything its build made except the **landing bucket**:
the ingest and control functions, the queues, the role, the schedule, the public endpoint and
its key are deleted, its storage registry row is freed, and the bucket with the copies in it
stays. The answer lists it: `kept: [{"resourceType": "s3_bucket", "physicalId": "<bucket>"}]`.
It is recorded in the runtime resource registry under the keep-only type `s3_bucket`; no sweep
deletes it (see [provisioning](provisioning.md#teardown)). Nothing in the customer's own
storage is touched.

#### Cleanup before delete

A type that declares `cleanup` answers a bounded `{"action": "cleanup", "budgetSeconds"}`. The
route calls it, synchronously, before anything else is changed (after the confirmation, the
targeted-connector guard and the webhook transition check), and again within the same request
until the worker answers `done: true` or about 22 seconds are spent
(`infra/delete_cleanup.py`). The worker stops its work, aborts the uploads it has open and
removes its own state rows, a slice at a time; every step is its own write, so a later call
continues where the last stopped. A worker that keeps webhooks in the remote system (Box) deletes
them in this step, before the rows that name them, and answers not `done` while one cannot be
removed ([Box connector](box.md#deleting-the-connector)).

| Outcome | Answer |
|---|---|
| `done` | The delete goes on as described above. |
| The worker has more to do | `409 CLEANUP_IN_PROGRESS`; nothing else changed. Send the delete again. A connector with 100,000 files takes a few requests. |
| The worker failed or could not be reached | The worker's status and code, with "Nothing was deleted; try again." |
| The worker is gone (`CONNECTOR_NOT_PROVISIONED`), or the connector never had one | The delete goes on without cleanup. |

#### Cleanup during tenant erasure

The tenant erasure worker runs the same `cleanup` for each connector of the tenant before its
teardown and before its rows go, while the connector's credential still exists
(`cleanup_for_erasure` in `routes/manage_connectors.py`). It calls the worker until it answers
`done`; when the invocation runs short of time the erasure continues on a fresh message and the
cleanup resumes where it stopped.

A cleanup that cannot be done never blocks an erasure:

| Outcome | What the erasure does |
|---|---|
| `done`, or the type declares no `cleanup`, or the connector never had a worker | Goes on. |
| Throttled, timed out or a 5xx (transient) | Tries up to three times with a doubling pause, then as below. |
| Any other failure (a revoked credential, the remote side already gone) | Logs a WARNING with the connector id, the worker's code and the attempts, and goes on. The remote state of that connector (a Box webhook) may remain in the customer's account; a revoked credential cannot remove it. |
| The worker is gone (`CONNECTOR_NOT_PROVISIONED`) | Goes on without a warning. |

#### Delete anyway (`force`)

When the worker keeps failing, `{"confirm": true, "force": true}` deletes the connector without
its cleanup (`domain/force_delete.py`). It needs `connectors:manage` on top of the route's
`connectors:delete`, checked in the route (a `403 FORBIDDEN` without it); no system permission set
but tenant administrators (`*:*`) holds it. Every other refusal still applies: provisioning,
managed, syncing and the webhook transition. The route skips the worker's
`cleanup`, then deletes as above; after the sync schedule it removes every row of the connector's
partition except `INFO` and `SYNC#…` (`delete_partition_rows`, 500 keys a page).
It spends at most 8 seconds on the rows; what is left goes to the provisioning worker's
`{"action": "purge-rows"}`, which acts only on a deleted record and sends itself again before
its own timeout. What the teardown
could not delete is registered again in the runtime registry, so the sweeper finds it even when
the build never recorded it. The route logs `Connector force-deleted` with `forced_by`. The answer
adds `forced`, `forcedBy`, `rowsRemoved`, `rowsPending`, `retained` (`[{resourceType, physicalId}]`) and
`mayRemain`: from the declaration, `source_state` (it declares `cleanup`), `source_webhooks`
(`notify`) and `open_uploads` (a `landing_bucket`: unfinished uploads in it, which its
lifecycle rule aborts after 7 days), each with a message. The forced preview (no
`confirm`) adds `forced` and `mayRemain` and changes nothing.

The preview (no `confirm`) asks nothing. A type without the capability is deleted as before. A
delete that is started and then abandoned leaves the connector with fewer state rows than it
had: the worker's runs resume half an hour after the last call, and a sync rebuilds the rows.
The user interface treats any non-2xx answer as an error, so a large Box connector's first
delete shows "Failed" with the `CLEANUP_IN_PROGRESS` message until it is sent again.

A deleted connector is not rejected by the other routes. Delete answers `404` for it, but
sync trigger and `PATCH` (which also pauses and resumes) do not check for `deleted` and act on
the tombstone record.

`mode` is `keep_assets` (default), `orphan_assets` or `archive_assets`. The Assets service
applies it: it keeps the assets, detaches them from the connector, or detaches and archives
them. No mode deletes an asset or a customer's source object. `acknowledgeDlqMessages` and
`forceDeleteLastConnector` are accepted by the request model and ignored.

### States and transitions

```mermaid
stateDiagram-v2
    [*] --> provisioning: create
    provisioning --> active: provisioned, gate passes
    provisioning --> inactive: provisioned, gate fails
    provisioning --> awaiting_setup: provisioned, the type declares setup
    awaiting_setup --> active: setup check passes
    awaiting_setup --> deleted: delete
    provisioning --> error: provisioning fails or stalls
    error --> provisioning: retry provisioning
    [*] --> inactive: create managed intake
    active --> inactive: pause or connectivity gate fails
    inactive --> active: resume or gate passes
    active --> syncing: sync starts
    syncing --> active: sync ends or is cancelled
    active --> error: provisioning fails or health alarm
    error --> active: health alarm clears
    active --> deleted: delete
    inactive --> deleted: delete
    error --> deleted: delete
    deleted --> [*]
```

The diagram shows the status values of a connector and what moves it between them. The managed
intake connector is stored `inactive` until provisioning completes. A delete
requested while the connector is `syncing` is refused.

| Status | Meaning | `ingest_state` in events |
|---|---|---|
| `active` | Provisioned and accepting objects. | `enabled` |
| `syncing` | A sync holds the connector's lock; intake continues. | `enabled` |
| `provisioning` | Infrastructure is being built; commands answer `409 CONNECTOR_PROVISIONING`. | `paused` |
| `awaiting_setup` | A type that declares `setup` is built and waits for the customer to deploy their side. Edit, delete, `GET /connectors/{id}/setup` and `POST /connectors/{id}/setup/check` work. Sync, pause, resume and enable answer `409 CONNECTOR_AWAITING_SETUP`. The health worker and the liveness probe leave it alone. A passing setup check makes it `active` through the resume path. | `paused` |
| `error` | Provisioning failed (no Worker: `paused`) or the Worker's error alarm fired (`enabled`). | `enabled` / `paused` |
| `inactive` | Paused, awaiting provisioning, or not connected. | `paused` |
| `deleted` | Removed; the record remains as a tombstone. | `deleted` |

### Storage identity and overlap

Provider, bucket, Region, prefix and ownership are fixed at creation, because every asset the
connector registered names that storage. Two connectors of one tenant cannot watch overlapping
storage: the same bucket where one prefix is a string prefix of the other, and no prefix means
the whole bucket. The same bucket in another tenant is allowed.

Each tenant has one registry item per bucket, `TENANT#{tenantId}#STORAGE#{bucket}` with sort key
`REGISTRY`, holding `roots` (connector id to prefix) and `rev`. A create reads the registry,
looks for an overlap, and writes the connector and the registry entry in one transaction
conditioned on `rev`, so two racing creates cannot both succeed. An overlap answers
`409 CONNECTOR_STORAGE_OVERLAP`, with the existing connector's id and prefix in `details`. A
delete removes the entry in its own transaction.

### `config_rev`

`config_rev` starts at 1. Every operator change increments it: update, pause, resume, prefix
list edit, delete, and a connectivity verdict that changes the status. Bookkeeping writes do not:
the sync lock, health, queue statistics, provisioning output and version retention. A record
without a revision counts as revision 1, so its first change is revision 2. `GET` returns it as
`configRev`.

### Lifecycle events

`ConnectorCreated`, `ConnectorUpdated`, `ConnectorEnabled`, `ConnectorDisabled` and
`ConnectorDeleted` use a transactional outbox. The repository adds each event's row to the
`connector-outbox` table in the same transaction as the change. After the commit the route
publishes the events and clears the rows. A one-minute sweep publishes any row the route could
not. See [events](events.md).

Each event carries the whole connector after the change, not a difference: `connector_id`,
`tenant_id`, `config_rev` (at least 1), `connector_type`, `name`, `status`, `ingest_state`,
`storage` (provider, bucket, Region, prefix, ownership, and account and deployment Region when
set), `upload_permission`, `prefix_filter` and `tiering`. The storage fields and the filter come
from the record's `config`. A delete adds `deletion_mode`, `mode`
and `deleted_at`. A consumer applies an event only when its `config_rev` is newer than the one
it holds. Credentials are never included.

### Storage-root snapshots

`GET /connectors/storage-roots` and `GET /connectors/{connectorId}/storage-root` return each
connector as the lifecycle event that describes it: `ConnectorDeleted` for a deleted connector,
otherwise `ConnectorUpdated`, at the current `config_rev`. The Assets service repairs its
storage-root projection from them when an event was lost or published before its subscription
existed. The list walks every page of the tenant's connectors, deleted ones included, up to 50
pages of 100, and keeps the detail in snake_case, as on the bus. The single route answers `404`
when the tenant has no such connector.

## Interfaces

- Routes: the `/connectors` routes in [API](api.md).
- Events: the five lifecycle events in [events](events.md), with the contracts
  `contracts/events/connector-created.schema.json`, `contracts/events/connector-updated.schema.json`,
  `contracts/events/connector-enabled.schema.json`, `contracts/events/connector-disabled.schema.json` and
  `contracts/events/connector-deleted.schema.json`.
- Permissions: `connectors:list` (list, storage roots), `connectors:read`, `connectors:create`,
  `connectors:update` (update, pause, resume, test, rotate), `connectors:delete`.

## Errors

| Code | Status | Condition |
|---|---|---|
| `CONNECTOR_STORAGE_OVERLAP` | 409 | The new storage overlaps another connector of the tenant. |
| `CONFLICT` | 409 | The connector changed after the route read it, or an idempotency key is still in progress. |
| `CONNECTOR_TRIGGER_PENDING` | 409 | The ingestion event source mapping is changing state. |
| `NOT_FOUND` | 404 | The connector does not exist for the tenant. |
| `UNSUPPORTED_REGION` | 400 | A cross-account bucket matches no satellite. |
| `UNKNOWN_CONNECTOR_TYPE` | 400 | The connector type has no published version. |
| `UNDECLARED_CONNECTOR_TYPE` | 400 | The type's newest version declares no settings. |
| `INVALID_CONFIG` | 400 | The settings do not satisfy the declaration, or exceed the Worker's environment budget. |
| `IMMUTABLE_SETTING` | 400 | An update changes a setting that is fixed at creation. |
| `UNDECLARED_VERSION` | 409 | The connector runs a version that declares no settings. |
| `WORKER_UPDATE_FAILED` | 502 | The new settings could not be applied to the Worker. |
| `TIERING_UNAVAILABLE` | 422 | Tiering cannot be enabled on the connector. See [storage tiering](tiering.md). |

A validation failure, a managed connector's delete, a delete while syncing and a PATCH with no
fields answer `400`.

## Limits

| Limit | Value |
|---|---|
| Connector name | 1 to 255 characters |
| Description | 2,000 characters |
| Bucket name (S3) | 3 to 63 characters |
| Bucket Region (S3) | 25 characters |
| Prefix (S3) | 1,024 characters |
| Role ARN (S3) | 2,048 characters |
| `maxConcurrency` (S3) | 2 to 100, integer; empty leaves it to Lambda |
| `prefixFilter.include`, `prefixFilter.exclude` (S3) | 100 patterns each |
| Settings as delivered to the Worker | 3,000 bytes as compact JSON |
| List page size | 1 to 100, default 20 |
| Idempotency item `ttl` attribute | 24 hours. The connectors table does not enable time to live, so the item is not removed. |

## Related

- [Overview](overview.md)
- [Provisioning](provisioning.md)
- [Event routing](routing.md)
- [Storage tiering](tiering.md)
- [Events](events.md)
- [Assets](../assets/overview.md)
- [Tenancy](../../concepts/tenancy.md)

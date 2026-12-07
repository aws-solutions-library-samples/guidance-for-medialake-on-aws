---
type: Domain Topic
title: Connector provisioning
description: How the Connectors service builds and removes the AWS resources of a connector, in this account or a satellite, and how the role boundary caps each Worker.
status: draft
owners:
- media-platform
sources:
- id: provisioning-flow
  title: backend/src/connectors/api/provisioning_flow.py
  resource: ../../../backend/src/connectors/api/provisioning_flow.py
- id: provisioning-worker
  title: backend/src/connectors/api/provisioning_worker.py
  resource: ../../../backend/src/connectors/api/provisioning_worker.py
- id: provisioner
  title: backend/src/connectors/api/provisioner.py
  resource: ../../../backend/src/connectors/api/provisioner.py
- id: role-boundary
  title: backend/src/connectors/api/connector_role_boundary.json
  resource: ../../../backend/src/connectors/api/connector_role_boundary.json
- id: managed-intake
  title: backend/src/connectors/api/managed_intake.py
  resource: ../../../backend/src/connectors/api/managed_intake.py
- id: manage-connectors
  title: backend/src/connectors/api/routes/manage_connectors.py
  resource: ../../../backend/src/connectors/api/routes/manage_connectors.py
- id: satellite-mapping
  title: backend/src/connectors/domain/satellite_mapping.py
  resource: ../../../backend/src/connectors/domain/satellite_mapping.py
- id: satellite-directory
  title: backend/src/connectors/infra/satellite_directory.py
  resource: ../../../backend/src/connectors/infra/satellite_directory.py
- id: naming
  title: backend/src/connectors/domain/naming.py
  resource: ../../../backend/src/connectors/domain/naming.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
---

# Connector provisioning

## Overview

Creating a connector writes its record and then provisions its infrastructure: a Worker
function, an ingestion queue, a dead-letter queue, an event route, a role, an alarm and a bucket
inventory configuration. One implementation, `provision_connector_infrastructure`, serves two
callers. `POST /connectors` runs it inside the request. The provisioning worker runs it from an
asynchronous invocation, for a connector whose record already exists. The API function is
capped at 35 seconds, so a create that outlasts the cap leaves the caller with a timeout and no
answer; the worker runs on the five-minute background profile and records its outcome on the
connector's `status` and `status_message`.

## Rules and behaviour

### Resource set

Every name below starts with `{prefix}-{env}-connector-{shortId}`, where `shortId` is the first
eight characters of the connector id.

| Resource | Name suffix | Properties |
|---|---|---|
| Dead-letter queue | `-dlq` | Retention 14 days, visibility timeout 300 seconds, discovery tags that name the ingestion queue as the replay target. |
| Ingestion queue | `-ingestion` | Visibility timeout 1,800 seconds (six times the Worker timeout), retention 14 days, redrive to the dead-letter queue after 3 receives. |
| Route | `-rule`, or EventsV2 subscribers of that name | Delivers the bucket's S3 events to the ingestion queue. See [routing](routing.md). |
| Role | `-role` | Inline policy `-policy`, the role boundary, and the tag `MediaLakeServiceCaller=connector-worker`. |
| Worker | `-ingest` | Python 3.13, arm64, 300-second timeout, 1,024 MB, active tracing, created from the version catalog artifact. |
| Event source mapping | none | Ingestion queue to the Worker, batch size 10, partial batch failures reported. |
| Error alarm | `-error-alarm` | `Errors` of the Worker, sum over 300 seconds, above 5, publishes to the connector health topic. |
| Inventory configuration | `-inventory` | Weekly CSV of current versions, written to the connector artifact bucket under `inventory/{connectorId}`. |

The Worker's environment carries `CONNECTOR_ID`, `TENANT_ID`, `DEPLOYED_VERSION`,
`PLATFORM_API_BASE_URL`, `EVENT_BUS_NAME`, `EVENT_BUS_ARN`, `CONNECTOR_CONFIG`,
`VERSION_RETENTION`, `HUMAN_REVIEW_TABLE` and `CHECKSUM_COMPUTE_QUEUE_URL`. The role is created
first and the service waits ten seconds for IAM propagation before it creates the function.
Bucket EventBridge notifications are enabled on the bucket. A `read_write` connector on a
customer bucket also receives one CORS rule, identified by `medialake-uploads-{connectorId}`,
merged with the bucket's existing rules; its allowed origins come from
`UPLOAD_CORS_ALLOWED_ORIGINS` and default to `*` when the variable is unset. A managed bucket
gets no CORS rule, because the deployment declares it.

The alarm and the inventory configuration are best effort: a failure logs a warning and the
connector still provisions. Every other step is required. When a required step fails, the
provisioner deletes every resource it created, re-raises the original error, and the connector
record is marked `error`.

### Connector types and declared settings

A connector type is content: its published version in the version catalog carries a template, and
the template declares the connector's settings. The service, the provisioner and the create
wizard read a type's settings from the declaration, not from code written for that type.

A template declares these items:

| Item | Meaning |
|---|---|
| `parameters` | The connector's own settings, in the platform's parameter language (`shared_utilities.parameters`), which node manifests also use. |
| `source_parameters` | The settings each selected source carries. A source may override every one of them. |
| `immutable_parameters` | Top-level settings fixed when the connector is created. |
| `capabilities` | What the Worker answers, from a closed set: `browse`, `notify`, `poll`, `sync`, `read_range`, `upload`. |

The form and the JSON Schema that validates the settings are generated from the one declaration.
The schema refuses unknown keys at every depth. A setting set to `null` means not set, unless the
parameter is nullable. A template that declares `parameters` must also declare `capabilities`. A
published version without `parameters` is reported as undeclared, and a connector on it cannot
change its settings.

`GET /connectors/catalog` serves the newest available version of every connector type, with its
name, description, release date, parameters, source parameters, capabilities, immutable
parameters, generated schemas and defaults. The create wizard renders its tiles and its settings
form from this response. The route needs the `connectors:list` permission.

The S3 connector, version 1.0.0, declares `bucketName`, `bucketRegion`, `bucketAccountId`,
`prefix`, `iamRoleArn`, `uploadPermission`, `prefixFilter`, `dedupStrategy`, `maxConcurrency`,
`fullSyncSchedule` and `importHistory`, and the capabilities `browse`, `sync` and `upload`. Its
immutable settings are `bucketName`, `bucketRegion`, `bucketAccountId`, `prefix`, `iamRoleArn` and
`uploadPermission`. The deduplication strategies are `link_and_review` (default),
`link_auto_accept`, `independent_copy`, `merge` and `prevent`.

### How settings reach the worker

The validated settings of a connector are given to its Worker as one environment variable,
`CONNECTOR_CONFIG`, in compact JSON. The environment is the one channel that reaches every
Worker, including a Worker in another account that cannot read the connectors table.

- Provisioning sets the variable. Every settings change and every upgrade sets it again, against
  the Worker wherever it runs: the primary account, another Region or a satellite account.
- The push keeps every other variable and removes the variables that carried settings before the
  declared model: `PREFIX_FILTER`, `DEDUP_CONFIG` and `QUOTA_CHECK_FALLBACK`.
- Lambda limits a function's environment to 4,096 bytes, measured as its variables object in
  compact JSON. Settings above 3,000 bytes are refused at validation with `INVALID_CONFIG`,
  where a person can still fix them. The whole environment is checked again where it is written.
- A push raises on failure, so a caller can report that the record and the Worker differ.
- The settings are not secrets. Credentials stay in integrations.

### Same account and satellites

The route that creates a connector decides where its resources live before the record exists:

- A bucket in this account and Region uses this account's provisioner.
- A bucket in this account and another Region uses a provisioner for that Region. When no
  satellite serves the Region, the request's Region is kept.
- A bucket in another account must match an active satellite of the tenant, read from
  `GET` `/config/settings/regions`. With no match, creation is refused with
  `400 UNSUPPORTED_REGION` and no record is written. The error lists the available satellites.

For a satellite, the provisioner assumes the satellite's provisioning role with its external id
and creates everything through it. A connector that the primary provisioner does not serve
differs from a same-account, same-Region one:

- A satellite connector or a connector in another Region has no layers, no Human Review table
  grant and no checksum compute queue. The Worker falls back to its dead-letter queue for
  terminal failures and registers objects without an asynchronous hash.
- A satellite connector and a connector in another Region use a classic rule, because an
  EventsV2 subscriber's target must be in the subscriber's own account and Region.
- A route has a queue-statistics target only when the statistics queue is in the connector's
  account and Region.
- A satellite connector's dead-letter queue is not attached to the platform escalator, because
  the escalator is in the primary account.
- A satellite connector's role carries no boundary. The satellite account caps its own roles.
- `partIngest` is refused for a satellite connector: the provisioning flow raises, and the
  caller receives `PROVISIONING_FAILED`.

The Worker code is read from the artifact bucket and uploaded as a zip file when the target is
a satellite or another Region.

### Connectivity gate

After provisioning, the flow confirms that EventBridge notifications are configured on the
bucket and runs `connectivity_passed`. A pass sets the connector `active` and clears its status
message. A failure disables the ingestion event source mapping and leaves the connector
`inactive` with `connectivity_passed: false`, so no object is ingested until the connector is
tested and enabled. A status change made by the gate records `ConnectorEnabled` or
`ConnectorDisabled` with the reason `connectivity`.

`POST /connectors/{connectorId}/test` runs the same checks on demand and returns `passed`,
`canAssumeRole`, `canListBucket`, `canReadObjects` and `eventBridgeConfigured`, with a hint for
every failed step.

### Asynchronous provisioning worker

The worker accepts `{tenantId, connectorId}`, or `{action: "seed_managed_intake", tenantId,
bucketName, bucketRegion, seedRevision}`. It is idempotent:

- A missing identifier returns `rejected` without retry.
- A connector whose record is missing returns `skipped`.
- A connector that already has a Worker returns `already_provisioned` after it re-applies the
  role's current policy and boundary.
- `NO_WORKER_VERSION` sets the status `error`, with the reason as status message, and returns
  without retrying.
- Any other provisioning failure sets the status and message, then raises so Lambda retries.

The worker also accepts `{action: "upgrade", tenantId, connectorId, targetVersion, userId}`, which
does what `POST /connectors/{connectorId}/upgrade` does for a caller that is not a person, and
`{action: "migrate-settings", tenantId, connectorId, targetVersion, userId}`. The migration moves
one S3 connector record written before declared settings onto them:

1. A record with no `config` gets the settings its legacy attributes describe, validated against
   the target version's declaration, and its `ownership` (`managed` or `customer`). The legacy
   attributes are then removed: `bucket_name`, `bucket_region`, `prefix`, `iam_role_arn`,
   `upload_permission`, `bucket_ownership`, `prefix_filter`, `deduplication_config`,
   `processing_config`, `sync_config` and `tams_config`. The `ownership` is written first and on
   its own, so a managed connector never becomes deletable because its settings fail to migrate.
2. A Worker below the target version is upgraded.
3. A full-sync schedule is created again from the settings.

The migration returns `migrated`, `skipped` or `failed` with a reason, and writes nothing when the
settings cannot be derived or validated. A custom resource, `ConnectorSettingsMigrationStack`,
runs it on deploy. A record without `config` cannot be synced, browsed, uploaded to or upgraded.

### Managed intake connector

A custom resource in the stack invokes the provisioning worker with `seed_managed_intake` on
every deploy that changes its `SeedRevision`. The worker creates one connector on the platform's
uploads bucket through the same repository path as `POST /connectors`: the record, the storage
registration and `ConnectorCreated` in one transaction. Its id is a version-5 UUID of the tenant
and bucket, so every deployment names the same connector and the Uploads service derives the
same id without reading this domain's table.

The record has ownership `managed`, the `uploadPermission` setting `read_write`, status `inactive` until
the connectivity gate enables it, no prefix, and the marker `seededBy`. A later seed refreshes
the descriptive fields it owns (name, description and settings)
and records `ConnectorUpdated` when they change. A record an operator changed is left alone. A
managed connector cannot be deleted.

### Teardown

`DELETE /connectors/{connectorId}` deprovisions through the provisioner that reaches the
connector's account, including a satellite that is not active. Teardown removes, in this
order: the event source mappings, the Worker, the EventsV2 subscribers, the rule and its
targets, both queues, the alarm, the inventory configuration, Media Lake's tier lifecycle rules,
Media Lake's CORS rule, and the role. A failure at any step logs a warning and the sequence
continues. Every runtime resource is registered at provisioning for the Deprovision service's
sweeper, so a resource that teardown missed is still removed when the deployment is deleted;
see [Deprovision](../deprovision/overview.md).

### Role boundary

Every same-account connector role carries the managed policy
`{prefix}-{env}-connector-role-boundary`. The stack renders it from
`backend/src/connectors/api/connector_role_boundary.json`, and a unit test checks every inline
policy the provisioner can emit against that file. The boundary caps a role at S3 object and
bucket access, KMS decrypt through S3, the connector's own queues, the checksum compute queue,
event publishing to the deployment bus, Asset Service invoke, the Human Review table, the
connector's log groups and X-Ray.

- The API role may call `iam:CreateRole`, `iam:PutRolePermissionsBoundary` and
  `iam:PutRolePolicy` on a connector role only when the request attaches the boundary. Reading,
  tagging and deleting stay open. No grant removes a boundary.
- Role and `iam:PassRole` grants match `{prefix}-{env}-connector-????????-role`, and function
  grants match `{prefix}-{env}-connector-????????-ingest`. The eight `?` characters match the
  short id, so stack-owned names such as the sync batch role are out of reach.
- A create retry, the provisioning worker's already-provisioned refresh and a version upgrade
  each set the boundary before they write a policy. An unset or malformed
  `CONNECTOR_ROLE_BOUNDARY_ARN` raises `ConnectorRoleBoundaryError` before any IAM call.
- A role created without the boundary keeps its policy and cannot be widened until the next
  upgrade or provisioning-worker run attaches the boundary.
- The Worker's inline policy grants object reads on the whole bucket, retrieval
  (`s3:RestoreObject`) on the connector's prefix, and writes only for `read_write` connectors,
  scoped to the prefix. `s3:GetIncompleteUpload` is granted only with `partIngest`.

### External id rotation

`POST /connectors/{connectorId}/rotate-external-id` issues a new external id and keeps the
previous one for a grace window of 24 hours, so an assume call that still presents the old id
continues to work. The response carries `newExternalId`, `previousExternalId`,
`previousExternalIdExpiresAt` and `rotatedAt`, and the service publishes
`ConnectorExternalIdRotated`. The customer role's trust policy enforces the two-id window.

### Configuration

The stack passes the API and the provisioning worker one shared environment.

| Key | Meaning |
|---|---|
| `CONNECTORS_TABLE`, `HUMAN_REVIEW_TABLE`, `VERSION_TABLE`, `OUTBOX_TABLE_NAME`, `SYNC_JOB_TABLE` | Table names. |
| `CONNECTOR_ROLE_BOUNDARY_ARN` | The boundary every same-account connector role carries. |
| `ARTIFACT_BUCKET` | Bucket that holds Worker artifacts and receives inventory reports. |
| `ASSET_API_EXECUTE_ARN` | Execute-API ARN granted to each Worker role. |
| `CHECKSUM_COMPUTE_QUEUE_URL`, `CHECKSUM_COMPUTE_QUEUE_ARN` | The asynchronous hash queue. |
| `CONNECTOR_LAMBDA_LAYERS`, `POWERTOOLS_LAYER_ARN`, `SHARED_UTILITIES_LAYER_ARN` | Layers attached to a same-account Worker. Placeholder ARNs are ignored. |
| `HEALTH_SNS_TOPIC_ARN` | Topic that receives connector alarms. |
| `ESCALATOR_FUNCTION_ARN` | The platform dead-letter escalator. |
| `QUEUE_STATS_TRIGGER_QUEUE_ARN` | Queue that receives the arrival nudge from each route. |
| `CONNECTOR_DELIVERY_ROLE_ARN`, `CONNECTOR_ROUTE_DLQ_ARN` | EventsV2 delivery role and failure queue. Empty where EventsV2 is unavailable. |
| `SYNC_LAMBDA_ARN` | The sync engine that a scheduled full sync starts. |
| `SCHEDULER_ROLE_ARN` | Role that EventBridge Scheduler assumes to start the sync engine. Trusted by the scheduler service in this account's default group, and allowed to start the sync engine only. |
| `UPLOAD_CORS_ALLOWED_ORIGINS` | Comma-separated origins for the upload CORS rule. The stack does not set it. |
| `RESOURCE_PREFIX`, `ENVIRONMENT` | Required to rebuild per-connector resource names. |

## Interfaces

- Routes: `GET /connectors/catalog`, `POST /connectors`, `POST /connectors/{connectorId}/test`,
  `POST /connectors/{connectorId}/rotate-external-id` and `DELETE /connectors/{connectorId}`, in
  [API](api.md).
- Permissions: `connectors:create`, `connectors:update` and `connectors:delete`.
- Lifecycle events for every status change: [events](events.md).
- Records: the connector item and the runtime resource records, described in
  [lifecycle](lifecycle.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `UNSUPPORTED_REGION` | 400 | A bucket in another account matches no active satellite. |
| `NO_WORKER_VERSION` | 409 | The version catalog has no Worker for the connector type. |
| `UNKNOWN_CONNECTOR_TYPE`, `UNDECLARED_CONNECTOR_TYPE`, `INVALID_CONFIG` | 400 | The create request names a type with no published version, a type that declares no settings, or settings that fail the declaration. See [lifecycle](lifecycle.md). |
| `PROVISIONING_FAILED` | 500 | A required provisioning step failed and was rolled back. The record is marked `error`. |
| `CONNECTOR_STORAGE_OVERLAP` | 409 | The new storage overlaps a connector of the tenant. See [lifecycle](lifecycle.md). |

## Limits

| Limit | Value |
|---|---|
| API function timeout | 35 seconds |
| Provisioning worker timeout | 5 minutes |
| Worker timeout, memory | 300 seconds, 1,024 MB |
| Ingestion queue visibility timeout | 1,800 seconds |
| Queue retention | 14 days |
| Redrive limit of the ingestion queue | 3 receives |
| Wait for the Worker to become active | 30 attempts, 2 seconds apart |
| External id grace window | 24 hours |

## Related

- [Overview](overview.md)
- [Event routing](routing.md)
- [Ingest](ingest.md)
- [Connector lifecycle](lifecycle.md)
- [Worker versions and retention](versions.md)
- [Deprovision](../deprovision/overview.md)
- [Satellite Regions](../../concepts/satellite-regions.md)

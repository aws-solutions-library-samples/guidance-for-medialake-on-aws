---
type: Domain Reference
title: Models events
description: The events that the Models service publishes and consumes, how they are delivered
  and which domains subscribe to them.
status: draft
owners:
- media-platform
sources:
- id: models-events
  title: backend/src/models/domain/events.ts
  resource: ../../../backend/src/models/domain/events.ts
- id: models-event-publisher
  title: backend/src/models/infra/event-publisher.ts
  resource: ../../../backend/src/models/infra/event-publisher.ts
- id: models-job-lifecycle
  title: backend/src/models/application/job-lifecycle.ts
  resource: ../../../backend/src/models/application/job-lifecycle.ts
- id: runtime-audit
  title: backend/src/models/runtime/audit.py
  resource: ../../../backend/src/models/runtime/audit.py
- id: models-service-construct
  title: infra/constructs/domain/models_service.py
  resource: ../../../infra/constructs/domain/models_service.py
- id: async-job-infra
  title: infra/constructs/domain/async_job_infra.py
  resource: ../../../infra/constructs/domain/async_job_infra.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Models events

## Delivery

The service publishes every event to the application event bus with source `media-lake.models`
(`infra/event-publisher.ts`). Every TypeScript event carries `source`, `detailType`,
`schemaVersion` (`1.0`), `tenantId` and `timestamp`. The publisher adds `eventId`, `correlationId`
and `performedBy` from the request context. EventBridge delivery is at least once, so consumers
deduplicate on the identifiers named below. The TypeScript events have no Python event classes.

The runtime control plane publishes its own audit events to the platform bus with the same source
and tenant `PLATFORM`. The audit stack's rule for all domain events indexes them.

## Published events

| Detail type | Published when | Main fields |
|---|---|---|
| `ModelInvoked` | An invocation succeeds, inline or in a worker. | `invocationId`, `logicalModelId`, `provider`, `providerModelId`, `invocationType`, `usage`, `cost`, `latencyMs`, `retryCount`, `aliasId`, `routeIndex`, `region`, prompt facts, `generation` (provenance snapshot), `sourceService`, `callerContext`. |
| `ModelInvocationFailed` | An invocation fails. A worker pairs it with `ModelJobCompleted`. | `invocationId`, `logicalModelId`, `error` (`code`, `message`), `routesTried`, `aliasId`. |
| `ModelJobCompleted` | A job reaches a terminal state, including a job that the sweeper or the dead-letter consumer closes. | `job_id`, `tenant_id`, `status` (`completed` or `failed`), `invocationType`, `logicalModelId`, `provider`, `providerModelId`, `statusUrl`, `error`. |
| `ModelStatusChanged` | A sync marks a stored `active` model as `removed`. | `modelId`, `oldStatus`, `newStatus`, `reason`. |
| `CatalogSynced` | A provider sync finishes. | `providerId`, `modelsDiscovered`, `added`, `updated`, `deprecated` (always 0), `removed`. |
| `AliasCreated`, `AliasUpdated`, `AliasDeleted` | An alias is written. | `aliasId`, plus `displayName`, `capability` and `routeCount` on create and `changes` on update. |
| `ProviderCreated`, `ProviderUpdated`, `ProviderDeleted` | A provider is written. | `providerId`, plus `displayName` and `type` on create and `changes` on update. |
| `PolicyCreated`, `PolicyUpdated` | The tenant policy is written. | `mode`, plus `changes` on update. |
| `ModelDeploymentStatusChanged` and the other runtime audit events | A runtime deployment changes status, or a runtime mutation runs. | `installation_id`, `deployment_id`, `driver_id`, `driver_version`, `location_id`, `from_status`, `to_status`, `error_code`, `status_reason`. |

`ModelInvoked` and `ModelInvocationFailed` are billing facts. `ModelJobCompleted` is a control
fact: the pipelines async job router uses it to resume executions that are waiting, so it is
published only for jobs.

## Consumed events

| Event | Source | Handling |
|---|---|---|
| `ProviderCreated` | `media-lake.models` | Starts an immediate catalog sync when the provider has `autoSyncModels`. |
| `ModelDeploymentStatusChanged` with `to_status` in `ready`, `failed`, `removed`, `draining` | `media-lake.models` | Invalidates the runtime descriptor cache and syncs the `internal` provider. |
| `ModelInvoked` | `media-lake.models` | The `cost-aggregator` updates the cost aggregates. |
| `WebhookReceived` with `kind: callback` and `event_source: media-lake.models` | `media-lake.webhooks` | The wake queue re-queues the job whose callback arrived. |
| `SageMaker Endpoint State Change` | `aws.sagemaker` | The `deploy_model` worker maps it to its deployment through the endpoint index. |
| Location events (`ModelLocationEnabled`, `ModelLocationDegraded`, `ModelLocationUpdated`, `ModelLocationDecommissionRequested`, `ModelLocationDecommissioned`) | `media-lake.models` | Re-plans the models whose placement follows the location set. |
| Signed location status | Location agents, on the `modelctl-status` bus | Verified by the status verifier. |

## Subscribers

| Subscriber | Event | Use |
|---|---|---|
| Pipelines async job router | `ModelJobCompleted` | Resumes the execution that waits for the job. `ModelInvoked` is not routed there, because it is also emitted for inline calls. |
| Pipelines model cost ledger | `ModelInvoked` | Projects one cost ledger row per invocation and execution, idempotent on the invocation id. |
| Prompts service | `ModelInvoked` | Attributes usage to a prompt through `promptId`. |
| Entities lineage projector | `ModelInvoked` | Materializes the model invocation vertex and its prompt and model version edges from `generation`. |
| Audit | Runtime audit events | Indexes them under tenant `PLATFORM`. |

## Related

- [Async jobs](async-jobs.md)
- [Pricing and cost](pricing-and-cost.md)
- [Catalog](catalog.md)
- [Runtime models](runtime-models.md)

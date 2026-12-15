---
type: Domain Topic
title: Models data model
description: The tables of the Models service, their keys, records, retention and the sweep
  index, plus the runtime control-plane table.
status: draft
owners:
- media-platform
sources:
- id: catalog-repository
  title: backend/src/models/infra/catalog-repository.ts
  resource: ../../../backend/src/models/infra/catalog-repository.ts
- id: invocation-repository
  title: backend/src/models/infra/invocation-repository.ts
  resource: ../../../backend/src/models/infra/invocation-repository.ts
- id: cost-repository
  title: backend/src/models/infra/cost-repository.ts
  resource: ../../../backend/src/models/infra/cost-repository.ts
- id: models-domain-types
  title: backend/src/models/domain/models.ts
  resource: ../../../backend/src/models/domain/models.ts
- id: models-stack
  title: infra/stacks/models_service_stack.py
  resource: ../../../infra/stacks/models_service_stack.py
- id: runtime-table-schema
  title: backend/src/models/runtime/infra/table_schema.py
  resource: ../../../backend/src/models/runtime/infra/table_schema.py
- id: runtime-enums
  title: backend/src/models/runtime/state/enums.py
  resource: ../../../backend/src/models/runtime/state/enums.py
---

# Models data model

## Overview

The service stores records in three DynamoDB tables. The catalog table holds the provider
registry, provider models, aliases, the tenant policy and the budget configuration. The
invocations table holds invocation records, async job records and cost aggregates. The runtime
table holds the self-hosted model control-plane records. The two TypeScript tables use the
partition key `PK = TENANT#{tenantId}` and a sort key `SK` whose prefix names the record type.

## Rules and behaviour

### Catalog table

The catalog table has a partition key `PK` and a sort key `SK`, no secondary index, and a
DynamoDB stream with new and old images. The stream feeds the search indexer.

| Record | Sort key | Content |
|---|---|---|
| Provider | `PROVIDER#{providerId}` | Display name, `type`, `status` (`active`, `inactive`), `credentialRef`, `config` (`region`, `autoSyncModels`, Hugging Face settings), health band, last sync time, model count, `autoPopulated`, version. |
| Provider model | `PROVIDER_MODEL#{providerId}#{providerModelId}` | The model row described below. |
| Alias | `ALIAS#{aliasId}` | Display name, `capability`, `routingStrategy`, ordered `routes`, `retryConfig`, `status` (`active`, `deprecated`, `removed`), `enabled`, `teamId`, tags, version. |
| Model policy | `MODEL_POLICY` | One record per tenant: `mode` (`allowlist`, `blocklist`, `open`), `allowedModels`, `blockedModels`, `allowCustomModels`, `allowTrainingEligibleModels`, `allowGlobalCrossRegionInference`, `requireNamedAlias`, `allowedLocations`, `allowedJurisdictions`. |
| Budget configuration | `BUDGET_CONFIG` | Budget limits of the tenant. |

A provider model row carries these facts:

| Field group | Fields |
|---|---|
| Identity | `providerId`, `providerModelId`, `modelName`, `providerName`, `region`. |
| Shape | `inputModalities`, `outputModalities`, `responseStreamingSupported`, `inferenceTypesSupported`, `transport` (`http-openai`, `internal-lambda`, `internal-sagemaker`). |
| Bedrock routing | `geoInferenceProfileId`, `globalInferenceProfileId`, `inferenceProfileRegion`. |
| Lifecycle | `status` (`active`, `preview`, `deprecated`, `removed`), `lastSyncedAt`. |
| Price | `pricing`, a rate card with its source. |
| Capability specs | `mediaEmbedding`, `audioAnalysis`, `speech`, `decision`, `vision`, `segmentation`. |
| Governance | `trainsOnInput`, `access` (`enabled`, `request_access`), `unsupportedReason`. |
| Display | `metadata`, `category`, `description`, `creditsPerMinute`. |
| Origin | `huggingface` (repository, mapped id, task, trust, license) and `selfHosted` facts. |

### Invocations table

The invocations table has a partition key `PK`, a sort key `SK`, a time-to-live attribute `ttl`
and a DynamoDB stream with new and old images. It has one global secondary index, `SweepIndex`.

| Record | Sort key | Time to live | Content |
|---|---|---|---|
| Invocation | `INV#{executedAt}#{invocationId}` | 7 days | Logical and provider model ids, alias and route index, `invocationType`, `mode` (`sync`, `async`), prompt facts, caller attribution, `usage`, `cost`, latency, retry count, routes tried, `status` (`success`, `error`), `errorCode`. |
| Job | `JOB#{jobId}` | 90 days | Request payload, result, media outputs, `status`, timing (`queuedAt`, `startedAt`, `completedAt`), deadlines, lease, poll generation, handles, cost and usage. |
| Monthly cost aggregate | `COST#MONTH#{yyyy-MM}#{providerModelId}` | none | One item per month and provider model, incremented in place. Cost is held as an integer count of small currency units so sums are exact. |
| Daily cost aggregate | `COST#DAY#{yyyy-MM-dd}#{providerModelId}` | about 400 days | The same counters per day. |
| Dedup marker | `DEDUP#{invocationId}` | about 2 days | Makes a redelivered `ModelInvoked` event a no-op. A single transaction claims the marker and adds to both aggregates. |

A job status is one of `queued`, `processing`, `succeeded` and `failed`.

`SweepIndex` is a sparse index with partition key `SWEEP_PK` and sort key `SWEEP_SK`, and an
`INCLUDE` projection of the fields that the sweeper reads (`tenantId`, `jobId`, `status`,
`deadlineAt`, `leaseUntil`, `invocationType`, `logicalModelId`, `provider`, `providerModelId`,
`aliasId`, `routeIndex`). A job row carries `SWEEP_PK = NONTERMINAL#{shard}` and
`SWEEP_SK = {deadlineAt}#{jobId}` while it is `queued` or `processing`. The shard is the FNV-1a hash
of the job id modulo 4. `createJob` writes both attributes, a change of `deadlineAt` moves
`SWEEP_SK`, and every terminal transition removes both in the same update. A job with no
parseable deadline is not in the index, and the sweeper does not close it. `listJobs` reads the
base table with `PK` and `begins_with(SK, 'JOB#')`.

### Runtime table

The runtime control plane stores its records in the table `{prefix}-{env}-models-runtime`. Each
item has an `item_kind` attribute. The kinds are `model`, `version`, `artifact_set`,
`artifact_replica`, `deployment`, `deployment_uniqueness`, `source_uniqueness`, `plan`, `preview`,
`preflight`, `hub_token`, `hub_package`, `rollout`, `location`, `stream` and `request`. The table
has four global secondary indexes: `status-index`, `endpoint-index`, `location-index` and
`satellite-attachment-index`. It has a `ttl` attribute. The attribute names are snake_case in
storage and camelCase in the API.

The persisted status sets are:

| Record | Statuses |
|---|---|
| Model (`aggregate_status`, derived) | `installing`, `ready`, `degraded`, `unavailable`, `upgrading`, `removing`, `removed` |
| Version | `available`, `removing`, `removed` |
| Artifact set | `queued`, `building`, `staging`, `ready`, `failed`, `removing`, `removed` |
| Artifact replica | `pending`, `replicating`, `verifying`, `ready`, `failed`, `removing`, `removed`, `cleanup_pending`, `cleanup_abandoned` |
| Deployment | `queued`, `waiting_for_artifacts`, `provisioning`, `waiting_for_capacity`, `ready`, `updating`, `draining`, `removed`, `failed`, `cleanup_pending`, `cleanup_abandoned` |
| Rollout | `running`, `baking`, `aborting`, `rolling_back`, `rollback_failed`, `completed`, `aborted`, `rolled_back` |
| Plan | `pending`, `applied`, `rejected`, `expired`, `superseded` |
| Preview | `applicable`, `refused`, `consumed`, `expired` (derived at read time) |
| Preflight | `running`, `passed`, `refused`, `failed`, `consumed`, `expired` (derived at read time) |

## Interfaces

Routes read and write these tables through the repositories in `backend/src/models/infra/`
(TypeScript) and `backend/src/models/runtime/infra/` (Python). No other domain reads these
tables. Other domains learn about changes through events listed on [Events](events.md).

## Limits

- DynamoDB limits an item to 400 KB. `createJob` and `markSucceeded` move a request or result
  that does not fit into the `models/{tenantId}/` prefix of the runtime-data bucket and keep a reference on the job record.
  That bucket expires objects after `working_artifact_expiration_days` days, or 90 days when the value is unset.
- A runtime transaction that would exceed the DynamoDB transaction size is refused with
  `TRANSACTION_TOO_LARGE`.

## Related

- [Async jobs](async-jobs.md)
- [Invocation history](invocation-history.md)
- [Runtime models](runtime-models.md)
- [Catalog](catalog.md)

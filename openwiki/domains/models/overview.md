---
type: Domain Overview
id: domain-models
title: Models
description: The Models service catalogs AI providers and models, invokes them for every other
  service, runs long invocations as queued jobs, records usage and cost, and manages self-hosted
  runtime models.
status: draft
owners:
- media-platform
resource_refs:
- runtime:nodejs
- stack:ModelsServiceStack
- stack:ModelRuntimeStack
sources:
- id: backend-src-models
  title: backend/src/models
  resource: ../../../backend/src/models
- id: models-router
  title: backend/src/models/api/router.ts
  resource: ../../../backend/src/models/api/router.ts
- id: models-runtime
  title: backend/src/models/runtime
  resource: ../../../backend/src/models/runtime
- id: models-stack
  title: infra/stacks/models_service_stack.py
  resource: ../../../infra/stacks/models_service_stack.py
- id: models-service-construct
  title: infra/constructs/domain/models_service.py
  resource: ../../../infra/constructs/domain/models_service.py
- id: model-runtime-stack
  title: infra/stacks/model_runtime_stack.py
  resource: ../../../infra/stacks/model_runtime_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
---

# Models

## Purpose

The Models service is the single entry point through which Media Lake calls AI models. It keeps
a catalog of providers and their models, resolves a model reference to one concrete provider
model, enforces the tenant's model policy, calls the provider, and records what the call used and
cost. Pipelines, agents, the search service and the web application call it instead of calling
providers directly.

## Responsibilities

The service owns:

- the provider registry and the model catalog, including nightly and on-demand synchronization
  with each provider;
- named aliases that map a logical name to ordered provider-model routes;
- the tenant model policy: which models a tenant may reach, training eligibility, global
  cross-Region routing and named-alias enforcement;
- synchronous and queued invocation: chat, structured output, embeddings, reranking, decisions,
  vision, segmentation, image, audio and video generation, transcription, batch inference and
  audio analysis;
- the asynchronous job engine: queue, worker, leases, re-drives, deadlines and failure closure;
- usage measurement, cost calculation, price rates, cost aggregates and the invocation history;
- saving generated media into a managed storage root;
- the self-hosted runtime-model control plane: installations, versions, deployments, rollouts,
  locations, preflights and Hugging Face import.

It does not own:

| Concern | Owner |
|---|---|
| Prompt text, versions and compilation | [Prompts](../prompts/overview.md) |
| Credentials for a provider account | [Integrations](../integrations/overview.md) |
| Registering a saved file as an asset | [Connectors](../connectors/overview.md) and [Assets](../assets/overview.md) |
| Running pipeline nodes that call models | [Pipelines](../pipelines/overview.md) and [Nodes](../nodes/overview.md) |
| Vector indexes that hold embeddings | [Indexes](../indexes/overview.md) |
| Provider webhook intake and signature checks | [Integrations](../integrations/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Provider | A tenant-scoped registration of one inference provider, identified by a provider id and a provider type. |
| Provider model | One model row that a provider lists, with its modalities, transport, rates and access facts. |
| Alias | A named, ordered list of routes. A caller that names an alias gets the first usable route. |
| Model reference | How a request names a model: an alias or a direct provider and provider model id. |
| Policy | The tenant's single model policy record: allowlist, blocklist or open mode, and the consent flags. |
| Invocation | One call to a provider, recorded in the invocation table. |
| Job | An invocation that runs on the queue. It has a job id, a status and a deadline. |
| Rate card | The unit prices of one model. Cost is quantity times rate. |
| Installation | A self-hosted runtime model managed by the runtime control plane. |
| Deployment | One running copy of an installation version in a location. |
| Location | A place where deployments run: the home account or an attached satellite. |

Detail pages:

| Page | Content |
|---|---|
| [Data model](data-model.md) | Tables, keys and records. |
| [Catalog](catalog.md) | Providers, provider models, aliases, synchronization, capabilities and access. |
| [Policy and routing](policy-and-routing.md) | Policy evaluation, route selection, Regions and inference profiles. |
| [Invocation](invocation.md) | The invocation routes, request validation, structured output and saving media. |
| [Async jobs](async-jobs.md) | The queue, worker, leases, deadlines, sweeper and provider-task runner. |
| [Providers](providers.md) | Provider adapters, TwelveLabs, Bedrock Pegasus, Meta and the safe fetch rules. |
| [AudioShake](audioshake.md) | The AudioShake provider and its audio analysis pipeline. |
| [Pricing and cost](pricing-and-cost.md) | Usage units, rates, price list resolution and cost aggregates. |
| [Invocation history](invocation-history.md) | The hot, search and archive tiers of invocation records. |
| [Runtime models](runtime-models.md) | The self-hosted runtime-model control plane. |
| [Runtime model operations](runtime-operations.md) | Locations, placement, rollouts, workers and alarms of the runtime control plane. |
| [API](api.md), [Events](events.md), [Architecture](architecture.md) | Reference pages. |

## Architecture

```mermaid
flowchart LR
  Caller[Pipelines, agents, web app] --> APIGW[API Gateway /models]
  APIGW --> Api[models-api Lambda]
  APIGW --> RApi[modelctl-api Lambda]
  Api --> Catalog[(ModelCatalog table)]
  Api --> Inv[(ModelInvocations table)]
  Api --> Provider[Provider APIs]
  Api -->|queued work| Queue[async-jobs SQS queue]
  Queue --> Worker[async-job-worker]
  Worker --> Inv
  Worker --> Provider
  Worker -->|re-drive| Queue
  Sweeper[async-job-sweeper] --> Inv
  Sync[catalog-sync] --> Catalog
  Sync --> Provider
  Catalog -->|stream| SIdx[models-search-indexer]
  Inv -->|stream| Proj[invocations projector]
  Inv -->|stream| IIdx[invocations indexer]
  Proj --> Arch[invocations archiver]
  Arch --> Cold[(Iceberg cold tier)]
  RApi --> RT[(models-runtime table)]
  Reconcile[deploy_model worker] --> RT
  Worker --> Bus[EventBridge bus]
  Bus --> Cost[cost-aggregator]
  Cost --> Inv
```

The diagram shows the request path from callers to the two API Lambdas, the queue that carries
long invocations to the worker, the workers that keep the catalog, history and costs current, and
the separate runtime control plane with its own table.

Two stacks deploy the service. `ModelsServiceStack` creates the catalog and invocations tables, the
cold-tier export, and the `ModelsService` construct with its Lambdas, queues and schedules.
`ModelRuntimeStack` creates the runtime table, the image and artifact stores, the build and
preflight state machines and `modelctl-api`. `ModelsServiceStack` does not depend on
`ModelRuntimeStack`; it publishes the `/models` resource id so that `/models/runtime` mounts
beneath it, and API Gateway routes the more specific resource to `modelctl-api`.

The TypeScript API handler is a hand-built dispatcher in `backend/src/models/api/router.ts`. It
holds an ordered table of `route(method, path, handler)` entries compiled to regular expressions,
strips the `/v1/models` or `/models` prefix, and returns 404 for an unmatched route. Literal paths
are registered before parametric ones so that a parameter cannot shadow them. The runtime control
plane is a separate Python Lambda, described in [Runtime models](runtime-models.md). The full
component list is on [Architecture](architecture.md).

## Data model

```mermaid
erDiagram
  CATALOG_ITEM {
    string partition_key PK "TENANT#id"
    string sort_key "ALIAS#id, PROVIDER#id, PROVIDER_MODEL#provider#model, MODEL_POLICY, BUDGET_CONFIG"
  }
  INVOCATION_ITEM {
    string partition_key PK "TENANT#id"
    string sort_key "INV#executedAt#invocationId, JOB#jobId, cost aggregates, DEDUP#invocationId"
    string sweep_pk "NONTERMINAL#shard (jobs only)"
    string sweep_sk "deadlineAt#jobId (jobs only)"
    number ttl
  }
  RUNTIME_ITEM {
    string partition_key PK "model, version, deployment, rollout, location, preflight records"
    string sort_key
  }
  CATALOG_ITEM ||--o{ INVOCATION_ITEM : "referenced by model id"
```

The diagram shows the three tables and the key shape that each uses. [Data model](data-model.md)
describes every record.

## Interfaces

The HTTP API has two parts. The TypeScript API serves `/models/...` (also reachable as
`/v1/models/...`) for invocation, jobs, catalog, aliases, policies, providers and usage. The
Python control plane serves `/models/runtime/...`. Both are authorized by the shared custom
authorizer using `backend/src/auth/custom_authorizer/route_permissions.py`. [API](api.md) lists
every route.

| Group | Routes | Permission |
|---|---|---|
| Invocation | `POST` `/models/invoke`, `/embed`, `/rerank`, `/decide`, `/vision`, `/segment`, `/generate/image`, `/generate/audio`, `/generate/video`, `/batch`, `/test` | `models:invoke` |
| Jobs | `GET` `/models/jobs`, `/models/jobs/{jobId}` | `models:read` |
| Save generated media | `POST` `/models/jobs/{jobId}/save` | `assets:create` |
| Catalog reads | `GET` `/models/search`, `/selectable`, `/provider-models`, `/provider-models/facets`, `/providers`, `/providers/{providerId}`, `/providers/{providerId}/models`, `/providers/{providerId}/huggingface`, `/policies`, `/policies/{policyId}` | `models:read` |
| Provider writes | `POST` `/models/providers`, `PATCH` and `DELETE` `/models/providers/{providerId}`, `POST` `/models/providers/{providerId}/sync` | `models:create`, `models:update`, `models:delete` |
| Policies | `POST` `/models/policies`, `PATCH` `/models/policies/{policyId}` | `models:create`, `models:update` |
| Aliases | `GET` `/models`, `GET`, `POST` `/models/aliases`, `GET`, `PATCH`, `DELETE` `/models/aliases/{aliasId}` | `models.aliases:list`, `read`, `create`, `update`, `delete` |
| Usage and pricing | `GET` `/models/usage`, `/usage/cost`, `/usage/models/{modelId}`, `/invocations`, `/pricing/rates` | `models:read` |
| Runtime reads | `GET` `/models/runtime...` | `platform.models:read`, `platform.locations:read` |
| Runtime writes | `POST`, `PUT`, `PATCH`, `DELETE` `/models/runtime...` | `platform.models:manage`, `platform.locations:manage` |

`GET` `/models/health` requires `platform.observability:read`. There is no transcription route:
transcription is an invocation of mode `audio-transcribe` that runs as a queued job.

The service emits events on the application event bus with source `media-lake.models` and
consumes events from the webhooks service and from its own runtime control plane. See
[Events](events.md).

## Configuration

| Key | Effect |
|---|---|
| `models.runtime.experimental_drivers` | Driver ids that an `experimental` runtime driver may be installed under. Honoured only in a nonprod environment. |
| `models.runtime.home_location.residency.jurisdictions`, `.tags` | Residency labels that the `home` location attests. Placement matches them against a model's residency requirements. |
| `models.runtime.locations.accounts`, `.organization_id` | Accounts, or an AWS Organization, in which the location manager may assume a location role. Empty means no location is reachable. |
| `models.huggingface.admin_import` | When `true`, an administrator may import a Hugging Face repository outside the reviewed catalog. Default `false`. |
| `cold_retention_days`, `cold_storage_class`, `cold_partition_granularity` (stack properties) | Retention in days (default `0`, never expire), storage class (default `INTELLIGENT_TIERING`) and partition unit (default `day`) of the cold invocation export. The deployment entry point does not pass them, so the defaults apply. |

Environment variables of the Lambdas are listed per component on [Architecture](architecture.md).
Per-tenant behaviour (providers, aliases, the policy) is data in the catalog table, not deploy
configuration.

## Dependencies

| Dependency | Use |
|---|---|
| Amazon Bedrock | Foundation models, inference profiles, async invocation and price list. |
| Third-party provider APIs | fal, Fireworks, Meta, TwelveLabs, Higgsfield, ElevenLabs, AudioShake and Hugging Face. |
| Amazon Transcribe | Batch transcription. |
| Amazon SageMaker and Lambda | Hosting of self-hosted runtime models. |
| DynamoDB, SQS, EventBridge, S3, KMS | Tables, queues, events, async output and artifacts, encryption. |
| OpenSearch | The model search index and the invocation fast tier. |
| S3 Tables (Iceberg) and Athena | The invocation cold tier. |
| [Integrations](../integrations/overview.md) | Provider credentials, resolved at call time. |
| [Prompts](../prompts/overview.md) | Prompt references in a request. |
| [Assets](../assets/overview.md) | Resolution of an asset reference to bytes. |
| The webhooks service | Delivers verified provider callbacks that wake a job. |
| [Pipelines](../pipelines/overview.md) | Consumes `ModelJobCompleted` through the async job router. |

## Security and tenancy

- Every record in the catalog and invocation tables carries the partition key `TENANT#{tenantId}`.
  A route reads the tenant from the authorizer context, never from the request body.
- Provider credentials are never stored in the catalog. A provider holds a credential reference to
  an integration, and the key is resolved when a call is made.
- The tenant policy is evaluated for every invocation, in a fixed order described in
  [Policy and routing](policy-and-routing.md). A model whose provider may train on inputs is
  refused unless the tenant allows it.
- URLs supplied by callers or returned by providers are fetched only through the safe fetch rules
  on [Providers](providers.md).
- The API and the job worker hold `aws-marketplace:Subscribe` and `aws-marketplace:ViewSubscriptions`
  on all resources, because Bedrock subscribes the account to a third-party model on first use
  through the invoking role, and the actions take no resource ARN. The stack's tests fail when
  another role gains the action.
- Callers state their identity with the `X-Source-Service` header and an optional `callerContext`.
  The service records both and does not treat the header as authenticated on its own.
- Runtime control-plane mutations require an `Idempotency-Key` header and the
  `platform.models:manage` permission.

## Limits

| Limit | Value |
|---|---|
| Async job worker runtime | 15 minutes per invocation of the function |
| Async jobs queue visibility timeout | 16 minutes |
| Async jobs queue retention | 14 days |
| Invocation record time to live | 7 days |
| Job record time to live | 90 days |
| `waitSeconds` on a job read | at most 25 seconds |
| Sweeper batch | at most 200 jobs per run, every 5 minutes |
| Idempotency key length | 256 characters |
| Derived idempotency window | 5 minutes |
| Rerank documents | 1 to 100, each at most 8,192 characters |
| Temperature | 0 to 2 |
| `maxTokens` | 1 to 1,000,000 |

Provider-specific limits are on the pages for each provider.

## Operations

| Task | Mechanism |
|---|---|
| Refresh the catalog | Nightly at 03:00 UTC, when a provider is created, and when a runtime deployment reaches `ready`, `failed`, `removed` or `draining`. `POST` `/models/providers/{providerId}/sync` runs it on demand. |
| Close lost jobs | The sweeper runs every 5 minutes and fails a queued or processing job that is past its deadline and holds no live lease, with `JOB_TIMEOUT`. |
| Dead-lettered jobs | `async-job-dlq` records a terminal failure for each message that reaches the dead-letter queue. |
| Cold retention | `invocations_archiver.retention` runs daily at 04:30 UTC. |
| Runtime reconcile | `deploy_model` reconciles every 15 minutes. A liveness alarm fires when no run is published for 30 minutes. |
| Seed | A custom resource writes the Bedrock provider and the Amazon Transcribe provider with its single `batch` model, then invokes the catalog sync. |

Alarms on queue depth and dead-letter queues go to the platform alarm topic. Metrics use the
models metrics namespace; the runtime control plane publishes to `MediaLake/ModelRuntime`.
`openwiki/runbooks/runbook-runtime-models.md` and `openwiki/runbooks/runbook-hub-gated-models.md`
and `openwiki/runbooks/runbook-runtime-model-locations.md` describe the runtime alarms, locations and the gated-model refusals.

## Related

- [Domain layering](../../concepts/domain-layering.md)
- [Provenance](../../concepts/provenance.md)
- [Prompts](../prompts/overview.md)
- [Pipelines](../pipelines/overview.md)
- [Indexes](../indexes/overview.md)
- [Assets](../assets/overview.md)

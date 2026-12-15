---
type: Domain Reference
title: Models architecture
description: The components of the Models service, what triggers each worker, the stores it uses,
  and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:ModelsServiceStack
- stack:ModelRuntimeStack
sources:
- id: models-stack
  title: infra/stacks/models_service_stack.py
  resource: ../../../infra/stacks/models_service_stack.py
- id: models-service-construct
  title: infra/constructs/domain/models_service.py
  resource: ../../../infra/constructs/domain/models_service.py
- id: model-runtime-stack
  title: infra/stacks/model_runtime_stack.py
  resource: ../../../infra/stacks/model_runtime_stack.py
- id: models-api-router
  title: backend/src/models/api/router.ts
  resource: ../../../backend/src/models/api/router.ts
- id: models-workers
  title: backend/src/models/workers
  resource: ../../../backend/src/models/workers
- id: models-runtime
  title: backend/src/models/runtime
  resource: ../../../backend/src/models/runtime
provenance:
  extracted:
  - '0 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '0 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: boto3_put_events.'
  - 'DynamoDB table_name values declared in the service stack: ColdTier.MODELS_INVOCATIONS_TABLE, DDBConst.MODELS_CATALOG_TABLE, DDBConst.MODELS_INVOCATIONS_TABLE.'
  - '4 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Models service.
---

# Models architecture

## Components

```mermaid
flowchart LR
  client[API clients] --> gw[API Gateway]
  gw --> api[models-api]
  gw --> rapi[modelctl-api]
  api --> cat[(ModelCatalog)]
  api --> inv[(ModelInvocations)]
  api --> jq[[async-jobs queue]]
  jq --> worker[async-job-worker]
  worker --> inv
  worker --> prov[Provider APIs]
  worker --> aout[(runtime-data bucket, models/)]
  worker --> jq
  dlq[[jobs DLQ]] --> dlqfn[async-job-dlq]
  sweep[async-job-sweeper] --> inv
  wake[[wake queue]] --> wakefn[async-job-wake]
  wakefn --> jq
  bus{{Event bus}} --> wake
  bus --> cost[cost-aggregator]
  bus --> sync[catalog-sync]
  cost --> inv
  sync --> cat
  cat -- stream --> sidx[models_search_indexer]
  sidx --> os[(OpenSearch)]
  inv -- stream --> proj[invocations_projector]
  inv -- stream --> iidx[invocations_indexer]
  proj --> aq[[archival queue]]
  aq --> arch[invocations_archiver]
  arch --> ice[(Iceberg cold tier)]
  iidx --> os
  rapi --> rt[(models-runtime)]
  dm[deploy_model] --> rt
  dm --> sm[SageMaker and Lambda drivers]
  sfn[modelctl-build and preflight] --> dm
```

The diagram shows the API Lambdas, the async job path, the event driven workers, the stream
consumers that feed search and the cold tier, and the runtime control plane.

`ModelsServiceStack` deploys the first group and `ModelRuntimeStack` deploys the runtime control
plane. The API Lambda `models-api` runs inside the VPC so that it can reach OpenSearch. It holds the
route table of `backend/src/models/api/router.ts`.

## Workers

| Worker | Runtime | Trigger | Purpose |
|---|---|---|---|
| `models-api` | Node.js | API Gateway, `/models` | All routes of the TypeScript API. |
| `models-catalog-sync` | Node.js | Schedule at 03:00 UTC; `ProviderCreated`; `ModelDeploymentStatusChanged`; manual sync | Discover models and prices. Reserved concurrency 1. |
| `models-async-job-worker` | Node.js | The `models-async-jobs` queue, batch size 1, concurrency up to 500 | Run queued invocations. |
| `models-async-job-dlq` | Node.js | The jobs dead-letter queue | Close jobs that never completed. |
| `models-async-job-sweeper` | Node.js | Schedule, every 5 minutes | Close jobs past their deadline. |
| `models-async-job-wake` | Node.js | The `models-async-job-wake` queue, fed by `WebhookReceived` | Re-queue a job at a provider callback. |
| `models-cost-aggregator` | Node.js | `ModelInvoked` | Update cost aggregates. |
| `models-transfer-broker` | Node.js | Synchronous invoke by the job worker | Copy one job input into a satellite location. |
| `models_search_indexer` | Python | `ModelCatalog` stream, batch 25 | Index catalog rows into `models-0001`. |
| `invocations_projector` | Python | `ModelInvocations` stream, batch 100 | Project invocation rows onto the conformed fact. |
| `invocations_archiver` | Python | The archival queue, batch 1,000 or 60 seconds, concurrency 1 | Merge facts into Iceberg. |
| `invocations_indexer` | Python | `ModelInvocations` stream, batch 100 | Index invocation facts into OpenSearch. |
| `invocations_archiver.archive_reader` | Python | Invoked by `models-api` | Read the archive tier. |
| `invocations_archiver.retention` | Python | Schedule, daily at 04:30 UTC | Expire cold partitions. |
| `models-seed-provider` | Python | CloudFormation custom resource | Seed the Bedrock and Amazon Transcribe providers. |
| `modelctl-api` | Python | API Gateway, `/models/runtime`; schedule every 30 minutes | Runtime control plane routes and platform models. |
| `modelctl-deploy-model` | Python | Commands; SageMaker endpoint events; reconcile every 15 minutes | Drive deployments. |
| `modelctl-locations` | Python | Schedule every 2 minutes | Advance satellite locations. |
| `modelctl-status-verifier` | Python | The `modelctl-status` bus | Verify signed location status. |
| `modelctl-build-*`, `modelctl-preflight-finalizer` | Python | Step Functions | Resolve, verify and finalize builds and preflights. |

Every stream mapping retries three times, bisects failed batches, reports partial batch failures
and sends failures to a dead-letter queue.

## Stores

| Store | Purpose |
|---|---|
| `ModelCatalog` DynamoDB table | Providers, models, aliases, policy. Stream enabled. |
| `ModelInvocations` DynamoDB table | Invocations, jobs, cost aggregates. Stream enabled, TTL, `SweepIndex`. |
| `models-runtime` DynamoDB table | Runtime control plane records. |
| `models-async-jobs`, `models-async-job-wake`, `models-invocations-archival` queues | Job execution, callback wake and the archival buffer. |
| `models/{tenantId}/` in the runtime-data bucket | Bedrock asynchronous output (`embed/{jobId}/`), oversized job payloads and presigned media. The bucket blocks public access, enforces SSL and allows CORS for ranged reads. Bedrock writes with the caller's credentials, so the platform key is named in `s3OutputDataConfig.kmsKeyId`. The Models roles hold `models/*` only. |
| Pipeline-data bucket, prefix `audio-models/audioshake/` | AudioShake inputs and outputs. |
| `modelctl-images` repository and `modelctl-artifacts` bucket | Runtime model images and artifacts. |
| OpenSearch `models-0001` and the invocations alias | Model search and the invocation fast tier. |
| S3 Tables Iceberg table | The invocation cold tier. |
| Secrets Manager | The end-user id salt and the Hub import token. |

The API Lambda has environment variables for the two tables, OpenSearch, the jobs queue, the async
output bucket, `UPLOADS_BUCKET` (the intake bucket for saved media, which when empty makes the save
route answer 503), `MEDIA_BUCKET_OWNER_ACCOUNT_ID`, `PIPELINE_BUCKET`, `DERIVED_BUCKET`, the runtime
table name, the platform API base URL and `INVOCATIONS_ARCHIVE_READER_FUNCTION`.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
> `models` is mostly TypeScript: its HTTP routes are in `api/router.ts`. The self-hosted runtime-model control plane is Python under `runtime/`, with its own `@app` routes (`runtime/api/routes/`, mounted at `/models/runtime`). Both route sets are in the generated API tables below.
<!-- generated:facts:end -->

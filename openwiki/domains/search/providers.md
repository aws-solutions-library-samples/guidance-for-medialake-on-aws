---
type: Domain Topic
title: Search providers
description: The per-tenant Bedrock managed knowledge base that Search offers as an extra retrieval lane, its lifecycle, provisioning worker, source mirror and retrieval.
status: draft
owners:
- media-platform
sources:
- id: search-providers-route
  title: backend/src/search/api/routes/providers.py
  resource: ../../../backend/src/search/api/routes/providers.py
- id: search-provider-domain
  title: backend/src/search/domain/search_provider.py
  resource: ../../../backend/src/search/domain/search_provider.py
- id: search-provider-events
  title: backend/src/search/domain/provider_events.py
  resource: ../../../backend/src/search/domain/provider_events.py
- id: search-provider-store
  title: backend/src/search/infra/provider_store.py
  resource: ../../../backend/src/search/infra/provider_store.py
- id: search-provisioner
  title: backend/src/search/workers/provision_search_provider/handler.py
  resource: ../../../backend/src/search/workers/provision_search_provider/handler.py
- id: search-live-assets
  title: backend/src/search/workers/provision_search_provider/live_assets.py
  resource: ../../../backend/src/search/workers/provision_search_provider/live_assets.py
- id: search-bedrock-kb-gateway
  title: backend/src/search/infra/bedrock_kb_gateway.py
  resource: ../../../backend/src/search/infra/bedrock_kb_gateway.py
- id: search-kb-source-mirror
  title: backend/src/search/infra/kb_source_mirror.py
  resource: ../../../backend/src/search/infra/kb_source_mirror.py
- id: search-provider-retrieval
  title: backend/src/search/infra/provider_retrieval.py
  resource: ../../../backend/src/search/infra/provider_retrieval.py
- id: search-stack
  title: infra/stacks/search_service_stack.py
  resource: ../../../infra/stacks/search_service_stack.py
- id: search-constants
  title: infra/constants/_services/search.py
  resource: ../../../infra/constants/_services/search.py
- id: regions
  title: infra/constants/_regions.py
  resource: ../../../infra/constants/_regions.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Search providers

## Overview

A search provider is a retrieval lane that the tenant owns outside OpenSearch. The one supported
kind, `bedrock_managed_kb`, is an Amazon Bedrock managed knowledge base built on the TwelveLabs
Marengo Embed 3.0 model. Each tenant has at most one. An operator adds it through the API, and
the provisioning worker creates the knowledge base, mirrors the tenant's viewing proxies into a
source bucket, runs the ingestion jobs and removes everything when the provider is deleted. A
profile uses the provider through a channel of kind `provider`. The default profile does not
declare one.

Listing and reading providers need `search:read`. Creating, deleting and syncing a provider need
`search:update`.

## Rules and behaviour

### Creating a provider

`POST /search/providers` reads these members. The route validates them and answers 202 with the
row in status `provisioning`, after it records the provider and publishes `SearchProviderRequested`.

| Member | Default | Rule |
|---|---|---|
| `kind` | `bedrock_managed_kb` | Must be `bedrock_managed_kb`. |
| `name` | none | Required, not blank. |
| `description` | empty | Cut to 500 characters. |
| `audioSegmentation`, `videoSegmentation` | `{method: dynamic, durationSec: 4}` | `method` is `dynamic` (a minimum duration) or `fixed`. `durationSec` is an integer from 1 to 30. |
| `includeImages` | `true` | Whether image proxies are mirrored. |
| `rerank` | `none` | `none` or `cohere` (Cohere Rerank 3.5). |
| `retrieveDepth` | 50 | An integer from 1 to 100. |

The provider id is `sp-` followed by 12 hexadecimal characters. The Region is the function's own
Region. A Region outside the supported set is refused. A tenant that already has a provider gets a
409. The provider row and the active-provider pointer are written in one transaction, so two
concurrent requests cannot both succeed.

### The provisioning worker

The `provision_search_provider` worker consumes the `search-providers` queue one message at a time
and keeps no state of its own; the provider row is the state. Each step saves the row with an
optimistic revision check, and a conflicting write is dropped in favour of the newer row. A step
that waits for Bedrock sends a delayed message to the same queue (30 seconds) instead of sleeping.

| Event | Handling |
|---|---|
| `SearchProviderRequested` | Provision: create the knowledge base, wait until it is `ACTIVE`, create the data source, wait until it is `AVAILABLE`, then start the first sync. Ignored unless the row is still `provisioning`. |
| `SearchProviderSyncRequested` | Sync. Ignored for a provider that is `deleting` or `failed`. A `provisioning` provider continues provisioning. With a `poll_job_id` the step polls that ingestion job; without one it starts a sync. |
| `SearchProviderDeletionRequested` | Delete. |
| `SearchProviderAutoSyncDue` | Start a sync when its stamp is still the row's pending stamp. |
| `RepresentationRegistered` | Arm an automatic sync. |
| `TenantDeletionRequested` | Delete the tenant's provider. |

**Knowledge base.** The knowledge base is managed and named `{prefix}-{env}-kb-{tenantId}-{providerId}`,
cut to 100 characters, and tagged `medialake:deployment` and `medialake:tenant`. It uses the model
`twelvelabs.marengo-embed-3-0-v1:0` with `FLOAT32` embeddings, the provider's audio and video
segmentation, and the shared supplemental storage bucket. One service role is shared by all
knowledge bases. The data source is a managed S3 connector over the mirror bucket with the inclusion
prefix `kb-source/{tenantId}/`, multimodal embedding parsing, and the deletion policy `DELETE`. The
worker registers the knowledge base and the data source in the runtime resource registry.

**Source mirror.** The data source reads a mirror bucket that is separate from the supplemental
bucket and from the derived bucket, so it holds nothing but viewing proxies. The worker lists
`tenant/{tenantId}/` in the derived bucket, keeps the files `proxy.mp4` and `proxy.mp3` (and `proxy.webp` when `includeImages` is set)
and copies each to `kb-source/{tenantId}/assets/{assetId}/representations/{representationId}/{file}`.
An object whose entity tag already matches is skipped. Only live assets are mirrored: the worker
reads the asset status from the assets table in batches of 100 and drops assets that are `deleted`,
`archived`, `trashed` or `purging`. If the liveness read fails, it mirrors by key layout alone. Copies
run 16 at a time under a budget of 200 seconds. An incomplete pass schedules another pass and starts
no ingestion job. Mirror objects with no source are deleted only after a complete pass.

**Ingestion.** After a complete mirror pass the worker starts an ingestion job and polls it every
30 seconds. A running job absorbs a new sync request. A completed job moves the provider to `ready`
and publishes `SearchProviderReady` with the indexed document count. A failed or stopped first job
moves the provider to `failed` and publishes `SearchProviderFailed`. A failed or stopped later job
returns the provider to `ready` with the error recorded.

**Automatic sync.** A `RepresentationRegistered` event for a representation whose purpose starts with
`proxy/` stamps the row of a `ready` or `syncing` provider and queues a delayed message (120
seconds). The message starts a sync only if no newer proxy replaced the stamp, so a burst of new
proxies produces one sync.

**Stale status.** `GET /search/providers` and `GET /search/providers/<provider_id>` check each row.
When the last ingestion job is in flight (`STARTING`, `IN_PROGRESS` or `STOPPING`) and the row has
not changed for 600 seconds, the route claims the row with a conditional update and publishes one
`SearchProviderSyncRequested` with the performer `system:stale-status-reconcile`. At most one claim
succeeds per 600 seconds.

**Deletion.** `DELETE /search/providers/<provider_id>` marks the row `deleting` and publishes
`SearchProviderDeletionRequested`, then answers 202. The worker deletes the data source and the
knowledge base, purges the knowledge base's objects under `aws/bedrock/knowledge_bases/{knowledgeBaseId}/`
in the supplemental bucket and the tenant's prefix in the mirror bucket, deregisters the runtime
resources, deletes the provider row and the pointer in one transaction, and publishes
`SearchProviderDeleted`. A not-found resource counts as already deleted. The row stays until the
worker finishes.

### Retrieval

A provider channel retrieves like a vector channel, except that the knowledge base embeds the query
itself.

1. The lane is skipped with `semanticRetrievalUnavailable` when the tenant has no provider, the
   provider is not queryable (status `ready` or `syncing` with a knowledge base id), or the query is
   blank.
2. The API function asks the knowledge base for `min(max(k, 1), retrieveDepth)` results, at most
   100, with the query cut to 10,000 characters. A channel that declares `video`, `image` or
   `audio` modalities narrows the results by file type. A provider with `rerank` `cohere` asks
   Bedrock to rerank with Cohere Rerank 3.5. The call has a 2-second connect timeout, an 8-second
   read timeout and one attempt. A failure makes the channel unavailable (`channelErrored`).
3. Each hit's object location must lie under `tenant/{tenantId}/` or `kb-source/{tenantId}/`. A hit
   outside the derived layout is dropped, and a hit of another tenant is refused and logged. The
   file type decides the representation: `VIDEO` and `IMAGE` map to `visual`, and `AUDIO` to `audio`.
4. The hits become moments or assets by the profile's `semantic_granularity`, are joined to the asset
   documents by id and carry `semanticMoment` evidence with the route alias `provider:{providerId}`.
   They are held to the same narrowing as vector lanes. See [retrieval](retrieval.md).

When a channel names a provider id that does not exist and the tenant has another provider, the
lane runs against the tenant's current provider and the plan records `providerChannelRebound`.

A profile in `provider` retrieval mode takes relevance from the provider only. See
[retrieval](retrieval.md).

### Capabilities

`GET /search/capabilities` reports under `provider`: the availability for the function's Region
(`kind`, `available`, `region`, `supportedRegions` and a reason when unavailable), the active
provider (`providerId`, `kind`, `name`, `status`, `queryable`) and the ids of the provider channels
the profile declares. A failure to read the provider does not fail the call.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> provisioning: create
    provisioning --> initial_sync: first mirror pass or ingestion job started
    provisioning --> failed: a provisioning step fails
    initial_sync --> ready: job completes
    initial_sync --> failed: job fails or stops
    ready --> syncing: sync requested
    syncing --> ready: job finishes
    provisioning --> deleting: delete
    initial_sync --> deleting: delete
    ready --> deleting: delete
    syncing --> deleting: delete
    failed --> deleting: delete
    deleting --> [*]: resources removed
```

The diagram shows the provider status from creation to removal. A provider answers queries only in
`ready` and `syncing`.

| Status | Meaning |
|---|---|
| `provisioning` | The knowledge base and data source are being created. |
| `initial_sync` | The first ingestion job is running or the first mirror pass is incomplete. |
| `ready` | The knowledge base is queryable. |
| `syncing` | A later ingestion job or mirror pass is running. The knowledge base stays queryable. |
| `failed` | A step failed. `lastError` names the stage and the cause. A failed provider cannot sync and can be deleted. |
| `deleting` | Deletion is under way. The row remains until the worker finishes. |

The stages that `SearchProviderFailed` and `lastError` name are `create_knowledge_base`,
`get_knowledge_base`, `knowledge_base`, `create_data_source`, `get_data_source`, `data_source`,
`mirror_proxies`, `start_ingestion_job` and `ingestion`.

## Interfaces

| Route | Permission | Response |
|---|---|---|
| `GET /search/providers` | `search:read` | The tenant's providers, with the Region's availability and `limits.maxProvidersPerTenant` of 1. |
| `POST /search/providers` | `search:update` | 202 with the new row. |
| `GET /search/providers/<provider_id>` | `search:read` | The row. |
| `DELETE /search/providers/<provider_id>` | `search:update` | 202 with the row in `deleting`. |
| `POST /search/providers/<provider_id>/sync` | `search:update` | 202 with the row. |

A provider response carries: `providerId`, `kind`, `name`, `description`, `region`, `status`,
`queryable`, `lastError`; `settings` (`audioSegmentation`, `videoSegmentation`, `includeImages`,
`rerank`, `retrieveDepth`); `resources` (`knowledgeBaseId`, `knowledgeBaseArn`,
`knowledgeBaseStatus`, `dataSourceId`); `sync` (`lastJobId`, `lastJobStatus`, `startedAt`,
`completedAt`, `documentsIndexed`, `documentsFailed`, `inProgress`); `createdBy`, `createdAt`,
`updatedAt` and `revision`.

The provider events are `SearchProviderRequested`, `SearchProviderDeletionRequested`,
`SearchProviderSyncRequested`, `SearchProviderReady`, `SearchProviderFailed` and
`SearchProviderDeleted`, all with the source `media-lake.search`. See [events](events.md).

The provider row lives in the `search-config` table as `SEARCHPROVIDER#{providerId}`, and the pointer
as `SEARCHPROVIDER#ACTIVE`.

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `UNKNOWN_PROVIDER_KIND` | `kind` is not `bedrock_managed_kb`. |
| 400 | `INVALID_NAME` | `name` is blank. |
| 400 | `UNSUPPORTED_REGION` | The Region has no in-Region Marengo Embed 3.0 access. The message lists the supported Regions. |
| 400 | `INVALID_SEGMENTATION` | A segmentation setting is not an object, has an unknown method, a non-integer duration or a duration outside 1 to 30 seconds. |
| 400 | `INVALID_RETRIEVE_DEPTH` | `retrieveDepth` is not an integer from 1 to 100. |
| 400 | `INVALID_RERANK` | `rerank` is not `none` or `cohere`. |
| 404 | `NOT_FOUND` | The provider id does not exist for the tenant. |
| 409 | `PROVIDER_EXISTS` | The tenant already has a provider. |
| 409 | `PROVIDER_NOT_SYNCABLE` | The provider is `deleting` or `failed`. |
| 409 | `PROVIDER_NOT_READY` | The provider is still `provisioning`; its first sync starts automatically. |
| 409 | `CONFLICT` | A concurrent update changed the row. |

## Limits

| Limit | Value |
|---|---|
| Providers per tenant | 1 |
| Segment duration | 1 to 30 s, default 4 s |
| `retrieveDepth` | 1 to 100, default 50 |
| Knowledge-base results per query | At most 100 |
| Description | 500 characters |
| Mirror pass budget | 200 s, 16 parallel copies |
| Poll delay | 30 s |
| Automatic sync quiet period | 120 s |
| Stale ingestion nudge | 600 s |
| Worker queue visibility timeout | 6 min, batch size 1 |
| Regions | The Regions listed under the feature `search.bedrock_knowledge_base` in `infra/constants/_regions.py` |

## Related

- [Retrieval](retrieval.md)
- [Profiles](profiles.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Assets](../assets/overview.md)
- [Overview](overview.md)

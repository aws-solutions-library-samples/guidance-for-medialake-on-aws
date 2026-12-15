---
type: Domain Topic
title: Models catalog
description: Providers, provider models, aliases, catalog synchronization, derived capabilities,
  access states and the model search index.
status: draft
owners:
- media-platform
sources:
- id: catalog-sync
  title: backend/src/models/workers/catalog-sync
  resource: ../../../backend/src/models/workers/catalog-sync
- id: catalog-repository
  title: backend/src/models/infra/catalog-repository.ts
  resource: ../../../backend/src/models/infra/catalog-repository.ts
- id: catalog-resolver
  title: backend/src/models/domain/catalog-resolver.ts
  resource: ../../../backend/src/models/domain/catalog-resolver.ts
- id: models-api-schemas
  title: backend/src/models/api/models.ts
  resource: ../../../backend/src/models/api/models.ts
- id: create-provider
  title: backend/src/models/api/routes/create-provider.ts
  resource: ../../../backend/src/models/api/routes/create-provider.ts
- id: sync-provider-route
  title: backend/src/models/api/routes/sync-provider.ts
  resource: ../../../backend/src/models/api/routes/sync-provider.ts
- id: search-indexer
  title: backend/src/models/workers/models_search_indexer
  resource: ../../../backend/src/models/workers/models_search_indexer
- id: seed-provider
  title: infra/custom_resources/seed_bedrock_provider
  resource: ../../../infra/custom_resources/seed_bedrock_provider
---

# Models catalog

## Overview

The catalog is the set of providers, provider models and aliases that a tenant can reach. A
provider is a registration of one provider type. A provider model is one model that the provider
lists. An alias names an ordered list of provider models. The catalog is stored in the catalog
table described in [Data model](data-model.md).

## Rules and behaviour

### Providers

A provider type is one of `bedrock`, `fireworks`, `fal`, `meta`, `twelvelabs`, `higgsfield`,
`elevenlabs`, `audioshake`, `huggingface`, `aws-transcribe`, `custom` and `internal`.

- The provider id equals the provider type. A request that gives another `providerId` is refused
  with a `VALIDATION_ERROR`. An absent id defaults to the type. A tenant therefore has at most one
  provider per type, and a second create returns 409 `PROVIDER_ID_CONFLICT`. Credential validation runs first, so a duplicate with a bad `credentialRef` answers 422.
- A provider other than `bedrock` and `aws-transcribe` requires a `credentialRef` that names an
  integration. The route checks the integration before it stores the provider and returns the
  refusal code of the check when it fails. Bedrock and Amazon Transcribe use the IAM role of the
  Lambda and need no credential.
- `config.autoSyncModels` (default `false`) controls whether the nightly sync and the immediate
  sync after creation discover models for the provider. `config.region` selects the Region for
  Bedrock and pricing calls.
- A new provider starts as `active` with health band `unknown`, and `ProviderCreated` is
  published. Update and delete publish `ProviderUpdated` and `ProviderDeleted`.
- A Hugging Face provider carries `config.huggingface` settings (allowed downstream providers and
  tasks, and a token check outcome). The route resolves the settings, runs a token check on
  create and records the outcome. A failed check is logged by the sync and does not stop it.

### Provider models

Each provider model row is written by the sync and read by every invocation. The row
`status` is `active`, `preview`, `deprecated` or `removed`. `removed` rows stay in the table so
that an alias that points at them reports `MODEL_REMOVED` instead of a missing model.

**Capabilities** are derived, not stored. `deriveCapabilities` in `domain/catalog-resolver.ts`
reads the input and output modalities and the declared specs of the row. The capabilities are
`chat`, `embed`, `image`, `audio`, `video`, `transcribe`, `media-embedding`, `rerank`, `decide`,
`vision` and `segment`. A row that declares `audioAnalysis` derives neither `audio` nor `chat`, so
an audio analysis model never appears in an audio generation picker or a chat picker. A row with
audio input and text output still derives `transcribe`. `vision` comes only from a declared
`vision` spec, which label and bounding-box detection models carry. A multimodal LLM that
describes images or video derives `chat`, so nodes such as analyze-image declare `chat` on their
model field and a `vision` filter does not list them. The search indexer mirrors the derivation.

**Three states stop a row from being called, each with a different fix:**

| State | Field | Meaning | Fix |
|---|---|---|---|
| Not supported | `unsupportedReason` | Media Lake cannot call the model yet. The invocation is refused with `MODEL_NOT_INVOCABLE`. | A product change. |
| Access required | `access: request_access` | The provider has not entitled the account. Only the exact value `enabled` makes a row invocable. Any other value, and a missing value on a row that carries the field, reads as `request_access`. A row without the field is enabled. The invocation is refused with `MODEL_ACCESS_REQUIRED`. | Request access in the provider account, then run a sync. |
| Refused by policy | `allowedByPolicy: false` on selectable rows | The tenant policy refuses the model. | A policy change. |

`GET` `/models/selectable` lists all three kinds, with `unsupportedReason`, `accessRequired: true`
or `allowedByPolicy: false` set, so a picker can disable each with its own label.

### Synchronization

The `catalog-sync` Lambda discovers models and writes them to the catalog. It has reserved
concurrency 1 and runs under the heavy Lambda profile. It starts in four ways:

| Trigger | Behaviour |
|---|---|
| Schedule, daily 03:00 UTC | Refreshes the infrastructure rates, then syncs every `active` provider of the system tenant that has `autoSyncModels` set, and the Amazon Transcribe provider for its price. A failed provider is logged and the run continues with the next one. |
| `ProviderCreated` event | Syncs that provider at once when `autoSyncModels` is set. |
| `ModelDeploymentStatusChanged` event with `to_status` `ready`, `failed`, `removed` or `draining` | Invalidates the runtime descriptor cache and syncs the `internal` provider of the system tenant. |
| `ManualSyncRequested` | Sent by `POST` `/models/providers/{providerId}/sync`. The route answers 202 with status `sync_started`, or 502 `SYNC_DISPATCH_FAILED` when the dispatch fails. |

A sync of one provider does this:

1. Discovers models with the adapter of the provider type.
2. Reads the stored rows of the provider.
3. For a provider whose catalog comes from a live API, applies the removal guard. The guard
   refuses a discovery that returns no models while rows are stored, and a discovery that would
   remove more than half of the active rows when at least 10 rows are active. The sync stops before
   any write and raises `CatalogRemovalGuardError`.
4. Writes added rows and changed rows. A rewrite keeps the stored `pricing`, because only the
   pricing step writes it.
5. Applies pricing for the provider.
6. Marks every stored `active` row that discovery does not list as `removed`.
7. Updates `lastSyncedAt` and `modelCount`, and publishes `CatalogSynced` and `ModelStatusChanged` for each removed row.

The source of each provider type decides how far removals are trusted:

| Source | Provider types |
|---|---|
| Live API (removals are bounded by the guard) | `bedrock`, `fireworks`, `fal`, `meta`, `elevenlabs`, `audioshake`, `huggingface` |
| Deterministic (the list is the intent) | `twelvelabs`, `higgsfield`, `internal`, `aws-transcribe` |
| None (nothing is discovered or removed) | `custom` |

The `internal` provider is rendered from the runtime registries of the deployment: installed
runtime models, ONNX models and the fixed audio, image, text and vision model sets. Each
installation appears once, keyed by a provider model id that upgrades and new deployments do not
change. A Hub model uses `huggingface/{repo}#{variant}`. The row's `selfHosted` facts carry the
commit, the trust level and the locations.

The seed custom resource writes the Bedrock provider and the Amazon Transcribe provider with its
single `batch` model at deploy time, then invokes the catalog sync. Without it the sync has no
provider to read.

### Aliases

An alias has a `capability`, a routing strategy, one to 20 ordered routes and a retry
configuration. Each route has a `target` `{providerId, providerModelId, region?}`, an optional `enabled` flag and
optional `conditions`. A single-route alias is a passthrough. `conditions.priority` (1 to 1,000) is
required on every route of a multi-route alias, and priorities must be unique.
`conditions.weight` (0 to 10,000) is the traffic share under `weighted`. Resolution is described on
[Policy and routing](policy-and-routing.md). An alias has a version counter, a status and an
optional team id. Alias create, update and delete publish `AliasCreated`, `AliasUpdated` and
`AliasDeleted`.

### Search

`GET` `/models/search` queries the `models-0001` OpenSearch index. When OpenSearch is unavailable
it falls back to listing aliases from DynamoDB. The `models_search_indexer` Lambda (Python) reads
the catalog table stream in batches of 25, with bisect on error, partial batch responses and a
dead-letter queue, and writes one document per catalog row. It always writes `access`, with the
default `enabled`, and indexes the provider description. The provider-model routes project
`access`, `category`, `description`, `creditsPerMinute`, `maxDurationSeconds`, `outputFormats` and
`supportedLanguages` when present, and accept an `access` filter with the values `enabled` and
`request_access`. Any other value is refused with 422. A row without `access` counts as enabled in
both the OpenSearch path and the DynamoDB fallback.

## Interfaces

| Route | Purpose |
|---|---|
| `GET` `/models/providers`, `GET` `/models/providers/{providerId}` | Read providers. |
| `POST` `/models/providers` | Register a provider. Returns 201. |
| `PATCH` `/models/providers/{providerId}` | Change display name, credential reference or config. At least one field is required. |
| `DELETE` `/models/providers/{providerId}` | Remove a provider. |
| `POST` `/models/providers/{providerId}/sync` | Start a sync. Returns 202. |
| `GET` `/models/providers/{providerId}/models` | Models of one provider. |
| `GET` `/models/providers/{providerId}/huggingface` | Hugging Face settings of the provider. |
| `GET` `/models/provider-models`, `GET` `/models/provider-models/facets` | Query the catalog across providers, with facets. |
| `GET` `/models/search`, `GET` `/models/selectable` | Search and picker lists. |
| `GET` `/models` | List aliases, as `GET` `/models/aliases` does. |
| `GET`, `POST` `/models/aliases`, `GET`, `PATCH`, `DELETE` `/models/aliases/{aliasId}` | Alias CRUD. |

## Errors

| Code | Status | Meaning |
|---|---|---|
| `VALIDATION_ERROR` | 422 | The body or query failed schema validation. `details` lists each field. |
| `PROVIDER_ID_CONFLICT` | 409 | A provider of that type already exists. |
| `NOT_FOUND` | 404 | The provider, alias or model does not exist. |
| `SYNC_DISPATCH_FAILED` | 502 | The manual sync could not be dispatched. |

## Related

- [Policy and routing](policy-and-routing.md)
- [Providers](providers.md)
- [Pricing and cost](pricing-and-cost.md)
- [Runtime models](runtime-models.md)

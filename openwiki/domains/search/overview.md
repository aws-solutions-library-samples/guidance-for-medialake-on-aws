---
type: Domain Overview
id: domain-search
title: Search
description: The Search service answers profile-driven content searches over assets, moments and entities, and owns the read models, caches and per-tenant providers that support them.
status: draft
owners:
- media-platform
resource_refs:
- stack:SearchServiceStack
- domain-layer:domain-search
sources:
- id: backend-src-search
  title: backend/src/search
  resource: ../../../backend/src/search
- id: search-stack
  title: infra/stacks/search_service_stack.py
  resource: ../../../infra/stacks/search_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: merged-config-models
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
- id: search-content-route
  title: backend/src/search/api/routes/content_search.py
  resource: ../../../backend/src/search/api/routes/content_search.py
- id: search-constants
  title: infra/constants/_services/search.py
  resource: ../../../infra/constants/_services/search.py
- id: opensearch-constants
  title: infra/constants/_services/opensearch.py
  resource: ../../../infra/constants/_services/opensearch.py
- id: search-content-kinds
  title: backend/src/search/infra/content_kinds.py
  resource: ../../../backend/src/search/infra/content_kinds.py
---

# Search

## Purpose

The Search service finds media and the things people say about it. A search request names a
text query, optional filters and an optional profile. The service resolves a search profile,
retrieves candidates from the channels that profile declares (keyword lanes over the tenant's OpenSearch
content indexes, vector lanes over embedded media, and an optional per-tenant knowledge base),
fuses the channel rankings into one ordering, and returns items, counts, facets and a plan that
explains what ran. The service also answers multi-hop graph questions, suggests filter values,
records search telemetry, and manages each tenant's optional knowledge-base provider.

## Responsibilities

The service owns:

- the query path: `POST /search`, its capabilities, suggestions and telemetry companions, and
  graph search;
- the rule document grammar and field catalog that collection rules are written in
  (`GET /search/rule-fields`, see [Rules](rules.md));
- the saved matches that collection rules register, their table and their per-tenant percolator
  index and the backfill of the documents that already match (`PUT` and `DELETE
  /search/saved-matches/{ownerRef}`, `POST /search/saved-matches/{ownerRef}/backfill`, see
  [Saved matches](saved-matches.md));
- the read model of search profiles and field bindings, which it builds from events so that the
  query path never calls Config;
- the mapping of every searchable field to a physical OpenSearch field, through bindings that a
  worker derives from the content index reconcile runs of the Indexes service;
- the three channel identifiers (`asset`, `segment` and `entity`) and the
  document kind of the tenant's content indexes that each reads;
- the result-set cache, the intent-router answer cache and the query-vector cache;
- the per-tenant search provider: a Bedrock managed knowledge base, its provisioning, sync and
  deletion;
- the seed of the system default search profile.

It does not own:

| Concern | Owner |
|---|---|
| Authoring, validating and publishing search profiles | [Config](../config/overview.md) |
| Writing asset and segment documents into the projections | [Assets](../assets/overview.md) |
| Writing entity documents into the projections | [Entities](../entities/overview.md) |
| Vector indexes and vector routes that vector channels query | [Indexes](../indexes/overview.md) |
| Query embedding and reranking models | [Models](../models/overview.md) |
| Schema blocks that define metadata fields | [Schema](../schema/overview.md) |
| Per-user search history and saved searches | [Me](../me/overview.md) |
| Tenant lifecycle events | [Tenants](../tenants/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Search profile | A tenant-owned definition of one search experience: channels, fusion, rerank, syntax, facets, sorts and scope. |
| Channel | One retrieval lane of a profile. Its kind is lexical, vector or provider. |
| Projection | The channel identifier of one document kind: `asset`, `segment` or `entity`. Each reads one kind from the tenant's content index. |
| Document kind | The kind of a search document: `asset`, `segment` (a moment) or `entity`. |
| Field binding | The activated link from a logical field to the physical field that serves one operation: keyword, filter, facet, sort, suggest, highlight or exact lookup. |
| Binding projection | A numbered revision of the field bindings of one projection for one tenant. |
| Search plan | The part of a response that states how the query was interpreted, which channels ran, which filters applied and what was dropped. |
| Degradation | A named omission recorded in the plan, with a kind, a reason and, where it applies, a field or channel. |
| Fusion | Reciprocal rank fusion of the channel rankings into one ordering. |
| Intent router | An optional runtime model that weights the four media modalities for a query. |
| Result set | The fused, capped and optionally reranked ordering of one request, cached so later pages page through the same ordering. |
| Moment | An asset plus a time interval. Several segments that describe one instant merge into one moment. |
| Provider | A tenant's Bedrock managed knowledge base, used as an extra retrieval lane. |
| Scope | Which result kinds a search covers: `assets`, `entities` or `all`. |

## Architecture

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Search API function]
    api --> os[(OpenSearch projections)]
    api --> cfg[(search-config table)]
    api --> rs[(search-result-set table)]
    api --> models[Models service]
    api --> idx[Indexes service]
    api --> router[Intent router function]
    api --> kb[Bedrock knowledge base]
    api --> bus{{Event bus}}
    bus --> proj[Profile projector]
    bus --> fan[Derive bindings]
    bus --> prov[Provider provisioner]
    proj --> cfg
    fan --> os
    fan --> cfg
    prov --> kb
    prov --> cfg
```

The diagram shows the single API function with the stores and services it reads on the query
path, and the three event-driven workers that maintain the profile read model, the field bindings
and the knowledge-base provider.

`SearchServiceStack` deploys the API function for every route under `/search`, three workers, two
DynamoDB tables and two seed functions. See [architecture](architecture.md) for components and
triggers.

## Data model

The service keeps its own records in two DynamoDB tables and one OpenSearch stream. It reads the
tenant's content indexes, which the Indexes service owns and other services write.

```mermaid
erDiagram
    SEARCH_PROFILE ||--o| DEFAULT_POINTER : "is named by"
    SEARCH_PROFILE }o--o{ BINDING_PROJECTION : "binds fields from"
    SEARCH_PROVIDER ||--o| ACTIVE_POINTER : "is named by"
    RESULT_SET }o--|| SEARCH_PROFILE : "is built from a revision of"
    SEARCH_PROFILE {
        string partition_key PK "TENANT#id"
        string sort_key "SEARCHPROFILE#profileId"
        int revision "last writer wins"
        string status "published, published_degraded, blocked, archived"
    }
    DEFAULT_POINTER {
        string partition_key PK "TENANT#id"
        string sort_key "SEARCHPROFILE#DEFAULT"
        string profile_id "tenant default"
    }
    BINDING_PROJECTION {
        string partition_key PK "TENANT#id"
        string sort_key "BINDINGPROJECTION#projection#revision"
        int revision "increases per projection"
    }
    SEARCH_PROVIDER {
        string partition_key PK "TENANT#id"
        string sort_key "SEARCHPROVIDER#providerId"
        string status "provisioning to deleting"
        int revision "optimistic lock"
    }
    ACTIVE_POINTER {
        string partition_key PK "TENANT#id"
        string sort_key "SEARCHPROVIDER#ACTIVE"
        string provider_id "one per tenant"
    }
    RESULT_SET {
        string partition_key PK "TENANT#id"
        string sort_key "RESULTSET#key"
        int expires_at "time to live"
    }
```

The diagram shows the records of the `search-config` table (profiles, the default pointer, binding
projections, providers and the active-provider pointer) and the cached result sets, which live in
the `search-result-set` table.

| Store | Contents | Keys | Retention |
|---|---|---|---|
| `search-config` DynamoDB table | Projected search profiles, the tenant default pointer, binding projections, provider rows, the active-provider pointer, runtime-resource registry rows for knowledge bases | `TENANT#{tenantId}` plus the sort keys above | Until replaced or deleted. Point-in-time recovery is on. |
| `search-result-set` DynamoDB table | `RESULTSET#{key}` ordered rows, `ROUTERANSWER#{key}` router weights, `QUERYVECTOR#{key}` query embeddings | `TENANT#{tenantId}` plus the sort keys | Time to live on `expires_at`: 600 s, 3600 s and 30 days. No point-in-time recovery. |
| Content indexes `assets_{tenant}` and `entities_{tenant}` | One search document per asset, moment or entity | Document id, with the tenant id in every document | Owned by [Indexes](../indexes/content-indexes.md); written and removed by the indexers of Assets and Entities |
| `search-telemetry` index | One impression or click event per document | Generated `event_id` | Index state management: roll over, then delete. See [Configuration](#configuration). |

Search reads the kinds through the aliases `assets_{tenant}_read`, `segments_{tenant}_read` and
`entities_{tenant}_read`. The channel identifiers and the field bindings are described in
[projections](projections.md). The ordering cache and the router answer cache are described in
[ranking](ranking.md). Media documents carry the entity link fields that entity filters use; the
[Assets overview](../assets/overview.md) and [Entities overview](../entities/overview.md) describe
how they are written.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/search` routes | [API](api.md) |
| Search request, response and plan | [Search requests](query.md) |
| Retrieval channels | [Retrieval](retrieval.md) |
| Fusion, routing, rerank and result sets | [Ranking](ranking.md) |
| Profile read model | [Profiles](profiles.md) |
| Channels and field bindings | [Projections](projections.md) |
| Knowledge-base provider | [Providers](providers.md) |
| Collection rule documents and the rule field catalog | [Rules](rules.md) |
| Saved matches, their registration and the percolator index | [Saved matches](saved-matches.md) |
| Graph search | [Graph search](graph-search.md) |
| Events | [Events](events.md) |
| Error codes | The error tables of each topic page and the shared catalog in `layers/shared-utilities/python/shared_utilities/exceptions.py` |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

Every route needs a permission at the API edge. `POST /search`, `POST /search/collections/<collection_id>`, `POST /search/graph`,
`GET /search/profiles`, `GET /search/capabilities`, `GET /search/rule-fields`, `POST /search/suggestions`,
`POST /search/telemetry`, `GET /search/providers` and `GET /search/providers/<provider_id>` need
`search:read`. `PUT` and `DELETE /search/saved-matches/<owner_ref>`, `POST /search/saved-matches/<owner_ref>/backfill` and `POST /search/saved-matches/preview` need `search.saved-matches:write`,
which only the Collections service identity holds. `POST /search/providers`, `DELETE /search/providers/<provider_id>` and
`POST /search/providers/<provider_id>/sync` need `search:update`. The health route (`GET`
`/search/health`) needs `platform.observability:read`. A profile can additionally name a
`selectionPermission`; a caller without it does not see the profile and cannot select it.
Profile authoring routes (`GET` `/config/settings/search/profiles`, `GET`
`/config/settings/search/fields` and `GET` `/config/settings/search/vector-indexes`, with their
write companions) are served by [Config](../config/overview.md) with `search:read` and
`search:update`.

## Configuration

Deploy-time settings in the deployment configuration:

| Block and key | Default | Effect |
|---|---|---|
| `intent_router.consult_on_query` | `false` | Whether the query path asks the intent router to weight channels. Sets `SEARCH_INTENT_ROUTER_ENABLED`. |
| `intent_router.capture_channel_ranks` | `false` | Whether the plan carries each fusing channel's ranked keys and the first 100 fused keys. Sets `SEARCH_PLAN_CHANNEL_RANKS`. |
| `intent_router.budget_ms` | `8000` | How long the query path waits for the router. Must be greater than 0. Sets `SEARCH_INTENT_ROUTER_BUDGET_MS`. |
| `search_telemetry.retention_hot_days` | `90` | Age in days at which a telemetry index rolls over. Minimum 1. |
| `search_telemetry.retention_total_days` | `365` | Age in days at which a telemetry index is deleted. Minimum 2 and greater than `retention_hot_days`. |

Telemetry indexes also roll over at 20 GB or 50,000,000 documents, and are read-only and merged
to one segment after rollover.

Environment variables the stack sets on the API function:

| Variable | Value |
|---|---|
| `SEARCH_INDEX_NAME` | `assets_default_read`, the read alias of the default tenant's assets index. The health check reads it. |
| `SEARCH_TELEMETRY_WRITE_ALIAS` | `search-telemetry-write` |
| `SEARCH_CONFIG_TABLE_NAME`, `SEARCH_RESULT_SET_TABLE_NAME` | The two table names |
| `SEARCH_INTENT_ROUTER_FUNCTION` | The ARN of the `live` alias of the router function |
| `MODELS_RUNTIME_TABLE_NAME` | The models runtime table the router lookup reads |
| `SEARCH_KB_SERVICE_ROLE_ARN`, `SEARCH_KB_SUPPLEMENTAL_BUCKET`, `SEARCH_KB_SOURCE_BUCKET`, `SEARCH_KB_MIRROR_BUCKET`, `SEARCH_KB_DEPLOYMENT` | The knowledge-base plane |

The knowledge-base provider is available in the Regions listed under the feature key
`search.bedrock_knowledge_base` in `infra/constants/_regions.py`. Behaviour that profiles
configure at runtime (channels, fusion, rerank, syntax, facets, scope) is described in
[profiles](profiles.md).

## Dependencies

| Calls | For |
|---|---|
| OpenSearch | Keyword retrieval, document fetch, aggregations, suggestions, graph reads and telemetry writes. |
| DynamoDB | The two Search tables, the models runtime table (read only) and the assets table (read only, by the provisioner). |
| Models service | Query embedding and reranking. |
| Indexes service | Vector route queries and route display names. |
| Intent router function | Modality weights for a query. |
| Bedrock | Knowledge-base administration and retrieval. |
| S3 | The knowledge-base source mirror and supplemental storage. |
| EventBridge | Publishing and consuming events. |

| Called by | For |
|---|---|
| The web application and assistants | Search, capabilities, suggestions, telemetry, graph search and provider management. |
| [Config](../config/overview.md) | Profile lifecycle events, and the `ProjectionRevisionActivated` event Search publishes. |
| [Indexes](../indexes/content-indexes.md) | `ContentIndexReconciled` events, and the content indexes Search reads. |

## Security and tenancy

- Every query body carries a `term` filter on `tenant_id`, and vector and knowledge-base hits are
  fetched by the document id `{tenantId}:{assetId}`. Search reads the tenant's own content
  indexes through their read aliases, and every read adds the `tenant_id` and `document_kind` terms. See
  [tenancy](../../concepts/tenancy.md).
- Every query also excludes documents whose `status` is `deleted`, `archived`, `trashed` or
  `purging`, and entities whose `lifecycle_state` is `merged`, unless the request sets
  `includeDeleted`.
- The `search` OpenSearch category role is the execution role of the API function. The mapping
  worker uses the separate `search-mapping` role, which can change mappings.
- DynamoDB rows are keyed by tenant, and the result-set, router-answer and query-vector stores
  check the stored tenant a second time on read.
- Knowledge-base hits are accepted only when their object key lies under the caller's tenant prefix.
- The API function holds `bedrock:Retrieve` and read access to knowledge bases, `execute-api:Invoke`
  on the rerank route only, `lambda:InvokeFunction` on the router's `live` alias only, and read
  access to the models runtime table. Outbound service calls send `X-Source-Service:
  search-service`, which the authorizer resolves to `models:invoke`, `models:read` and
  `platform.indexes:read`.
- Telemetry takes the tenant and user from the request context, never from the body.
- Both tables use AWS-managed encryption. The knowledge-base service role can invoke the
  embedding model, read the mirror prefix and read and write the supplemental bucket, and
  Bedrock can assume it only from knowledge bases of the same account.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Page size | 1 to 100, default 24 | [Search requests](query.md) |
| Fusion depth | Default 300, at most 1,000 | [Ranking](ranking.md) |
| Rows per asset | 3 by default | [Ranking](ranking.md) |
| Result-set cache | 600 s, payload at most 300,000 bytes | [Ranking](ranking.md) |
| Router answer cache | 3,600 s | [Ranking](ranking.md) |
| Query terms and alternatives | 20 terms and 8 `OR` groups by default | [Retrieval](retrieval.md) |
| `types` and `fields` | 8 and 64 entries | [Search requests](query.md) |
| Entity filter | 32 ids and 16 type ids | [Search requests](query.md) |
| Suggestion limit | 1 to 50, default 20 | [Search requests](query.md) |
| Providers per tenant | 1 | [Providers](providers.md) |
| Rule document | Depth 5, 20 leaf clauses, 100 values per `in` | [Rules](rules.md) |
| Graph plan | 6 sets, 3 hops, 50 results | [Graph search](graph-search.md) |
| API function | 10,240 MB, 35 s timeout | [architecture](architecture.md) |
| Fields per content index | 12,000, set by the Indexes service | [Projections](projections.md) |

## Operations

- A CloudWatch alarm fires when the profile projector or the provider provisioner reports an error
  within five minutes. Both publish to the platform alarm topic.
- Each of the three worker queues has a dead-letter queue, a depth alarm and failed-message
  escalation. A message is dead-lettered after three deliveries.
- Every search records its phase timings in the plan, in a `search_timings` log line and in the
  X-Ray annotation `search_total_ms`.
- The health route (`GET` `/search/health`) runs an index-level check against the default tenant's asset read alias.

## Related

- [Search requests](query.md)
- [Retrieval](retrieval.md)
- [Ranking](ranking.md)
- [Profiles](profiles.md)
- [Projections](projections.md)
- [Providers](providers.md)
- [Rules](rules.md)
- [Saved matches](saved-matches.md)
- [Graph search](graph-search.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Tenancy](../../concepts/tenancy.md)
- [Provenance](../../concepts/provenance.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)

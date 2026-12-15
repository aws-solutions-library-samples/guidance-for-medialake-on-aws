---
type: Domain Overview
id: domain-indexes
title: Indexes
description: The Indexes service keeps the registry of search indexes, vector indexes and vector routes, provisions the physical indexes, and is the single path for writing and querying embedding vectors.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-indexes
sources:
- id: backend-src-indexes
  title: backend/src/indexes
  resource: ../../../backend/src/indexes
- id: index-service-construct
  title: infra/constructs/domain/index_service.py
  resource: ../../../infra/constructs/domain/index_service.py
- id: index-service-stack
  title: infra/stacks/index_service_stack.py
  resource: ../../../infra/stacks/index_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: vectors-constants
  title: infra/constants/_services/vectors.py
  resource: ../../../infra/constants/_services/vectors.py
- id: domain-indexes-layer
  title: layers/domain-indexes
  resource: ../../../layers/domain-indexes
---

# Indexes

## Purpose

The Indexes service owns the catalogue of the platform's search indexes and vector indexes. It
records each index, creates and removes the physical OpenSearch and S3 Vectors indexes behind
them, and maps logical vector capabilities, such as "visual embeddings of video segments", onto
physical indexes through vector routes. It is also the only component that writes embedding
vectors to a vector store and the component that serves nearest-neighbour queries over them, so
that pipelines and Search never hold credentials for the vector stores.

## Responsibilities

The service owns:

- each tenant's content indexes (`assets`, `entities` and `vectors`): their creation, mapping, announcement and erasure, through a reconciler per family (see [content indexes](content-indexes.md));
- search index records: creation, update, activation, deactivation and deletion, and the worker
  functions that provision and remove the physical index behind each record;
- vector index records: declaration, metadata updates, revisions and retirement;
- vector route records: creation, repointing, disabling and selector resolution;
- the vector write, delete and query paths, addressed through a route alias;
- the baseline records of the system search indexes, vector indexes and vector routes, seeded at
  deploy time;
- the closed vocabularies of the vector plane: modality, representation, granularity,
  segmentation method and similarity metric.

It does not own:

| Concern | Owner |
|---|---|
| Creating the physical indexes of the system vector declarations at deploy time | The data plane stack; see [architecture](architecture.md) |
| Writing documents into a tenant's content indexes, and choosing which fields a document carries | [Assets](../assets/overview.md), [Entities](../entities/overview.md) and the services that write each family |
| Producing embeddings and choosing the model | [Models](../models/overview.md) and the pipeline nodes |
| Embedding a text query, ranking and fusing results | [Search](../search/overview.md) |
| Reading the content indexes to answer a search | [Search](../search/overview.md) |
| Recording the events the service publishes | [Audit](../audit/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Search index | A tenant-scoped record of an OpenSearch keyword index or a vector index. It has a lifecycle status and is created and removed by workers. |
| Vector index | A record of one physical vector index, with its taxonomy, geometry, placement and lifecycle status. |
| Vector route | A logical capability, addressed by a unique alias, that maps a selector onto one or more physical targets. |
| Target | One physical destination behind a route: an OpenSearch alias, an OpenSearch index or an S3 Vectors index, with a role and a weight. |
| Selector | The tuple of modality, representation, granularity, dimension and optional embedding space that identifies the vector space a route answers. |
| Geometry | The dimension, similarity metric, engine, method and parameters an index is created with. It cannot change within a revision. |
| Revision | One concrete OpenSearch index of a vector index. A geometry change mints a new revision. |
| Ordinal | The stable, never reused number from which the physical names of a vector index derive. |
| Embedding space | The model space the vectors live in, for example one model version. Two spaces of equal width are not comparable. |
| System record | A record seeded at deploy time. The API refuses to delete or retire it. |
| Modality | What the source media is: `video`, `image`, `audio`, `text` or `multimodal`. |
| Representation | Which aspect of the source was embedded: `visual`, `audio`, `speech`, `speaker`, `text` or `multimodal`. |
| Granularity | What one vector covers: `asset`, `segment`, `frame` or `region`. |

## Architecture

```mermaid
flowchart LR
    users[Users and administrators] --> gw[API Gateway]
    nodes[Pipeline nodes] --> gw
    search[Search service] --> gw
    gw --> api[Indexes API function]
    api --> cfg[(config table)]
    api --> bus{{Event bus}}
    api --> os[(OpenSearch)]
    api --> s3v[(S3 Vectors)]
    bus -- SearchIndexCreateRequested --> cw[Create worker]
    bus -- SearchIndexDeleteRequested --> dw[Delete worker]
    cw --> cfg
    dw --> cfg
    cw --> os
    cw --> s3v
    dw --> os
    dw --> s3v
    cw --> bus
    dw --> bus
    cr[Deploy-time seeder] --> cfg
```

The diagram shows the API function serving registry, write and query calls, the two workers that
react to the service's own request events, and the deploy-time seeder that writes the baseline
records.

One Lambda function serves every route under `/indexes`. For each content index family, a router function, a FIFO queue and a reconciler function create and map each tenant's index. See [content indexes](content-indexes.md). Index creation and deletion run
asynchronously in two workers that the service's own request events trigger. A custom resource
seeds the system records. See [architecture](architecture.md).

## Data model

All records live in the shared `config` table, in a partition per tenant and record family. The
three families are search indexes, vector indexes and vector routes. A route embeds its targets
and names the vector indexes behind them. An alias reservation row in the route partition keeps
each active alias unique, and a counter row in the vector index partition allocates ordinals.
Records are soft-deleted: a deleted search index, a retired vector index and a disabled route
keep their row and expire through a time-to-live attribute.

```mermaid
erDiagram
    SEARCH_INDEX {
        string partition_key PK "TENANT#{tenantId}#SYSTEM_SETTINGS"
        string sort_key "SEARCH_INDEX#{indexId}"
        string status
        string index_type
        string storage_backend
        int version
    }
    VECTOR_INDEX {
        string partition_key PK "TENANT#{tenantId}#VECTOR_INDEXES"
        string sort_key "VECTOR_INDEX#{indexId}"
        string status
        int ordinal
        int revision
        int version
    }
    VECTOR_INDEX_SEQUENCE {
        string partition_key PK "TENANT#{tenantId}#VECTOR_INDEXES"
        string sort_key "VECTOR_INDEX_SEQUENCE"
        int next_ordinal
    }
    VECTOR_ROUTE {
        string partition_key PK "TENANT#{tenantId}#VECTOR_ROUTING"
        string sort_key "VECTOR_ROUTE#{routeId}"
        string alias
        string status
        int version
    }
    VECTOR_ROUTE_ALIAS {
        string partition_key PK "TENANT#{tenantId}#VECTOR_ROUTING"
        string sort_key "VECTOR_ALIAS#{alias}"
        string route_id
    }
    VECTOR_ROUTE }o--o{ VECTOR_INDEX : "targets"
    VECTOR_ROUTE ||--o| VECTOR_ROUTE_ALIAS : "reserves"
    VECTOR_INDEX_SEQUENCE ||--o{ VECTOR_INDEX : "allocates ordinal"
```

The diagram shows the record families in the config table and how routes reference vector
indexes and reserve aliases. A search index record has no relationship to the vector records.

| Record | Keys | Retention |
|---|---|---|
| Search index | `PK` `TENANT#{tenantId}#SYSTEM_SETTINGS`, `SK` `SEARCH_INDEX#{indexId}`; `GSI1PK` `TENANT#{tenantId}#INDEX_TYPE#{indexType}`, `GSI1SK` `STATUS#{status}#{indexId}` | A deleted record carries a `ttl` 30 days ahead. |
| Vector index | `PK` `TENANT#{tenantId}#VECTOR_INDEXES`, `SK` `VECTOR_INDEX#{indexId}`; `GSI1PK` `TENANT#{tenantId}#VECTOR_INDEX`, `GSI1SK` `STATUS#{status}#DIM#{dimension}#{indexId}` | A retired record carries a `ttl` 90 days ahead. |
| Ordinal counter | `PK` `TENANT#{tenantId}#VECTOR_INDEXES`, `SK` `VECTOR_INDEX_SEQUENCE` | Kept. |
| Vector route | `PK` `TENANT#{tenantId}#VECTOR_ROUTING`, `SK` `VECTOR_ROUTE#{routeId}`; `GSI1PK` `TENANT#{tenantId}#VECTOR_ROUTE`, `GSI1SK` `SEL#{modality}#{representation}#{granularity}#DIM#{dimension}#{routeId}` | A disabled record carries a `ttl` 90 days ahead. |
| Alias reservation | `PK` `TENANT#{tenantId}#VECTOR_ROUTING`, `SK` `VECTOR_ALIAS#{alias}` | Deleted when its route is disabled. |

The dimension in a sort key is zero-padded to five digits so that text order equals numeric
order. Vectors themselves are not stored in the config table: they live in OpenSearch indexes and
S3 Vectors indexes. Other services read vector routes through the API only. The detailed record
fields are in [search indexes](search-indexes.md), [vector indexes](vector-indexes.md) and
[vector routes](vector-routes.md).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API under `/indexes` | [API](api.md) |
| Events with source `media-lake.indexes` | [Events](events.md) |
| Health | `GET` `/indexes/health`, a dependency self-test that probes the config table |
| Error codes | The error tables of each topic page and the shared catalog in `layers/shared-utilities/python/shared_utilities/exceptions.py` |

The permission of every route is defined in `backend/src/auth/custom_authorizer/route_permissions.py`.

| Route family | Permission |
|---|---|
| Read search indexes | `search:read` |
| Create, update, activate, deactivate and delete search indexes | `search:update` |
| Read vector indexes and vector routes, resolve a selector, and query vectors | `platform.indexes:read` |
| Declare, update, revise and retire vector indexes; create, repoint and disable vector routes | `platform.indexes:manage` |
| Write and delete vectors through a route alias | `platform.indexes:write` |
| `GET` `/indexes/health` | `platform.observability:read` |

The vector index, vector route and vector data handlers check the same permission again inside the
handler, so both checks must pass.

## Configuration

The service has no block in the deployment configuration. Its deploy-time inputs are resolved
from the stack's parameters and from Systems Manager parameters:

| Setting | Source | Use |
|---|---|---|
| `CONFIG_TABLE_NAME` | Derived from the resource prefix and environment | The config table of every function and of the seeder. |
| `OPENSEARCH_ENDPOINT`, `OPENSEARCH_REGION` | Systems Manager parameter and stack region | The OpenSearch domain the functions call. |
| `OPENSEARCH_ROLE_ARN` | Systems Manager parameter of the `vectors` category role | The API function assumes this role for OpenSearch calls. |
| `S3_VECTOR_BUCKET_NAME` | Systems Manager parameter | The vector bucket that holds S3 Vectors indexes. |
| `Declarations` | Generated at synth from `backend/src/indexes/infra/vector_mappings.py` and the search projection constants | The records the seeder writes. |

The system vector indexes and routes come from the declarations in
`backend/src/indexes/infra/vector_mappings.py`. See [vector indexes](vector-indexes.md#system-declarations).

## Dependencies

| Calls | For |
|---|---|
| DynamoDB config table | Every registry record. |
| OpenSearch | Creating and deleting search and vector indexes, and writing, deleting and querying vectors. |
| S3 Vectors | Creating and deleting vector indexes, and writing, deleting and querying vectors. |
| EventBridge | Publishing the service's events and receiving its own request events, tenant lifecycle events and block publishes. |
| Schema service | The reconcilers read the block catalog to derive each tenant's mapping. |
| Runtime resource registry in the config table | Recording each S3 Vectors index so the teardown sweeper removes it before its bucket. |

| Called by | For |
|---|---|
| The `store-embeddings` pipeline node | Resolving a route and writing and deleting an asset's vectors. |
| The `voice-index-match` pipeline node | Querying a speaker route. |
| [Search](../search/overview.md) | Listing and querying vector routes for semantic retrieval. |
| [Config](../config/overview.md) | Listing active vector indexes (`GET` `/indexes/vector-indexes`) for the search profile editor's channel picker. |
| The web application | The Indexes administration pages. |
| [Audit](../audit/overview.md) | Recording the service's events, and waiting for the `indexes` erasure acknowledgement. |
| [Tenants](../tenants/overview.md) | Activating a tenant from `ContentIndexReconciled`. |
| [Search](../search/overview.md) | Reading the tenants' content indexes and deriving field bindings from `ContentIndexReconciled`, rebuilding every saved match of a tenant in its percolator index after an active `assets` or `entities` run, and evaluating the `DocumentIndexed` events that a mapping backfill publishes. |

## Security and tenancy

- Every record key starts with the tenant, and every route reads the tenant from the request
  context. A caller cannot name another tenant's index or route.
- The vector query filters on a `tenant_id` field inside the nearest-neighbour search. The write
  route does not set that field. The `store-embeddings` node writes it from its own execution
  context. See [vector data](vector-data.md#tenant-isolation).
- The vector routes require a permission in the handler and at the edge. A pipeline role that
  holds only `platform.indexes:write` can land vectors and cannot declare, revise or repoint
  anything.
- The API function keeps its own execution role and assumes the `vectors` OpenSearch category
  role. The create and delete workers run as that role. The category role's OpenSearch index
  pattern is `vec-osm-*`, which matches the names of vector indexes created from system
  declarations. The workers name search indexes `{tenantId}-{indexType}-{id prefix}`, which the
  pattern does not cover, so OpenSearch can refuse the creation of a search index made through
  the API and leave the record `failed`.
- The API function holds S3 Vectors data-plane actions on the vector bucket and its indexes. The
  workers hold index lifecycle actions, and the delete worker also holds vector listing and
  deletion actions.
- System records cannot be deleted or retired through the API.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Vectors per write request | 500 | [Vector data](vector-data.md) |
| Vector dimension | 1 to 4096 | [Vector indexes](vector-indexes.md) |
| Neighbours per query (`k`) | 1 to 200, default 10 | [Vector data](vector-data.md) |
| Asset identifiers per query | 100 | [Vector data](vector-data.md) |
| Filterable metadata per vector on S3 Vectors | 2,048 bytes | [Vector data](vector-data.md) |
| Page size of list routes | 50 by default, at most 100 | [API](api.md) |
| Search index name | 3 to 200 characters | [Search indexes](search-indexes.md) |
| Vector index shards and replicas | At most 64 shards and 8 replicas | [Vector indexes](vector-indexes.md) |
| OpenSearch request timeout for writes and deletes | 25 seconds | [Vector data](vector-data.md) |
| Retention of a deleted search index record | 30 days | [Search indexes](search-indexes.md) |
| Retention of a retired vector index or a disabled route record | 90 days | [Vector indexes](vector-indexes.md) |

## Operations

- `GET` `/indexes/health` reports the state of the config table dependency and the build version.
- The create and delete rules retry a failed invocation twice. A search index whose provisioning
  fails moves to the status `failed`, records the error message and publishes `SearchIndexFailed`.
- The stack publishes the API function ARN as the stack output `IndexesApiFunctionArn`.
- The functions emit Powertools logs, traces and metrics.
- No alarm specific to this service is defined in `infra/constructs/domain/index_service.py`.

## Related

- [Search indexes](search-indexes.md)
- [Content indexes](content-indexes.md)
- [Vector indexes](vector-indexes.md)
- [Vector routes](vector-routes.md)
- [Vector data](vector-data.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Search](../search/overview.md)
- [Assets](../assets/overview.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
- [Tenancy](../../concepts/tenancy.md)

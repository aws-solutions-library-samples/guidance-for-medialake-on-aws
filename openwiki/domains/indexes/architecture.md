---
type: Domain Reference
title: Indexes architecture
description: The components of the Indexes service, what triggers each function, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-indexes
sources:
- id: indexes-service-stack
  title: infra/stacks/index_service_stack.py
  resource: ../../../infra/stacks/index_service_stack.py
- id: indexes-service-construct
  title: infra/constructs/domain/index_service.py
  resource: ../../../infra/constructs/domain/index_service.py
- id: indexes-api-handler
  title: backend/src/indexes/api/handler.py
  resource: ../../../backend/src/indexes/api/handler.py
- id: indexes-workers
  title: backend/src/indexes/workers
  resource: ../../../backend/src/indexes/workers
- id: indexes-vectors-constants
  title: infra/constants/_services/vectors.py
  resource: ../../../infra/constants/_services/vectors.py
- id: indexes-domain-layer
  title: layers/domain-indexes/pyproject.toml
  resource: ../../../layers/domain-indexes/pyproject.toml
provenance:
  extracted:
  - '23 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '7 event class(es) defined in domain/events.py; 4 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, publish_event(variable).'
  - 'DynamoDB table_name values declared in the service stack: config_table_name.'
  - '4 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Indexes service.
---

# Indexes architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Indexes API function]
    api --> cfg[(config table)]
    api --> bus{{Event bus}}
    api --> os[(OpenSearch)]
    api --> s3v[(S3 Vectors)]
    bus -- create request --> cw[create-search-index]
    bus -- delete request --> dw[delete-search-index]
    cw --> cfg
    dw --> cfg
    cw --> os
    dw --> os
    cw --> s3v
    dw --> s3v
    cw --> bus
    dw --> bus
    bus --> audit[Audit]
    seed[bootstrap-indexes custom resource] --> cfg
```

The diagram shows the API function, the two workers that the request events trigger, the stores
they use, and the custom resource that seeds the registry at deploy time.

`IndexServiceStack` deploys the service through the `IndexService` construct. The stack imports the
shared REST API, the authorizer, the OpenSearch endpoint, the VPC, the vector bucket and the
`vectors` OpenSearch category role from Systems Manager parameters. After the construct, an API
deployment trigger publishes the new routes.

The functions share the `domain-indexes` layer, which packages `backend/src/indexes/domain` and
`backend/src/indexes/infra` with the OpenSearch client library, and the OpenSearch client layer. The
handler bundles of the API function and the workers exclude `domain/` and `infra/`, which the layer
supplies. The bootstrap function uses no layer.

## Functions

| Function | Trigger | Purpose |
|---|---|---|
| `IndexesApi` | API Gateway, resource path `indexes`, in the VPC, provisioned concurrency 0 | Serves every route under `/indexes` and the health route. |
| `create-search-index` | Rule `{resource_prefix}-{environment}-index-create-requested`: source `media-lake.indexes`, detail type `SearchIndexCreateRequested`; 2 retries | Provisions the physical index of a `pending` search index. |
| `delete-search-index` | Rule `{resource_prefix}-{environment}-index-delete-requested`: source `media-lake.indexes`, detail type `SearchIndexDeleteRequested`; 2 retries | Removes the physical index of a `deleting` search index. |
| `{resource_prefix}-{environment}-bootstrap-indexes` | CloudFormation custom resource, on create and update | Seeds the system vector indexes, vector routes and search indexes. |

The API function and the two workers run in the VPC because OpenSearch is reachable only from it.
The workers use the background resource profile and the `vectors` OpenSearch category role as their
execution role. The API function keeps its own execution role and assumes the category role for
OpenSearch calls. The bootstrap function runs on Python 3.13 on `arm64` with a five-minute timeout.

## Stores

| Store | Content | Used by |
|---|---|---|
| `config` table | Search index, vector index, vector route and alias reservation records, and the ordinal counter | All functions |
| OpenSearch | Search indexes, and vector indexes whose targets are OpenSearch aliases or indexes | API function and both workers |
| S3 Vectors bucket | Vector indexes with S3 Vectors targets | API function and both workers |
| Runtime resource registry, in the `config` table | One row per S3 Vectors index created by the create worker | Create and delete workers |

See [overview](overview.md#data-model) for the record keys.

## Permissions

| Principal | Grants |
|---|---|
| API function | `GetItem`, `PutItem`, `UpdateItem`, `DeleteItem` and `Query` on the `config` table and its indexes, `DescribeTable` on the table for the health probe, `PutVectors`, `GetVectors`, `ListVectors`, `QueryVectors`, `DeleteVectors` and `GetIndex` on the vector bucket and its indexes, `events:PutEvents` on the application bus, and `sts:AssumeRole` on the category role. |
| Create worker | The `config` table actions, and `CreateIndex`, `DeleteIndex`, `GetIndex` and `ListIndexes` on the vector bucket and its indexes. |
| Delete worker | The `config` table actions, the S3 Vectors index actions of the create worker, and `ListVectors` and `DeleteVectors`. |
| Bootstrap function | `GetItem`, `PutItem`, `UpdateItem` and `Query` on the `config` table and its indexes. |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)
- [Search indexes](search-indexes.md)
- [Vector indexes](vector-indexes.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (23 routes, verified from decorators)

- **GET** (8): `/indexes/content-indexes/<family>/paths`, `/indexes/search-indexes`, `/indexes/search-indexes/<index_id>`, `/indexes/vector-indexes`, `/indexes/vector-indexes/<index_id>`, `/indexes/vector-routes`, `/indexes/vector-routes/<route_id>`, `/indexes/vector-routes/resolve`
- **POST** (8): `/indexes/search-indexes`, `/indexes/search-indexes/<index_id>/activate`, `/indexes/search-indexes/<index_id>/deactivate`, `/indexes/vector-indexes`, `/indexes/vector-indexes/<index_id>/revisions`, `/indexes/vector-routes`, `/indexes/vector-routes/<alias>/query`, `/indexes/vector-routes/<alias>/vectors`
- **PUT** (2): `/indexes/search-indexes/<index_id>`, `/indexes/vector-routes/<route_id>/targets`
- **PATCH** (1): `/indexes/vector-indexes/<index_id>`
- **DELETE** (4): `/indexes/search-indexes/<index_id>`, `/indexes/vector-indexes/<index_id>`, `/indexes/vector-routes/<alias>/vectors`, `/indexes/vector-routes/<route_id>`

## Events

Defined in `domain/events.py` (7): `SearchIndexCreateRequested`, `SearchIndexCreated`, `SearchIndexFailed`, `SearchIndexActivated`, `SearchIndexDeactivated`, `SearchIndexDeleteRequested`, `SearchIndexDeleted`.

Confirmed emitted via direct `publish_event(Class(...))` (4): `SearchIndexActivated`, `SearchIndexCreateRequested`, `SearchIndexDeactivated`, `SearchIndexDeleteRequested`.

Also emitted via factory/helper call(s): `_SearchIndexCreated()`, `_SearchIndexDeleted()`, `_SearchIndexFailed()`.

> Emission also uses indirection (publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `block-settings-updated`, `block-version-published`, `tenant-created`, `tenant-deletion-requested`. Corroborate with the domain CDK rule before treating as live.

## Worker directories with handler.py (4)

`bootstrap_indexes`, `content_index_reconcile`, `create_search_index`, `delete_search_index`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (8)

`content_index_events`, `events`, `models`, `taxonomy`, `validation`, `vector_index`, `vector_route`, `vectors`

## DynamoDB tables (declared in service stack)

`config_table_name`

## shared_utilities imports (AST)

`(root)`, `content_index_store`, `content_indexes`, `content_mapping`, `document_events`, `dynamo_utils`, `event_constants`, `events`, `exceptions`, `health_route`, `id_utils`, `mapping_tokens`, `models`, `pagination`, `reserved_tenants`, `runtime_registry`, `schema_client`, `sqs_send`, `tenant_index`, `time_utils`
<!-- generated:facts:end -->

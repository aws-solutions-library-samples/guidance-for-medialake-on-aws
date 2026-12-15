---
type: Domain Reference
title: Nodes architecture
description: The components of the Nodes service, what triggers each worker, the stores it uses,
  and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:NodesServiceStack
- domain-layer:domain-nodes
sources:
- id: nodes-stack
  title: infra/stacks/nodes_service_stack.py
  resource: ../../../infra/stacks/nodes_service_stack.py
- id: nodes-construct
  title: infra/constructs/domain/nodes_service.py
  resource: ../../../infra/constructs/domain/nodes_service.py
- id: nodes-api-handler
  title: backend/src/nodes/api/handler.py
  resource: ../../../backend/src/nodes/api/handler.py
- id: nodes-workers
  title: backend/src/nodes/workers
  resource: ../../../backend/src/nodes/workers
- id: domain-nodes-layer
  title: layers/domain-nodes
  resource: ../../../layers/domain-nodes
provenance:
  extracted:
  - '31 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '11 event class(es) defined in domain/events.py; 3 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, publish_event(variable).'
  - 'DynamoDB table_name values declared in the service stack: NodesConst.NODES_TABLE, self._nodes_table.table_name.'
  - '2 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Nodes service.
---

# Nodes architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Nodes API function]
    api --> table[(nodes table)]
    api --> osn[(nodes index)]
    api --> osp[(nodes-presets index)]
    api -- signed reads --> peers[Connectors, Teams, Users, Reviews, Integrations]
    api --> bus{{Event bus}}
    table -- stream --> idx[Preset search indexer]
    idx --> osp
    idx -. failed records .-> dlq[[Indexer dead-letter queue]]
    deploy[Stack deployment] --> s3[(Nodes content bucket)]
    deploy --> cr[Catalog seeder custom resource]
    s3 --> cr
    cr --> table
    cr --> osn
    cr --> bus
    ssm[(SSM parameters)] --> cr
    bus --> pipes[Pipelines patch adoption]
    bus --> tmpl[Templates lineage]
```

The diagram shows the API function and the stores it uses, the stream-driven preset indexer, the
seeder that runs during deployment, and the services that consume the events.

`NodesServiceStack` deploys the service. It creates the `nodes` table and uploads the node and block manifests under
`nodes-content/` in the shared `artifacts` bucket (CoreStack). It also creates the
`NodesService` construct, which creates the API function, the seeder and the indexer.

- **API function.** `backend/src/nodes/api/` is the code root of the function that serves every
  route under `/nodes`, and its handler is `handler.handler`. The function uses the API profile (512 MB,
  35 seconds), runs in the platform VPC and runs under the OpenSearch category role for `nodes`.
  `GET` `/nodes/health` is registered in addition to the routes in [API](api.md).
- **Domain layer.** `layers/domain-nodes` packages `backend/src/nodes/domain` and
  `backend/src/nodes/infra` as the modules `domain` and `infra`. The three functions import those modules from the layer. A change to either directory
  reaches the functions only after the layer is rebuilt.
- **Content bucket.** The stack uploads the shipped node and block content to this bucket, and the
  seeder reads it. The bucket blocks public access and requires TLS.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `seed_catalog` | CloudFormation custom resource: create and update; delete is a no-op | Load shipped nodes, presets, blocks and retirements. See [seeding](seeding.md). |
| `nodes_search_indexer` | `nodes` table stream, in batches of 25 with 3 retries and batch splitting, with failures reported per record; failed records go to a dead-letter queue | Project preset pointer rows into the `nodes-presets` index, and rebuild it on `{"action": "reindex"}`. See [presets](presets.md#the-index-projection). |

The stream mapping starts at the trim horizon. The dead-letter queue has a depth alarm and an
escalator when the stack receives the alarm topic. `infra/tests/test_stream_dlq_invariant.py`
checks that every stream mapping has a dead-letter queue.

## Stores

See [the data model](overview.md#data-model).

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (31 routes, verified from decorators)

- **GET** (14): `/nodes`, `/nodes/<node_id>`, `/nodes/<node_id>/presets`, `/nodes/<node_id>/presets/<preset_id>`, `/nodes/<node_id>/presets/<preset_id>/versions`, `/nodes/<node_id>/presets/<preset_id>/versions/<version>`, `/nodes/<node_id>/versions`, `/nodes/<node_id>/versions/<version>`, `/nodes/<node_id>/versions/<version>/presets`, `/nodes/blocks`, `/nodes/blocks/<block_id>`, `/nodes/field-options`, `/nodes/presets`, `/nodes/presets/facets`
- **POST** (11): `/nodes`, `/nodes/<node_id>/presets`, `/nodes/<node_id>/presets/<preset_id>/copy`, `/nodes/<node_id>/presets/<preset_id>/restore`, `/nodes/<node_id>/presets/<preset_id>/versions`, `/nodes/<node_id>/presets/from-instance`, `/nodes/<node_id>/validate`, `/nodes/<node_id>/versions`, `/nodes/blocks`, `/nodes/check-updates`, `/nodes/update-availability`
- **PATCH** (3): `/nodes/<node_id>`, `/nodes/<node_id>/presets/<preset_id>`, `/nodes/blocks/<block_id>`
- **DELETE** (3): `/nodes/<node_id>`, `/nodes/<node_id>/presets/<preset_id>`, `/nodes/blocks/<block_id>`

## Events

Defined in `domain/events.py` (11): `NodeCreated`, `NodeUpdated`, `NodeDeprecated`, `NodePresetCreated`, `NodePresetUpdated`, `NodePresetVersionPublished`, `NodePresetDeprecated`, `NodePresetDeleted`, `NodeDeleted`, `BlockCreated`, `BlockDeleted`.

Confirmed emitted via direct `publish_event(Class(...))` (3): `NodeCreated`, `NodeDeleted`, `NodeUpdated`.

> Emission also uses indirection (publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Worker directories with handler.py (2)

`nodes_search_indexer`, `seed_catalog`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (9)

`asset_contract`, `blocks`, `events`, `handles`, `models`, `presets`, `update_availability`, `validation`, `version_ranges`

## DynamoDB tables (declared in service stack)

`NodesConst.NODES_TABLE`, `self._nodes_table.table_name`

## shared_utilities imports (AST)

`(root)`, `compute_sizing`, `config_utils`, `dynamo_utils`, `events`, `health_route`, `models`, `node_conditions`, `pagination`, `parameters`, `release`, `service_signing`, `service_urls`, `time_utils`, `update_availability`
<!-- generated:facts:end -->

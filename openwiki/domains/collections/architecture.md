---
type: Domain Reference
title: Collections architecture
description: The components of the Collections service, what triggers each worker, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:CollectionsServiceStack
- domain-layer:domain-collections
sources:
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
- id: collections-constants
  title: infra/constants/_services/collections.py
  resource: ../../../infra/constants/_services/collections.py
- id: collections-api-handler
  title: backend/src/collections/api/handler.py
  resource: ../../../backend/src/collections/api/handler.py
- id: collections-workers
  title: backend/src/collections/workers
  resource: ../../../backend/src/collections/workers
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
provenance:
  extracted:
  - '40 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '16 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: injected_publisher, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: ConsumedEvents.ASSET_METADATA_UPDATED, ConsumedEvents.ASSET_PERMANENTLY_DELETED, ConsumedEvents.OBJECT_DELETED.'
  - '4 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Collections service.
---

# Collections architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway and authorizer]
    gw --> api[Collections API function]
    api --> table[(collections table)]
    api --> os[(collections index)]
    api --> art[(Display bucket)]
    api --> bus{{Event bus}}
    api -- signed reads --> dir[Users and Teams APIs]
    table -- stream --> idx[Collections indexer]
    idx --> os
    bus -- AssetPermanentlyDeleted, ObjectDeleted --> clean[Cleanup worker]
    bus -- AssetMetadataUpdated --> eval[Rule evaluator]
    sched15[Every 15 minutes] --> eval
    sched24[Every 24 hours] --> purge[Purge sweep]
    clean --> table
    eval --> table
    eval --> assets[(asset search index)]
    purge --> table
    purge --> art
```

The diagram shows the API function, its stores, the four workers, and the stream, events and
schedules that trigger them.

The service is deployed by `CollectionsServiceStack`. The collections table, its stream and the
`collections` search category belong to the data plane stack. The stack resolves them, and the
shared API, authorizer, Display bucket, VPC and alarm topic, from SSM parameters.

One API function (`backend/src/collections/api/`) serves every route behind the shared custom
authorizer. The `/collection-types` resource is attached to the same function. The function
runs in the platform VPC.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `index_collections` (`collections-indexer`) | The `collections` table stream, filtered to `META#CORE` rows, in batches of 25 | Project a core row into `collections-0001`, or delete its document. |
| `asset_cleanup` (`collections-cleanup`) | Event bus rule: `AssetPermanentlyDeleted` from `media-lake.assets` and `ObjectDeleted` from `media-lake.connectors` | Remove the purged asset's items from every collection. |
| `rule_evaluator` (`collections-rule-evaluator`) | A schedule every 15 minutes, and an event bus rule on `AssetMetadataUpdated` from `media-lake.assets` | Evaluate rules and reconcile dynamic and hybrid collections. |
| `purge_sweep` (`collections-purge-sweep`) | A schedule every 24 hours | Delete collections past their recovery window and tag their cover art. |

Each worker has a dead-letter queue with an alarm: `collections-indexer`, `collections-cleanup`,
`collections-rules` (the evaluator, for both triggers) and `collections-purge`. The indexer's
event source sends failed batches to its queue after 3 retries. The rule targets retry twice.

## Stores

| Store | Content |
|---|---|
| DynamoDB `collections` | Every record. One global secondary index, `GSI4`, serves two lookups. See [data model](data-model.md). |
| OpenSearch `collections-0001` | One document per collection, for listing. |
| OpenSearch asset index | Read by the rule matcher through the tenants' read aliases. |
| Display bucket | Cover art under `tenant/{tenantId}/`. |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)
- [Listing and search](listing.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (40 routes, verified from decorators)

- **GET** (12): `/collection-types`, `/collection-types/<type_id>`, `/collections`, `/collections/<collection_id>`, `/collections/<collection_id>/ancestors`, `/collections/<collection_id>/children`, `/collections/<collection_id>/items`, `/collections/<collection_id>/members`, `/collections/<collection_id>/rules`, `/collections/art-credits`, `/collections/favorites`, `/collections/shareable-principals`
- **POST** (12): `/collection-types`, `/collections`, `/collections/<collection_id>/favorite`, `/collections/<collection_id>/items`, `/collections/<collection_id>/items/<ref_key>/position`, `/collections/<collection_id>/items/<ref_key>/reinclude`, `/collections/<collection_id>/items/bulk`, `/collections/<collection_id>/members`, `/collections/<collection_id>/recover`, `/collections/<collection_id>/rules`, `/collections/<collection_id>/rules/evaluate`, `/collections/<collection_id>/rules/preview`
- **PUT** (8): `/collection-types/<type_id>`, `/collections/<collection_id>`, `/collections/<collection_id>/cover-art/<slot>`, `/collections/<collection_id>/items/<ref_key>`, `/collections/<collection_id>/members/<principal_id>`, `/collections/<collection_id>/parent`, `/collections/<collection_id>/rules/<rule_id>`, `/collections/<collection_id>/team`
- **DELETE** (8): `/collection-types/<type_id>`, `/collections/<collection_id>`, `/collections/<collection_id>/cover-art/<slot>`, `/collections/<collection_id>/favorite`, `/collections/<collection_id>/items/<ref_key>`, `/collections/<collection_id>/items/bulk`, `/collections/<collection_id>/members/<principal_id>`, `/collections/<collection_id>/rules/<rule_id>`

## Events

Defined in `domain/events.py` (16): `CollectionCreated`, `CollectionUpdated`, `CollectionDeleted`, `CollectionRecovered`, `CollectionMoved`, `CollectionOwnershipTransferred`, `CollectionItemAdded`, `CollectionItemsRemoved`, `CollectionShared`, `ShareRevoked`, `CollectionFavorited`, `CollectionUnfavorited`, `DynamicRuleEvaluated`, `CollectionTypeCreated`, `CollectionTypeUpdated`, `CollectionTypeDeleted`.

No direct `publish_event(Class(...))` call was found.

> Emission also uses indirection (injected_publisher, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## CDK EventBridge detail-type patterns

`ConsumedEvents.ASSET_METADATA_UPDATED`, `ConsumedEvents.ASSET_PERMANENTLY_DELETED`, `ConsumedEvents.OBJECT_DELETED`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (4)

`asset_cleanup`, `index_collections`, `purge_sweep`, `rule_evaluator`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (7)

`collection_search`, `errors`, `events`, `models`, `rule_matching`, `services`, `validation`

## shared_utilities imports (AST)

`(root)`, `api_helpers`, `content_indexes`, `display_art`, `events`, `exceptions`, `health_route`, `models`, `pagination`, `refs`, `service_signing`, `service_urls`
<!-- generated:facts:end -->

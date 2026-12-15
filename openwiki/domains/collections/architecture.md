---
type: Domain Reference
title: Collections architecture
description: The components of the Collections service, what triggers each worker, the stores it uses, how its functions are isolated, and code-derived structural facts.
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
- id: opensearch-constants
  title: infra/constants/_services/opensearch.py
  resource: ../../../infra/constants/_services/opensearch.py
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
- id: collections-api-handler
  title: backend/src/collections/api/handler.py
  resource: ../../../backend/src/collections/api/handler.py
- id: collections-api-container
  title: backend/src/collections/api/container.py
  resource: ../../../backend/src/collections/api/container.py
- id: collections-workers
  title: backend/src/collections/workers
  resource: ../../../backend/src/collections/workers
- id: collections-ports
  title: backend/src/collections/domain/ports.py
  resource: ../../../backend/src/collections/domain/ports.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
provenance:
  extracted:
  - '47 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '2 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: none detected via known patterns.'
  - '7 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Collections service.
---

# Collections architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway and authorizer]
    gw --> api[API function]
    api --> table[(collections table)]
    api --> os[(collections and items indexes)]
    api --> art[(Display bucket)]
    api -- creates --> group[Purge schedule group]
    api -- queues rule jobs --> smq[Saved-match queue]
    api -- signed calls --> peers[Search, Schema, Assets, Pipelines, Teams and Users APIs]
    table -- stream --> idx[Indexer]
    table -- stream --> relay[Relay]
    idx --> os
    relay --> bus{{Event bus}}
    bus -- CollectionMoved --> rewrite[Path rewrite worker]
    bus -- saved-match events --> smq
    smq --> match[Saved-match consumer]
    bus -- deletion and membership events --> life[Lifecycle worker]
    bus -- TenantDeletionRequested --> erase[Erasure sweeper]
    group -- one-shot schedule --> purge[Purge worker]
    rewrite --> table
    match --> table
    life --> table
    purge --> table
    purge --> os
    purge --> art
    erase --> table
    erase --> os
```

The diagram shows the API function and its stores, the seven workers, and the streams, events and
schedules that trigger them.

`CollectionsServiceStack` deploys the service. The collections table, its stream, the OpenSearch
indexes and their per-function search roles belong to the data plane stack. The service stack
resolves them, and the shared API, authorizer, Display bucket, VPC, event bus and alarm topic, from
SSM parameters. Every function runs in the platform VPC.

One API function (`backend/src/collections/api/`) serves every route behind the shared custom
authorizer. The `/collection-types` resource is attached to the same function. The route resolver
prefers a literal path to a parameterized one, so a literal such as `by-item`, `favorites`,
`orphaned` or `shareable-principals` is never read as a collection id, and the authorizer lists the
same literals. The function builds its services
per request over repositories bound to the request's tenant, and keeps its connections for the life
of the warm container.

The domain layer under `backend/src/collections/domain/` is pure Python. It reaches AWS, Search,
Schema, Assets, Pipelines, Teams and Users only through ports defined in `domain/ports.py`, which
`backend/src/collections/infra/` implements.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `indexer` (`collections-indexer`) | The table stream, filtered to `META#CORE` and `ITEM#` rows, in batches of 25 or after 1 second, 3 retries, with the failing batch bisected. | Projects core rows into the collections index and item rows into the items index. |
| `relay` (`collections-relay`) | The table stream, filtered to `META#CORE`, `ITEM#` and `RULE#` rows, in batches of 25 with no wait to fill a batch (a create's access event leaves as soon as the stream delivers it), the same retry. | Turns row changes into events and realtime messages and publishes them with the row's version. |
| `path_rewrite` (`collections-path-rewrite`) | A rule on `CollectionMoved` (source `media-lake.collections`) fills a queue, up to 5 invocations at once. | Rewrites the stored `path` of the moved collection's descendants, and refuses a branch that would pass the depth limit. |
| `saved_match` (`collections-saved-match`) | A rule on `SavedMatchHit`, `SavedMatchMiss` and `SavedMatchBackfillCompleted` (source `media-lake.search`) fills a queue, up to 10 invocations at once. The same queue carries `CollectionRuleJob` messages. | Applies Search's reports to item inclusions, runs sweeps and rule deletes. |
| `lifecycle` (`collections-lifecycle`) | A rule on `AssetPermanentlyDeleted`, `ObjectDeleted`, `EntityDeleted`, `EntityMerged`, `MemberRemoved`, `UserDeleted` and `TeamDeleted` fills a queue, up to 5 invocations at once. | Removes items, rehomes owners and removes grants and favorites. |
| `purge` (`collections-purge`) | One-shot schedules in the purge schedule group send a message to the purge queue. One message per invocation, up to 5 invocations at once. | Claims a due deleted root and removes its subtree. |
| `erasure_sweeper` (`collections-erasure-sweeper`) | A rule on `TenantDeletionRequested` (source `media-lake.tenants`) fills a queue, up to 2 invocations at once. | Erases a deleted tenant's data, including its `tenant/<id>/` folder in the Display bucket, and publishes `TenantDataErased`. |

Every worker reports failures per record. A record that fails is redelivered and then
dead-lettered. The stream consumers retry 3 times and send failed batches to their own
dead-letter queues. The queue consumers dead-letter a message after 5 deliveries, and the purge
queue after 3. Every dead-letter queue has an alarm, and every work queue has an alarm that fires
when more than 1,000 messages are visible for three 5-minute periods.

The path rewrite worker has a further alarm on `PathRewriteLagSeconds`, which is above 300 seconds
for two 5-minute periods when a move takes too long to reach its descendants, and one on
`DepthLimitExceeded` (any descendant left on its old path for being too deep). A third alarm,
`collections-large-collection`, fires when a collection holds more than 100,000 items. The purge queue's
visibility timeout is 30 minutes, because a purge may run to the function limit.

The behaviour of each worker is described with its topic: [listing](listing.md) for the indexer,
[events](events.md) for the relay, [hierarchy](hierarchy.md) for the path rewrite worker,
[rules](rules.md) for the saved-match consumer and [lifecycle](lifecycle.md) for the others.

## Isolation

Each function has its own IAM role that carries only what it uses, so a grant added for one
function never reaches another.

- The API, the indexer, the path rewrite worker, the saved-match consumer, the purge worker and the
  erasure sweeper each run as their own OpenSearch search category role, scoped to the two
  Collections indexes and the actions that function takes. The categories are `collections-api`,
  `collections-indexer`, `collections-path-rewrite`, `collections-saved-match`, `collections-purge`
  and `collections-erasure`.
- The relay and the lifecycle worker use no search, and get a role of their own. The relay's only
  grant besides the stream is to publish to the event bus.
- No function reads another domain's index or table. The API reaches other services only with
  signed calls as the identity `collections-service`, whose capability ceiling in the API stack is
  `users:list`, `teams:list`, `teams:read`, `search.saved-matches:write`, `schemas:read`,
  `assets:read`, `tenants.settings:read` and `pipelines:execute`. The IAM grant on the call is network reachability, and the
  ceiling is authority. Both are required.
- No function reads the tenant's configuration table. The API reads the tenant settings through
  the Tenants API (`GET /tenants/{id}/settings`); only Auth's authorizer and the WebSocket check
  read the row directly (an owner-approved exception, because they sit on the authorizer path).

## Stores

| Store | Content |
|---|---|
| DynamoDB `collections` | Every record, with four indexes: `by-parent`, `by-owner`, `by-grantee` and `by-ref`. |
| OpenSearch `collections-v2-0001` | One document per collection, for listing and subtree queries. |
| OpenSearch `collection-items-0001` | One document per item, for item lists, counts and the automatic cover. |
| Display bucket | Uploaded cover images under `tenant/{tenantId}/collections/`. |
| EventBridge Scheduler group | One one-shot purge schedule per deleted root. |

The Deprovision sweeper finds the schedule group by its name prefix, and the collections table is in
its list of tables. See [data model](data-model.md) for the rows and the indexes.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)
- [Data model](data-model.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (47 routes, verified from decorators)

- **GET** (19): `/collection-types`, `/collection-types/<type_id>`, `/collection-types/<type_id>/schema`, `/collections`, `/collections/<collection_id>`, `/collections/<collection_id>/ancestors`, `/collections/<collection_id>/children`, `/collections/<collection_id>/cover/<slot>/image`, `/collections/<collection_id>/cover/<slot>/image-url`, `/collections/<collection_id>/cover/credits`, `/collections/<collection_id>/grants`, `/collections/<collection_id>/items`, `/collections/<collection_id>/items/excluded`, `/collections/<collection_id>/move-preview`, `/collections/<collection_id>/rules`, `/collections/by-item`, `/collections/favorites`, `/collections/orphaned`, `/collections/shareable-principals`
- **POST** (13): `/collection-types`, `/collections`, `/collections/<collection_id>/actions/<action_id>/run`, `/collections/<collection_id>/items`, `/collections/<collection_id>/items/<ref_key>/restore`, `/collections/<collection_id>/items/remove`, `/collections/<collection_id>/move`, `/collections/<collection_id>/reassign`, `/collections/<collection_id>/recover`, `/collections/<collection_id>/rules`, `/collections/<collection_id>/rules/<rule_id>/backfill`, `/collections/<collection_id>/rules/preview`, `/collections/<collection_id>/upgrade-type`
- **PUT** (5): `/collections/<collection_id>/cover/<slot>`, `/collections/<collection_id>/favorite`, `/collections/<collection_id>/grants/<kind>/<grantee_id>`, `/collections/<collection_id>/inheritance`, `/collections/<collection_id>/owner`
- **PATCH** (4): `/collection-types/<type_id>`, `/collections/<collection_id>`, `/collections/<collection_id>/items/<ref_key>`, `/collections/<collection_id>/rules/<rule_id>`
- **DELETE** (6): `/collection-types/<type_id>`, `/collections/<collection_id>`, `/collections/<collection_id>/cover/<slot>`, `/collections/<collection_id>/favorite`, `/collections/<collection_id>/grants/<kind>/<grantee_id>`, `/collections/<collection_id>/rules/<rule_id>`

## Events

Defined in `domain/events.py` (2): `DomainEvent`, `Stamp`.

No direct `publish_event(Class(...))` call was found.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `asset-permanently-deleted`, `collection-moved`, `entity-deleted`, `entity-merged`, `member-removed`, `object-deleted`, `saved-match-backfill-completed`, `saved-match-failed`, `saved-match-hit`, `saved-match-miss`, `team-deleted`, `tenant-deletion-requested`, `user-deleted`. Corroborate with the domain CDK rule before treating as live.

## Worker directories with handler.py (7)

`erasure_sweeper`, `indexer`, `lifecycle`, `path_rewrite`, `purge`, `relay`, `saved_match`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (32)

`access`, `actions_service`, `auto_cover`, `cover`, `cover_service`, `defaults`, `erasure`, `errors`, `events`, `favorites_service`, `grants_service`, `index_documents`, `item_access`, `item_transitions`, `items_service`, `keys`, `lifecycle`, `lifecycle_service`, `metadata_validation`, `models`, `order_keys`, `ports`, `purge`, `realtime`, `rules_consumer`, `rules_service`, `services`, `size_watch`, `stream_events`, `type_actions`, `type_rules`, `types_service`

## shared_utilities imports (AST)

`(root)`, `api_helpers`, `collection_access`, `display_art`, `event_constants`, `events`, `exceptions`, `health_route`, `http_client`, `http_exceptions`, `id_utils`, `models`, `refs`, `request_context`, `runtime_registry`, `schema_client`, `service_signing`, `service_urls`, `sqs_send`, `tenant_keys`
<!-- generated:facts:end -->

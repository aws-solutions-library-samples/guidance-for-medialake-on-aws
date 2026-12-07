---
type: Domain Overview
id: domain-collections
title: Collections
description: The Collections service groups assets and asset segments into named, nestable, shareable sets, either by hand or by rules.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-collections
sources:
- id: backend-src-collections
  title: backend/src/collections
  resource: ../../../backend/src/collections
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
- id: collections-constants
  title: infra/constants/_services/collections.py
  resource: ../../../infra/constants/_services/collections.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: resource-attributes
  title: backend/src/auth/custom_authorizer/resource_attributes.py
  resource: ../../../backend/src/auth/custom_authorizer/resource_attributes.py
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
- id: collections-errors
  title: backend/src/collections/domain/errors.py
  resource: ../../../backend/src/collections/domain/errors.py
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
---

# Collections

## Purpose

The Collections service lets people and assistants organize media. A collection is a named set of
items, where an item is a whole asset or one segment of an asset. A collection can sit inside
another collection, belong to a user or a team, be shared with other users and teams at a
permission level, and fill itself from rules that match asset metadata. The service stores the
grouping only. It never changes an asset.

## Responsibilities

The service owns:

- collection records, their ownership, nesting and soft deletion;
- item membership, the play order of items, and the record of items that rules must not re-add;
- dynamic membership rules and the evaluation that applies them;
- sharing with users and teams, and the record-level capability checks;
- favorites, collection types and curated cover art;
- the search projection of collections, and the removal of membership when an asset is purged.

It does not own:

| Concern | Owner |
|---|---|
| The assets and segments that items refer to | [Assets](../assets/overview.md) |
| Searching assets, and the asset search index that rules query | [Search](../search/overview.md) |
| Route-level authorization of every request | [Auth](../auth/overview.md) |
| Users, teams and team roles | [Users](../users/overview.md) and [Teams](../teams/overview.md) |
| Delivery of live updates to browsers | [WebSocket transport](../websocket_transport/overview.md) |
| Tenant limits | [Tenants](../tenants/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Collection | A named set of items with one owner. Identified by a UUID. |
| Item | A member of a collection: an asset (`kind: asset`) or an asset segment (`kind: asset_segment`, with an extent). A reference of kind `entity` is refused with a validation error. |
| Item key (`ref_key`) | The canonical key of an item's reference, for example `ASSET#{assetId}`. It is the item's identity within a collection. |
| Position | An integer that orders the items of a collection. |
| Owner | Exactly one of a user (`owner_id`) or a team (`owner_team_id`). |
| Member | A user or a team that a collection is shared with, at a permission level. |
| Permission | One of `viewer`, `contributor`, `editor`, `admin`, in ascending order. |
| Membership type | `manual`, `dynamic` or `hybrid`. Dynamic and hybrid collections apply rules. |
| Rule | A set of conditions on asset fields that selects assets for a collection. |
| Exclusion | A record that an item was removed by hand and that rules must not add it again. |
| Collection type | A tenant-level template that binds a name, an icon, a color and an optional metadata schema. |
| Favorite | A collection a user has marked for quick access. |
| Soft deletion | Marking a collection `deleted` with a purge date 30 days later. |
| Cover art | A curated image of a collection, stored by slot (`poster`, `banner`, `square`). It is not an asset. |

## Architecture

```mermaid
flowchart LR
    users[Users and assistants] --> gw[API Gateway and authorizer]
    gw --> api[Collections API]
    api --> table[(collections table)]
    api --> art[(Display bucket)]
    api --> os[(collections index)]
    api --> assetidx[(asset search index)]
    api --> dir[Users and Teams APIs]
    api --> bus{{Event bus}}
    table -- stream --> indexer[Collections indexer]
    indexer --> os
    bus -- AssetPermanentlyDeleted, ObjectDeleted --> cleanup[Cleanup worker]
    bus -- AssetMetadataUpdated --> evaluator[Rule evaluator]
    schedule[15 minute schedule] --> evaluator
    daily[24 hour schedule] --> purge[Purge sweep]
    cleanup --> table
    evaluator --> table
    evaluator --> assetidx
    purge --> table
    purge --> art
```

The diagram shows the API, the table and the two indexes it uses, the four workers, and what
triggers each worker.

One API function serves every route. Four workers run beside it: an indexer, a cleanup worker, a
rule evaluator and a purge sweep. See [architecture](architecture.md).

## Data model

```mermaid
erDiagram
    COLLECTION ||--o{ ITEM : holds
    COLLECTION ||--o{ RULE : "is filled by"
    COLLECTION ||--o{ EXCLUSION : "protects against rules with"
    COLLECTION ||--o{ MEMBER : "is shared through"
    COLLECTION ||--o| LEASE : "is locked during evaluation by"
    COLLECTION }o--|| COLLECTION_TYPE : "has a"
    COLLECTION |o--o{ COLLECTION : "is the parent of"
    USER_FAVORITE }o--|| COLLECTION : marks
```

The diagram shows a collection and the records it owns. A member is not a separate record: the
sharing maps on the collection hold it.

All records live in one DynamoDB table named `collections`, encrypted with the platform's
customer-managed key, with DynamoDB Streams on (new and old images). Every partition key begins
with `TENANT#{tenantId}`. The records, their keys and their stored fields are in
[data model](data-model.md). A second copy of each collection core row is projected into the
`collections-0001` OpenSearch index for listing; see [listing and search](listing.md).

| Record | Partition key | Sort key |
|---|---|---|
| Collection core | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `META#CORE` |
| Item | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `ITEM#{ref_key}` |
| Rule | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `RULE#{ruleId}` |
| Exclusion | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `EXCLUSION#{ref_key}` |
| Evaluation lease | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `LEASE#RULE_EVALUATION` |
| Favorite | `TENANT#{tenantId}#USER#{userId}` | `FAVORITE#COLLECTION#{collectionId}` |
| Collection type | `TENANT#{tenantId}#COLLECTION_TYPE#{typeId}` | `META#CORE` |

Other services read the core row: the custom authorizer reads the owner and the sharing maps
directly from it to decide access, using the key contract above. The audit domain indexes the
service's events as audit records.

## Interfaces

- Routes: see [API](api.md). The service serves `/collections` and `/collection-types`, and a
  health route, `GET` `/collections/health`, which needs `platform.observability:read`.
- Events: see [events](events.md). The service publishes the events with source
  `media-lake.collections` listed there and consumes the events listed there.
- Live updates: the service pushes `collections.membership_changed`, `collections.order_changed`
  and `collections.rule_evaluated` messages to the channels `collections:collection:{collectionId}`
  and `collections:tenant:{tenantId}`, through the realtime transport.

### Permissions

The custom authorizer maps each route to one permission before the service runs. The routes are
listed with their permissions in `backend/src/auth/custom_authorizer/route_permissions.py`.

| Route group | Permission |
|---|---|
| List collections, favorites and collection types | `collections:list` |
| Read a collection, its children, ancestors, favorites, rules, rule preview, art credits | `collections:read` |
| Create a collection or a collection type | `collections:create` |
| Update a collection, set its parent or team, write or clear cover art, write or evaluate rules, update a type | `collections:update` |
| Delete a collection or a type, recover a collection | `collections:delete` |
| List members | `collections.members:list` |
| Add or change a member, list shareable principals | `collections.members:add` |
| Remove a member | `collections.members:remove` |
| List items | `collections.items:list` |
| Add, replace or reorder an item, bulk add, re-include | `collections.items:add` |
| Remove an item, bulk remove | `collections.items:remove` |

The system Viewer permission set includes `collections:list`, `collections:read` and
`collections.items:list`. The system Editor set adds `collections:create`, `collections:update`,
`collections.members:add`, `collections.members:remove`, `collections.items:add` and
`collections.items:remove`. The Gateway client strategy that serves assistants allows
`collections:list`, `collections:read`, `collections:create` and the three item permissions.

A route permission is the outer gate. The service then checks the caller's capability on the
specific collection; see [sharing and access](sharing.md).

### Errors

The service returns the shared error envelope. Its own codes are below. Other failures use the
platform's codes, for example `FORBIDDEN` (403) when a record-level capability check fails and
`VALIDATION_ERROR` (400) for an invalid body.

| Code | Status | Condition |
|---|---|---|
| `VALIDATION_ERROR` | 400 | A field is invalid or a limit is exceeded. |
| `COLLECTION_NOT_FOUND` | 404 | The collection does not exist, or is soft-deleted and the route does not read deleted collections. |
| `COLLECTION_TYPE_NOT_FOUND` | 404 | The collection type does not exist. |
| `RULE_NOT_FOUND` | 404 | The rule does not exist on the collection. |
| `NAME_CONFLICT` | 409 | A sibling collection, or a collection type, already uses the name or id. |
| `COLLECTION_ID_CONFLICT` | 409 | A collection with the generated identifier already exists. |
| `HIERARCHY_CYCLE` | 409 | A move would make a collection its own ancestor. |
| `VERSION_CONFLICT` | 409 | An update that carries an expected version found another version. |
| `COLLECTION_TYPE_IN_USE` | 409 | A collection still uses the type being deleted. |
| `MAX_DEPTH_EXCEEDED` | 400 | A placement would exceed 10 nesting levels. |
| `BATCH_SIZE_EXCEEDED` | 400 | A bulk call holds more than 100 items. |
| `HAS_CHILDREN` | 400 | The collection has sub-collections and `cascade` is not set. |
| `NOT_TEAM_MEMBER` | 403 | The caller is not a member of the team they assign or transfer to. |
| `RULE_EVALUATION_IN_PROGRESS` | 429 | An evaluation of the collection already holds the lease. |

## Configuration

| Setting | Where | Value |
|---|---|---|
| `COLLECTIONS_TABLE_NAME` | Every function | The table name, read from SSM. |
| `OPENSEARCH_ENDPOINT` | API, indexer, rule evaluator | The OpenSearch endpoint, read from SSM. When it is empty the API lists from the table. |
| `OPENSEARCH_COLLECTION_INDEX` | API, indexer, rule evaluator | `collections-0001`. |
| `PLATFORM_API_BASE_URL` | API | The API Gateway endpoint that the API calls to read users and teams. |
| `DISPLAY_BUCKET` | API, purge sweep | The Display bucket. Cover art routes refuse to run without it. |
| `RULE_MATCH_LIMIT` | Rule evaluation | Maximum matches read per rule. Default 10,000. The stack does not set it. |
| `PURGE_BATCH_LIMIT` | Purge sweep | Maximum collections purged per tenant per run. Default 100. The stack does not set it. |
| Rule evaluation interval | Schedule | 15 minutes. |
| Purge sweep interval | Schedule | 24 hours. |
| Soft-deletion retention | Code | 30 days. |
| Evaluation lease lifetime | Code | 300 seconds. |

The stack deploys no per-tenant configuration. The service reads no runtime configuration keys.

## Dependencies

| Dependency | Use |
|---|---|
| DynamoDB `collections` table | All records. |
| OpenSearch `collections-0001` | Listing, filtering and sorting of collections. |
| OpenSearch asset index (Search domain) | Rule matching, through the shared `content_indexes` helper. |
| Users and Teams APIs | The directory read behind `GET` `/collections/shareable-principals`, signed with SigV4 as the service's own identity. |
| Display bucket | Cover art objects. |
| Event bus | Domain events, realtime messages, and the events the workers consume. |
| Assets and Connectors | Producers of `AssetMetadataUpdated`, `AssetPermanentlyDeleted` and `ObjectDeleted`. |
| Custom authorizer | Route permission and the owner and sharing data it reads from the core row. |
| WebSocket transport | Delivery of the live updates. |

Callers: the web application, assistants through the Gateway tools `list_collections`,
`get_collection`, `list_collection_items`, `create_collection`, `add_to_collection` and
`remove_from_collection`, and the audit domain as an event consumer.

## Security and tenancy

- **Tenant isolation.** Every key begins with `TENANT#{tenantId}`, and every repository instance
  is bound to one tenant taken from the request context. Scans add a `tenant_id` filter inside
  the shared scan helper, not at the call sites. Search queries add a `tenant_id` term to every
  query.
- **Cross-tenant work.** Scheduled workers need to cover every tenant. In its scheduled scans, only
  `infra/sweep.py` reads across tenants. It returns identifiers only, it has no route, and a
  test in `backend/tests/collections/test_sweep_isolation.py` fails the build if any module under `api/` imports it. The tenant for every
  later read comes from the row, never from the event.
- **Access.** The route permission gates the request. The owner and the sharing maps on the core
  row then decide what a caller can do with one collection. See [sharing and
  access](sharing.md).
- **The access list is not exposed.** A collection response omits the sharing maps and carries a
  share count instead. The table index omits the maps from its projection. The search document
  replaces them with `sharedWith` and `readable_by`, which only the service's own query reads.
- **Directory reads.** The shareable-principals route reads users and teams with the service's
  own identity and returns an id, a display name and, for users, an email. Nothing else.
- **Cover art.** The API stores only bitmap formats, checks the bytes rather than the declared
  type, and accepts a base64 body instead of a URL, so the service never fetches a
  caller-supplied address.
- **Data handled.** Names, descriptions, tags, free metadata and user and team identifiers.
  Asset content is not stored.
- **IAM.** The API, the indexer and the rule evaluator run as the shared `collections` search
  role. That role can create indexes, read and write `collections-*`, and read the tenants' asset
  read aliases only. The API role also reads and writes the table, publishes events, reads and
  writes `tenant/*` objects in the Display bucket, and invokes `GET` `/v1/users` and `GET` `/v1/teams`.
  The cleanup worker and the purge sweep read and write the table; the purge sweep also tags
  Display objects.

## Limits

| Limit | Value |
|---|---|
| Collection or rule or type name length | 255 characters |
| Description length | 2,000 characters |
| Nesting depth | 10 levels, root included |
| Rules per collection | 20 |
| Conditions per rule | 20 |
| Shares per collection (users and teams together) | 100 |
| Items per bulk add or remove | 100 |
| Exclusions per collection | 1,000 |
| Page size on list routes | 1 to 100 (art credits: 1 to 200) |
| Rule matches read per rule | 10,000 |
| Soft-deletion retention | 30 days |
| Cover art image | 2 MiB, 200 to 4,096 pixels per side |
| Principals returned by the picker | 500 per kind |

The service enforces no per-tenant collection quota. `QUOTA_EXCEEDED` exists as an error class
that no code raises.

## Operations

- Every worker has a dead-letter queue with a depth alarm that notifies the platform alarm topic:
  `collections-indexer`, `collections-cleanup`, `collections-rules` and `collections-purge`.
- The indexer retries a failed stream batch 3 times, splits it on error and reports partial
  failures per record. After that it sends the batch to its dead-letter queue.
- The cleanup rule target, the two rule evaluator targets and the purge schedule target retry 2
  times before their dead-letter queues.
- Metrics: `CollectionsIndexed`, `CollectionsDeindexed`, `IndexDocumentFailed`,
  `CleanupEventsProcessed`, `CleanupMembershipsRemoved`, `CleanupSkippedReversible`,
  `CleanupMalformedEvent`, `RuleEvaluations`, `RuleAssetsAdded`, `RuleAssetsRemoved`,
  `RuleEvaluationFailed`, `RuleEvaluationIncomplete`, `RuleEvaluationSkipped`,
  `RuleEvaluationMissingTenant` and `CollectionsPurged`.
- When the collections index fails a list query, the API logs `CollectionsListDegraded` with
  `degraded: true` and lists from the table. The stack defines no alarm on that log field.
- The `GET` `/collections/health` route probes the table and returns the result.

## Related

- [Data model](data-model.md)
- [Items and ordering](membership.md)
- [Dynamic rules](rules.md)
- [Sharing and access](sharing.md)
- [Hierarchy, deletion and recovery](lifecycle.md)
- [Listing and search](listing.md)
- [Cover art](cover-art.md)
- [Collection types](types.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Assets](../assets/overview.md)
- [Search](../search/overview.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)

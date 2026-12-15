---
type: Domain Overview
id: domain-collections
title: Collections
description: The Collections service groups assets, asset segments and entities into named, nestable, shareable sets that people fill by hand or that rules fill automatically.
status: draft
owners:
- media-platform
resource_refs:
- stack:CollectionsServiceStack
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
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
- id: collections-errors
  title: backend/src/collections/domain/errors.py
  resource: ../../../backend/src/collections/domain/errors.py
- id: shared-collection-access
  title: layers/shared-utilities/python/shared_utilities/collection_access.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/collection_access.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Collections

## Purpose

The Collections service lets people, pipelines and assistants organize media. A collection is a
named set of items, where an item is a whole asset, one segment of an asset, or an entity. A
collection can sit inside another collection, belong to a user or a team, be shared with users,
teams or the whole tenant at a level, and fill itself from rules that Search evaluates. The service
stores the grouping only and never changes an asset or an entity.

## Responsibilities

The service owns:

- collection records, their ownership, nesting, soft deletion, recovery and purge;
- item membership, the order of items, and the record of items that people hid from a rule;
- rule rows and their state, and the application of Search's reports to items;
- grants, inherited access, ownership transfer, and the access rule that decides every request;
- collection types, their item rules, their metadata block binding and their actions;
- covers, favorites, and the two search indexes of collections and items;
- every Collections event, published from the table stream.

It does not own:

| Concern | Owner |
|---|---|
| The assets and segments that items refer to | [Assets](../assets/overview.md) |
| The entities that items refer to | [Entities](../entities/overview.md) |
| Rule documents, saved matches, matching and backfills | [Search](../search/overview.md) |
| Block definitions and compiled schemas for collection metadata | [Schema](../schema/overview.md) |
| Running a pipeline | [Pipelines](../pipelines/overview.md) |
| Route-level authorization and the access projection | [Auth](../auth/overview.md) |
| Users, teams and team roles | [Users](../users/overview.md) and [Teams](../teams/overview.md) |
| Delivery of live updates to browsers | [WebSocket transport](../websocket_transport/overview.md) |
| Tenant settings and tenant deletion | [Tenants](../tenants/overview.md) |

## Key concepts

The [glossary](../../GLOSSARY.md) defines each term once. The table shows where this domain
describes it.

| Term | Described in |
|---|---|
| Collection, Owner | [Hierarchy](hierarchy.md), [Sharing](sharing.md) |
| Item, Ref key | [Items and ordering](membership.md) |
| Inclusion, Exclusion, Restore | [Items and ordering](membership.md) |
| Collection rule, Saved match, Backfill | [Rules](rules.md) |
| Grant, Grantee, Inherited access | [Sharing](sharing.md) |
| Orphaned collection | [Lifecycle](lifecycle.md) |
| Collection type | [Types](types.md) |
| Collection action, Slot | [Actions](actions.md) |
| Cover | [Cover art](cover-art.md) |
| Relay | [Events](events.md) |

Two terms are specific to this service. A **ref key** is the canonical string identity of an
item's reference within a collection: `ASSET#{assetId}`, `ENTITY#{entityId}` or a segment key
that begins `ASEG#`. An **order key** is the string that places an item in its collection, compared
byte by byte.

## Architecture

```mermaid
flowchart LR
    users[People, pipelines and assistants] --> gw[API Gateway and authorizer]
    gw --> api[API function]
    api --> table[(collections table)]
    api --> os[(collections and items indexes)]
    api --> art[(Display bucket)]
    api -- signed calls --> peers[Search, Schema, Assets, Pipelines, Teams, Users]
    table -- stream --> idx[Indexer]
    table -- stream --> relay[Relay]
    idx --> os
    relay --> bus{{Event bus}}
    bus --> rewrite[Path rewrite]
    bus --> match[Saved-match consumer]
    bus --> life[Lifecycle worker]
    bus --> erase[Erasure sweeper]
    sched[Purge schedule] --> purge[Purge worker]
    rewrite --> table
    match --> table
    life --> table
    purge --> table
    erase --> table
    bus --> auth[Auth projection]
```

The diagram shows the API function, the table and indexes it uses, the relay that publishes every
event, and the workers that react to events and schedules.

The API function never publishes an event. It writes rows, and one relay reads the table stream
and publishes, so a bus failure cannot lose an event. One indexer fills both indexes from the same
stream. Five more workers react to events and schedules. [Architecture](architecture.md) lists each
worker's trigger and the isolation of each function.

## Data model

```mermaid
erDiagram
    COLLECTION ||--o{ ITEM : holds
    COLLECTION ||--o{ RULE : "is filled by"
    COLLECTION |o--o{ COLLECTION : "is the parent of"
    COLLECTION }o--|| COLLECTION_TYPE : "has a"
    COLLECTION ||--o{ GRANT : "is shared through"
    GRANT }o--|| GRANTEE_ROW : "is indexed by"
    USER ||--o{ FAVORITE : keeps
    FAVORITE }o--|| COLLECTION : marks
```

The diagram shows a collection and the rows that belong to it. A grant is not a separate row: the
collection's grant maps hold it, and a user or team grant has a grantee row that serves the
`by-grantee` index.

All rows live in one DynamoDB table named `collections-v2`, encrypted with the platform's
customer-managed key, with a stream of new and old images. Every partition key begins with
`TENANT#{tenantId}`. A collection's partition holds its core row, its item rows and its rule rows.
Four secondary indexes serve the children list, owner rehoming, grant cleanup and the lookup of the
collections that hold an item. Two OpenSearch indexes, `collections-v2-0001` and
`collection-items-0001`, are projections that answer lists and counts, never authorization.
[Data model](data-model.md) gives the keys and fields. Other services read this data through events:
Auth projects the access facts, and Assets and Entities keep a local list of the collections that
hold each of their records.

Retention: a deleted collection keeps its rows for 30 days and is then purged. A tenant's rows are
erased on tenant deletion.

## Interfaces

The routes are in [API](api.md) and the events in [events](events.md). The custom authorizer
checks the route permission, and the service then checks the caller's level on the collection (see
[sharing](sharing.md)).

| Permission | Routes |
|---|---|
| `collections:list` | `GET /collections`, `GET /collections/favorites`, `GET /collections/by-item` |
| `collections:create` | `POST /collections` |
| `collections:read` | `GET /collections/{id}`, `GET /collections/{id}/children`, `GET /collections/{id}/ancestors`, `GET /collections/{id}/cover/credits`, `GET /collections/{id}/cover/{slot}/image`, `PUT` and `DELETE /collections/{id}/favorite`, `POST /collections/{id}/actions/{actionId}/run` |
| `collections:update` | `PATCH /collections/{id}`, `POST /collections/{id}/move`, `POST /collections/{id}/upgrade-type`, `PUT` and `DELETE /collections/{id}/cover/{slot}`, `PUT /collections/{id}/owner`, `GET /collections/{id}/move-preview` |
| `collections:delete` | `DELETE /collections/{id}`, `POST /collections/{id}/recover` |
| `collections:admin` | `GET /collections/orphaned`, `POST /collections/{id}/reassign` |
| `collections.grants:list` | `GET /collections/{id}/grants` |
| `collections.grants:add` | `PUT /collections/{id}/grants/{granteeKind}/{granteeId}`, `PUT /collections/{id}/inheritance`, `GET /collections/shareable-principals` |
| `collections.grants:remove` | `DELETE /collections/{id}/grants/{granteeKind}/{granteeId}` |
| `collections.items:list` | `GET /collections/{id}/items`, `GET /collections/{id}/items/excluded` |
| `collections.items:add` | `POST /collections/{id}/items`, `PATCH /collections/{id}/items/{refKey}`, `POST /collections/{id}/items/{refKey}/restore` |
| `collections.items:remove` | `POST /collections/{id}/items/remove` |
| `collections.rules:list` | `GET /collections/{id}/rules`, `POST /collections/{id}/rules/preview` |
| `collections.rules:write` | `POST /collections/{id}/rules`, `PATCH` and `DELETE /collections/{id}/rules/{ruleId}`, `POST /collections/{id}/rules/{ruleId}/backfill` |
| `collection-types:list`, `:read`, `:create`, `:update`, `:delete` | The `/collection-types` routes by verb. See [types](types.md). |
| `platform.observability:read` | The health route, `/collections/health` |

Every error uses the platform envelope and the classes in [error classes](../../concepts/error-classes.md).
A caller who cannot read a collection gets `COLLECTION_NOT_FOUND` (404), and a caller who can read
it and lacks the level gets `FORBIDDEN` (403). Each topic page lists the codes of its routes. The
errors that any route can return are `VALIDATION_ERROR`, `COLLECTION_NOT_FOUND`, `FORBIDDEN` and
`VERSION_CONFLICT`.

## Configuration

| Setting | Where | Default and use |
|---|---|---|
| `collections.tenant_wide_grants_enabled` | Tenants, read through `GET /tenants/{id}/settings` with a signed call and a 60-second cache | On. When off, tenant-wide grants are refused and stop counting. A failed read counts as off (cached 5 seconds). |
| `collections.max_per_tenant` | The same call (`featureFlags.collectionsMaxPerTenant`) | 100,000. A create past it is refused with `QUOTA_EXCEEDED` (409). A failed read keeps the default. |
| `COLLECTIONS_TABLE_NAME` | Every function | The table name. |
| `OPENSEARCH_ENDPOINT`, `OPENSEARCH_REGION` | Functions with a search role | The cluster. |
| `OPENSEARCH_COLLECTION_INDEX`, `OPENSEARCH_COLLECTION_ITEMS_INDEX` | Functions with a search role | `collections-v2-0001` and `collection-items-0001`. |
| `PLATFORM_API_BASE_URL` | The API and purge functions | The base URL for signed calls to other services, including the Tenants settings read. |
| `DISPLAY_BUCKET` | The API, purge and erasure functions | The bucket for cover uploads. |
| `COLLECTIONS_PURGE_SCHEDULE_GROUP`, `COLLECTIONS_PURGE_QUEUE_ARN`, `COLLECTIONS_PURGE_DELIVERY_ROLE_ARN` | The API and purge functions | The purge schedule group, its target queue and the role Scheduler uses. |
| `COLLECTIONS_SAVED_MATCH_QUEUE_URL` | The API function | The queue that carries rule jobs. |

The service has no other runtime configuration keys. The retention window of 30 days, the queue
alarm threshold and the path rewrite lag alarm are constants in
`infra/constants/_services/collections.py`.

## Dependencies

| Service or resource | Used for |
|---|---|
| DynamoDB, OpenSearch, S3 (Display bucket), EventBridge, EventBridge Scheduler, SQS | Storage, search, covers, events, purge schedules and work queues. |
| Search | Registers, backfills, previews and deregisters saved matches. Sends hits, misses and backfill completions. |
| Schema | The compiled schema of a type's block. |
| Assets | Whether an asset exists, and an asset's media type, through `POST /assets/resolve`. |
| Entities | Whether an entity exists, through `POST /entities/batch-get` (capability `entities:read`). |
| Pipelines | Starts the run of an action, on behalf of the caller. |
| Teams and Users | A caller's team roles, and the people picker. |
| Tenants | The tenant settings (`GET /tenants/{id}/settings`, capability `tenants.settings:read`) and `TenantDeletionRequested`. |

Callers of Collections: the web application and assistants through the API, and Pipelines, which
sets covers with its service identity. Consumers of Collections events are Auth, the WebSocket
transport, Notifications, Audit, Assets, Entities and Pipelines (see `contracts/consumers.json`).

## Security and tenancy

- **Isolation.** Every partition key starts with `TENANT#{tenantId}`. Every repository is bound to
  the tenant of the request, every index query filters on `tenantId` and routes by the tenant id,
  and a page token from another tenant is refused.
- **Access.** One pure function decides every request from table rows read with a strongly
  consistent read. Index data picks candidates and decides nothing. A collection the caller cannot
  read is not found. Auth keeps a version-stamped copy of the same facts for the authorizer.
- **Identities.** Calls to other services are signed as `collections-service` with a fixed
  capability ceiling. A pipeline action runs with the caller's own `pipelines:execute`.
- **Data handled.** The service stores names, descriptions, metadata that the tenant's block
  defines, user and team ids, and cover images. It stores no email address. Uploaded covers carry
  no EXIF or XMP metadata.
- **A new collection's first seconds.** Auth's copy of the access facts catches up a moment after
  a create answers (about a second, sometimes a few), so the authorizer would refuse the creator's
  first reads with 403. It does not: when the projection has no row for the collection, or for
  one of its ancestors (a parent and child created together), the authorizer (and the WebSocket
  subscribe check) read each missing row from this table once, consistently (at most 5), and decide with the same rules (see
  [the fallback](../auth/authorizer.md#collection-access-fallback)). This is the one read of this
  table by another domain, and it is never cached. The UI still keeps the create response as the
  collection's data and, for an id this client created in the last 10 seconds, retries a refused
  read (403 or 404) with a short backoff, showing "Setting up your new collection" instead of an
  error; that covers a fallback that could not be served.
- **Encryption.** The table uses the platform's customer-managed key.
- **IAM.** Each function has its own role. See [architecture](architecture.md#isolation).

## Limits

| Limit | Value |
|---|---|
| Name, description | 255 and 2,000 characters; no control characters (a description may hold line breaks and tabs) and no text-direction override or isolate characters, else `INVALID_CHARACTERS` |
| Metadata | 64 KiB |
| Nesting | 100 levels |
| Grants per collection | 100 |
| Rules per collection | 20 |
| Items per bulk call | 250 |
| Items per list page | 200 |
| Collections per list page | 100 |
| Collections per tenant | 100,000 by default (`collections.max_per_tenant`, soft: counted from the index) |
| Items per collection | No cap. A collection above 100,000 items raises the `collections-large-collection` alarm. |
| Retention before purge | 30 days |
| Cover image | 2 MiB, 200 to 4,096 pixels per side |

The limits of each topic are on its page.

## Operations

- **Alarms.** Every dead-letter queue and every work queue has an alarm. The path rewrite worker
  alarms when `PathRewriteLagSeconds` stays above 300 seconds.
- **Quota and size.** A create refused for the tenant quota records `CollectionQuotaExceeded`.
  A collection that holds more than 100,000 items records `CollectionItemsOverThreshold` (checked
  after items are added by hand or by a rule, at most once per collection every 10 minutes), which
  raises the `collections-large-collection` alarm. Both are in the `MediaLake/Collections`
  namespace. Items per collection are not capped.
- **Depth.** A move whose descendants would pass the depth limit raises
  `collections-path-rewrite-depth-limit` (see [hierarchy](hierarchy.md)).
- **Metrics.** Each worker publishes counts and lags: the indexer's `IndexLagSeconds`, the relay's
  `RelayLagSeconds` and `PublishFailures`, the saved-match consumer's `RuleDriftCount`, the purge
  worker's `CollectionsPurged` and `PurgeIncomplete`, and the lifecycle and erasure counts.
- **Rebuilding an index.** `scripts/reindex-collections.py` rebuilds both indexes from the table.
- **Runbooks.** See the [operations runbook](../../runbooks/runbook-operations.md).

## Related

- [Architecture](architecture.md)
- [API](api.md)
- [Events](events.md)
- [Data model](data-model.md)
- [Hierarchy](hierarchy.md)
- [Items and ordering](membership.md)
- [Rules](rules.md)
- [Sharing and access](sharing.md)
- [Lifecycle](lifecycle.md)
- [Listing and favorites](listing.md)
- [Types](types.md)
- [Actions](actions.md)
- [Cover art](cover-art.md)

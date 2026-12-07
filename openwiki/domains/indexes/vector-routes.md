---
type: Domain Topic
title: Vector routes
description: How the Indexes service maps a logical alias or selector onto physical vector indexes, resolves a selector to one route, and repoints a route without changing its callers.
status: draft
owners:
- media-platform
sources:
- id: indexes-vector-route-domain
  title: backend/src/indexes/domain/vector_route.py
  resource: ../../../backend/src/indexes/domain/vector_route.py
- id: indexes-vector-routes-route
  title: backend/src/indexes/api/routes/vector_routes.py
  resource: ../../../backend/src/indexes/api/routes/vector_routes.py
- id: indexes-vector-models
  title: backend/src/indexes/api/vector_models.py
  resource: ../../../backend/src/indexes/api/vector_models.py
- id: indexes-vector-route-repository
  title: backend/src/indexes/infra/vector_route_repository.py
  resource: ../../../backend/src/indexes/infra/vector_route_repository.py
- id: indexes-vector-keys
  title: backend/src/indexes/infra/vector_keys.py
  resource: ../../../backend/src/indexes/infra/vector_keys.py
- id: indexes-vector-mappings
  title: backend/src/indexes/infra/vector_mappings.py
  resource: ../../../backend/src/indexes/infra/vector_mappings.py
- id: indexes-handler
  title: backend/src/indexes/api/handler.py
  resource: ../../../backend/src/indexes/api/handler.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: shared-exception-handlers
  title: layers/shared-utilities/python/shared_utilities/exception_handlers.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/exception_handlers.py
---

# Vector routes

## Overview

A vector route is the logical address of a vector capability. A caller that writes or queries
vectors names a route alias, for example the alias of the visual segment embeddings of video, and
never a physical index. The route maps that alias onto one or more physical targets. A rebuild, a
re-shard or a change of backend is then an edit to one route record, and no caller changes.

The route layer is independent of OpenSearch aliases. A target can be an OpenSearch alias, a
concrete OpenSearch index or an S3 Vectors index, which has no alias, so one mechanism covers both
backends.

## Rules and behaviour

### Record

| Field | Meaning |
|---|---|
| `route_id` | `vroute-{id}` for an API-created route and `vroute-{slug}` for a system route. |
| `alias` | The logical handle callers use. Lowercase letters, digits and hyphens, 3 to 120 characters. |
| Selector | `modality`, `representation`, `granularity`, `dimension` and the optional `embedding_space`. |
| `is_default` | Whether the route answers an underspecified selector. |
| `targets` | The physical destinations. At least one is required on creation. |
| `write_index_id` | The one target that receives writes. `null` declares a read-only query view. |
| `query_strategy` | `single`, `fan_out_rrf` or `fan_out_max`. |
| `status` | `active` or `disabled`. |

A target carries `index_id`, `target_kind`, `read_target`, `write_target`, `role` and `weight`.
`target_kind` is `opensearch_alias`, `opensearch_index` or `s3_vector_index`. `role` is
`read_write`, `read_only` or `write_only`, and `weight` defaults to 1.0. A `read_write` or
`read_only` target must carry a `read_target`, and a `read_write` or `write_only` target must carry
a `write_target`.

### Invariants

- `write_index_id` must name a target whose role permits writes. It is explicit and is never
  derived from the roles, because two writable targets, which is the normal state during a cutover,
  would split writes across two indexes.
- A route with the strategy `single` has at most one readable target.
- Every target must name an existing vector index of the tenant, and that index's dimension must
  equal the route's `dimension`.
- At most one active route is the default for each modality, representation and granularity. The
  check runs when a route is created.
- At most one active route holds an alias. A reservation row in the route partition enforces it.

### Creation

`POST /indexes/vector-routes` requires `platform.indexes:manage`. The request carries `alias`,
`modality`, `representation`, `granularity`, `dimension` (1 to 4096), `targets`, and optional
`name`, `embeddingSpace`, `isDefault` (false by default), `writeIndexId` and `queryStrategy`
(`single` by default). The route builds the record, checks the invariants, and writes the route row
and the alias reservation in one transaction. A second active route with the same alias fails the
transaction with a conflict. The route answers 201.

### Repointing

`PUT /indexes/vector-routes/<route_id>/targets` replaces `targets`, `writeIndexId` and
`queryStrategy` together with optimistic concurrency, because the three are one decision. A write
that changed `targets` and not `writeIndexId` would leave a window in which the route names a
write target that is absent from its targets. The route validates the resulting record, not the
request, before it writes. A system route can be repointed, and the seeder does not revert a route
whose version is above 1.

### Disabling

`DELETE /indexes/vector-routes/<route_id>` disables a route and never deletes it. It refuses a
system route. It sets the status to `disabled` and a `ttl` 90 days ahead, releases the alias
reservation in the same transaction, and answers 202. A disabled route does not resolve and
keeps its targets, so the question of what it pointed at stays answerable. No route re-enables a
disabled route.

### Resolving a selector

`GET /indexes/vector-routes/resolve` requires `platform.indexes:read`. It takes `modality`
(required) and optionally `representation`, `granularity`, `dimension` and `embeddingSpace`.

- The values are lowercased and checked against the closed vocabularies. An unknown value or a
  non-integer `dimension` is a validation error.
- The components must be given left to right: modality, representation, granularity, dimension.
  A gap, for example a dimension without a granularity, is a validation error. The lookup is a
  `begins_with` condition on the `GSI1` sort key, whose `SEL#` prefix orders the components from
  coarse to fine, and a gap cannot be expressed in that key.
- The lookup collects active routes, paging through the index until it has 25, and then narrows by
  `embeddingSpace` when it is supplied. A route without an embedding space matches a request that
  does not name one.
- One match is the answer. With several matches, the single default route is the answer. With no
  single default, the request fails and lists every candidate with its dimension, embedding space
  and default flag. The service does not choose by write order and does not substitute a broader
  selector, because a route into a different vector space returns plausible but wrong neighbours.

### Resolving an alias

The write, delete and query routes find a route by alias. The lookup pages through the tenant's
routes and keeps the active routes with that alias. No match or several matches fail the request.
The alias reservation makes several matches impossible for routes created through the API.

### Query strategies

The strategy decides which targets a query reads. See [vector data](vector-data.md#querying).

| Strategy | Targets read | Merge |
|---|---|---|
| `single` | The first target in the route's list, readable or not. | None. |
| `fan_out_rrf` | Every target. | Highest score per key. |
| `fan_out_max` | Every target. | Highest score per key. |

A `write_only` target among the selected targets makes the query fail with 409. The query path
merges `fan_out_rrf` the same way as `fan_out_max`. It does not compute a
reciprocal-rank fusion.

### System routes

The seeder writes one route per system declaration. The route has `route_id` `vroute-{slug}`, the
slug as its alias, one `read_write` target of weight 1.0, the declared index as `write_index_id`,
the strategy `single`, and the declaration's embedding space. An OpenSearch declaration targets the
read and write aliases of its ordinal. An S3 Vectors declaration targets its index name. See
[vector indexes](vector-indexes.md#system-declarations).

### Registration order

`/indexes/vector-routes/resolve` is a static path and the handler imports the vector route module
before the modules that declare `/indexes/vector-routes/<route_id>`, so that `resolve` does not
bind as a route identifier.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> active: repoint
    active --> disabled: disable
    disabled --> [*]: time-to-live expiry
```

The diagram shows the lifecycle of a route as the API applies it: a route stays active across any
number of repoints and ends as a disabled record that expires.

| Status | Resolves | Accepts writes and queries | Alias reservation |
|---|---|---|---|
| `active` | Yes | Yes | Held |
| `disabled` | No | No | Released |

## Interfaces

| Route | Permission | Success |
|---|---|---|
| `GET /indexes/vector-routes` | `platform.indexes:read` | 200 |
| `POST /indexes/vector-routes` | `platform.indexes:manage` | 201 |
| `GET /indexes/vector-routes/resolve` | `platform.indexes:read` | 200 |
| `GET /indexes/vector-routes/<route_id>` | `platform.indexes:read` | 200 |
| `PUT /indexes/vector-routes/<route_id>/targets` | `platform.indexes:manage` | 200 |
| `DELETE /indexes/vector-routes/<route_id>` | `platform.indexes:manage` | 202 |

The list takes `limit` (50 by default, at most 100) and `cursor`, and returns `items` and a
`pagination` block. The routes that write, delete and query vectors through an alias are described
in [vector data](vector-data.md). The full request and response shapes are in [API](api.md).

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `VALIDATION_ERROR` | A selector gap, an unknown vocabulary value, a non-integer dimension, a missing modality, a target that names an unknown index, a target dimension that differs from the route's, a write index that is not a writable target, a `single` route with several readable targets, another active default for the same modality, representation and granularity, or a `limit` that is not a positive integer. |
| 400 | `BAD_REQUEST` | The body fails validation, no active route matches a selector or an alias, or several match without a single default. |
| 403 | `FORBIDDEN` | The caller lacks the permission, or the route is a system route and cannot be disabled. |
| 404 | `NOT_FOUND` | No route record has the identifier for the tenant. |
| 409 | `CONFLICT` | The `version` does not match, the route exists, or an active route already holds the alias. |

The not-found and ambiguous route failures derive from `ValueError`. The shared `ValueError`
handler renders them as 400 `BAD_REQUEST`, and the service does not map them to 404 or 409.

## Limits

| Limit | Value |
|---|---|
| Alias length | 3 to 120 characters |
| Dimension | 1 to 4096 |
| Active routes collected by one resolve | 25 |
| Route list page size | 50 by default, at most 100 |
| Retention of a disabled route | 90 days |

## Related

- [Overview](overview.md)
- [Vector indexes](vector-indexes.md)
- [Vector data](vector-data.md)
- [API](api.md)
- [Error classes](../../concepts/error-classes.md)

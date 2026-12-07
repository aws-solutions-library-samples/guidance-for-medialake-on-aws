---
type: Domain Topic
title: Search graph search
description: How POST /search/graph answers multi-hop questions over entities, relationships, assets and moments from a declarative plan.
status: draft
owners:
- media-platform
sources:
- id: search-graph-route
  title: backend/src/search/api/routes/graph_search.py
  resource: ../../../backend/src/search/api/routes/graph_search.py
- id: search-graph-plan
  title: backend/src/search/domain/graph_plan.py
  resource: ../../../backend/src/search/domain/graph_plan.py
- id: search-graph-executor
  title: backend/src/search/domain/graph_executor.py
  resource: ../../../backend/src/search/domain/graph_executor.py
- id: search-graph-gateway
  title: backend/src/search/infra/graph_gateway.py
  resource: ../../../backend/src/search/infra/graph_gateway.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Search graph search

## Overview

`POST /search/graph` answers a structural question exactly: which assets or moments involve these
entities, and what are those entities related to. It is a different question from `POST /search`,
which ranks content by relevance. A graph search has no profile, no scoring and no fusion, and it
needs `search:read`. The caller sends a plan that names entity sets, relationship hops and what to
return; the service resolves the names, follows the relationships and reads the matching assets and
moments. The response explains each step.

## Rules and behaviour

### The plan

The body is a JSON object with these members. An unknown key, an undefined set name or a value past
a limit is an error that names the offending field.

| Member | Meaning |
|---|---|
| `entities` | Required. The starting sets. Each has an `as` alias, and exactly one of `name` (a non-empty string of at most 200 characters) or `ids`. It can add a `type` and `includeSimilar` (a boolean, allowed only with `name`). |
| `hops` | Optional. Each hop derives a new set from an earlier one: `as`, `from`, `relationship` (a type id or a list), `direction` (`out`, `in` or `any`, default `any`) and `toType`. A hop must name a relationship, a `toType` or both. |
| `assets` | Optional. Keep the assets linked to the sets: `withAll` (every set), `withAny` (at least one) or both. |
| `segments` | Optional. Keep the moments where the sets co-occur: `withAll`, `withAny`, `evidence` (any of `appearance`, `speaker`, `mention`, default all three) and `limit`. |
| `groupBy` | Optional. `{type}` groups what was found by the co-occurring entities of that type. |
| `limit` | Optional. The number of assets to return. |

A plan needs at least one of `assets`, `segments` and `hops`. A set can be named once. An alias
starts with a letter and has at most 32 characters of letters, digits, `-` and `_`. A set name in
`withAll` or `withAny` must be defined by `entities` or `hops`, and a set cannot be in both.
Entity and relationship type ids are 1 to 128 characters of letters, digits and `_.:-`.

### Execution

1. **Resolve each named set.** A name matches in three tiers, tried in order: exact (the name or an
   alias equals the text, ignoring case), partial (every word of the text appears in a name or
   alias) and close (a fuzzy match). The first tier with candidates decides. A tier with one entity
   resolves the set, a tier with several makes it ambiguous, and no candidate means not found. A set
   given by `ids` resolves as given. Entities of the same type whose names look like records of the
   same thing (a surname and a full name, a place with and without its region) are reported as
   `similar`, at most five, and are joined into the set only when the step sets `includeSimilar`.
2. **Stop on ambiguity.** When any set is ambiguous, the search stops with status
   `needs_clarification` and the candidates (at most five per set). When a set is not found and none
   is ambiguous, the status is `no_match`. The service does not guess which entity was meant.
3. **Hop.** Each hop reads the relationships index for edges from the source set in the given
   direction, filtered by relationship type and target type, and keeps at most 200 entities. The
   response records the edge each entity was reached by.
4. **Assets.** The service reads asset documents whose `entity_ids` (direct links plus one hop) match
   the selection, sorted by title. Each row lists which set matched which entity and whether the link
   is `direct` or `related`.
5. **Moments.** The service reads moment documents whose per-segment evidence matches the selection,
   narrowed to the requested evidence kinds, sorted by asset and start time. A moment also matches
   through one carrier: when `mention` evidence is allowed, an interview or story that is about,
   mentions, features or has as participant one of the set's entities counts as a mention of it, with
   the carrier reported as `via`.
6. **Group.** With `groupBy`, the service groups the found moments (or the found assets when there
   are no moments) by the entities of that type that co-occur with the sets, at most 20 groups, most
   frequent first.

A selection whose required set is empty returns no rows for that part and says so in `explain`.

### Response

| Member | Content |
|---|---|
| `status` | `ok`, `no_results`, `needs_clarification` or `no_match`. |
| `entities` | One resolution entry per starting set: `as`, `query`, `status` (`resolved`, `ambiguous` or `not_found`), the match kind (`id`, `exact`, `partial` or `close`), the entity or candidates, and `similar` and `included`. |
| `sets` | Each set's alias and size, and for a hop set the first 20 `reachedBy` edges. |
| `groups`, `assets`, `segments` | The found rows, each with the path that explains it. |
| `totals` | The full number of matching assets and moments. |
| `explain` | One short sentence per step. |
| `truncated` | `true` when a total exceeds the rows returned. |
| `asked` | Which of `assets` and `segments` the plan requested, so a caller can tell none found from not asked. |

The response carries `Cache-Control: private`.

### Read planes

The executor reads four kinds of document from the tenant's content indexes through
`shared_utilities.content_indexes`, which adds the `tenant_id` and `document_kind` terms to every
read.

| Read | Index and kind |
|---|---|
| Entity names and types | `entities_{tenant}_read`, kind `entity` |
| One hop of relationships | `entities_{tenant}_read`, kind `relationship`, with asset-sourced edges excluded |
| Assets | `assets_{tenant}_read`, kind `asset`, through `entity_ids` |
| Moments | `segments_{tenant}_read`, kind `segment`, through `segment_entity_evidence` |

Entity, asset and moment reads that serve a user apply the lifecycle clauses, which exclude
entities whose status is `deleted`, `archived`, `trashed` or `purging` and those whose lifecycle
state is `merged`, and the same statuses on assets and moments. An entity lookup by id and the
relationship read apply no lifecycle clause, because an edge can name a trashed entity that still
has a name. A single terms clause carries at most 1,000 ids. A read that times out, fails on a
shard or finds a missing index raises an error, so the service never answers an empty 200 for a
read it could not complete.

## Interfaces

| Route | Permission |
|---|---|
| `POST /search/graph` | `search:read` |

See [API](api.md). The entity, relationship and moment documents come from [Entities](../entities/overview.md)
and [Assets](../assets/overview.md).

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `GRAPH_PLAN_INVALID` | The body is not valid JSON, or the plan breaks a rule. The response carries the `field` that holds the offending value. |
| 503 | `GRAPH_SEARCH_UNAVAILABLE` | A read plane could not be read. |

## Limits

| Limit | Value |
|---|---|
| Entity sets | 6 |
| Hops | 3 |
| Ids per set | 50 |
| Relationship types per hop | 10 |
| Sets in one `withAll` or `withAny` | 6 |
| Asset `limit` | Default 20, at most 50 |
| Moment `limit` | Default 50, at most 200 |
| Entities added by one hop | 200 |
| Ambiguity candidates | 5 per set |
| Similar entities reported | 5 per entity |
| Groups | 20 |
| `reachedBy` edges reported | 20 per set |
| Ids in one terms clause | 1,000 |

## Related

- [Search requests](query.md)
- [Projections](projections.md)
- [Entities](../entities/overview.md)
- [Overview](overview.md)

---
type: Domain Topic
title: Search requests
description: The request members, regimes, filters, sorting, paging, response shape, plan, capabilities, suggestions and telemetry of the Search API.
status: draft
owners:
- media-platform
sources:
- id: search-content-route
  title: backend/src/search/api/routes/content_search.py
  resource: ../../../backend/src/search/api/routes/content_search.py
- id: search-list-profiles
  title: backend/src/search/api/routes/list_profiles.py
  resource: ../../../backend/src/search/api/routes/list_profiles.py
- id: search-request-shaping
  title: backend/src/search/domain/request_shaping.py
  resource: ../../../backend/src/search/domain/request_shaping.py
- id: search-query-builder
  title: backend/src/search/domain/query_builder.py
  resource: ../../../backend/src/search/domain/query_builder.py
- id: search-plan
  title: backend/src/search/domain/plan.py
  resource: ../../../backend/src/search/domain/plan.py
- id: search-composite-cursor
  title: backend/src/search/domain/composite_cursor.py
  resource: ../../../backend/src/search/domain/composite_cursor.py
- id: search-telemetry
  title: backend/src/search/domain/telemetry.py
  resource: ../../../backend/src/search/domain/telemetry.py
- id: search-gateway
  title: backend/src/search/infra/search_gateway.py
  resource: ../../../backend/src/search/infra/search_gateway.py
- id: search-phase-timings
  title: backend/src/search/domain/phase_timings.py
  resource: ../../../backend/src/search/domain/phase_timings.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: frontend-search-api
  title: frontend/src/features/search/api/index.ts
  resource: ../../../frontend/src/features/search/api/index.ts
---

# Search requests

## Overview

`POST /search` runs one profile-resolved search. It spans every document kind the resolved
profile targets (assets, moments and entities) and answers with ranked items, per-kind counts,
facets and a search plan. Companion routes report what the profile can do
(`GET /search/capabilities`), suggest filter values (`POST /search/suggestions`), list the
profiles a caller may select (`GET /search/profiles`) and record impressions and clicks
(`POST /search/telemetry`). The retrieval and ranking stages that sit between the request and the
response are described in [retrieval](retrieval.md) and [ranking](ranking.md).

## Rules and behaviour

### Request members

`POST /search` reads a JSON body. A member of the wrong type is a 400, never a coercion.

| Member | Meaning |
|---|---|
| `q` | The query text, parsed under the profile's syntax policy. An empty query matches every document the filters admit. |
| `pageSize` | An integer from 1 to 100. Default 24. |
| `cursor` | The opaque `nextCursor` of the previous page. |
| `profileId`, `lastUsedProfileId`, `userDefaultProfileId` | Candidate profiles, tried in this order before the tenant default. |
| `profileRevision` | The profile revision the client read from capabilities. An integer; a different current revision is a 409. |
| `semantic` | Whether to run vector and provider lanes. The profile can override it. |
| `types` | The document kinds to return. See [Narrowing the response](#narrowing-the-response). |
| `fields` | The item fields to return. See [Narrowing the response](#narrowing-the-response). |
| `filters` | `values`, `ranges`, `presence` and `entities`. See [Filters](#filters). |
| `sort` | `relevance` (default), `createdAt`, `updatedAt` or a field id the profile offers. A string. |
| `order` | `asc` or `desc`, a string. Any other string is read as `desc`. |
| `includeDeleted` | When `true`, the lifecycle exclusions are not applied. Default `false`. |
| `mergeMoments` | When `false`, moment merging is skipped for this request even if the profile enables it. |

`types` and `fields` are also read from the query string as comma-separated lists. The body wins
when both are present.

### Profile selection

The route resolves the profile from the caller's selectable profiles in this order: the requested
id, the last-used id, the user default id, the tenant default id. A candidate that is absent,
unselectable or not executable falls through. When the requested profile is not the one served,
the plan carries a `profileSubstituted` degradation. When no candidate resolves, the route answers
503 `PROFILE_UNAVAILABLE`. See [profiles](profiles.md).

### Regimes

The `sort` member selects one of three regimes.

| Regime | When | Behaviour |
|---|---|---|
| Relevance | `sort` is `relevance` | Every channel retrieves its window, the windows are fused, capped per asset and optionally reranked into a materialized ordering, and pages are cut from that ordering. |
| Lane merge | A field sort without semantic retrieval | Each lexical channel sorts natively and the service merges the sorted lanes under a composite cursor. There is no fusion, no router consultation, no result set, no per-asset cap and no rerank. |
| Field order after fusion | A field sort with semantic retrieval | The relevance regime runs, then the fused window (at most `fusion.depth` rows) is ordered by the requested field in process. |

Moment merging needs one moment's segments to arrive next to each other, so it runs only in the
relevance regime. A field sort with moment merging enabled records a `strategyUnavailable`
degradation with reason `momentMergeRequiresRelevanceSort`. Under lane merge the plan's `fusion` entry is `{strategy: null, applied: false,
reason: fieldSortIsNotFused}`, the `diversity` entry reports `applied: false`, and a profile with
rerank enabled records a `rerankUnavailable` degradation with reason `rerankRequiresRelevanceSort`.

A sort field the profile does not offer is ignored: the lane sorts by `updated_at` descending and
the plan records `sortNotExposedByProfile`. A sort field the profile offers that no searched
projection binds for sorting is a 400 with detail `sortFieldNotBound`. A lane whose projection
lacks the field sorts its rows after every row that carries it, and the plan records
`sortFieldAbsentOnChannel`.

### Collection filter

`filters.collectionId` is one collection id (a string of 1 to 128 characters; anything else is a
400). It narrows every channel, assets, moments and entities, to the documents whose
`collection_ids` hold that id. The match is exact: it is a `term` on `collection_ids` through the
platform binding `content.collectionId`, and it does not include child collections. The profile need
not expose the field as a facet. A lane whose projection lacks the binding compiles to `match_none`
and the plan records `projectionBindingMissing`. The plan lists the filter in `appliedFilters`, and the
id is part of the cache key of the materialized relevance ordering.

`POST /search/collections/<collection_id>` is the same search with the id taken from the path (the
Gateway's `search_collection` tool). A body that names another `filters.collectionId` is a 400.

Who may read a collection is decided by Auth and Collections, never by Search, which does not read
the Collections table. `build_query` takes a `collection_readable` function for the caller's
readable-collection check. When it answers `False` for the id, the filter compiles to `match_none`,
so a collection the caller cannot read returns nothing, the same as an empty one.

The route answers it once per request (`backend/src/search/infra/collection_access_gateway.py`): a SigV4-signed
`GET /collections/{id}` as `search-service` on behalf of the caller (`X-On-Behalf-Of-User`, and
`X-On-Behalf-Of-Permissions: collections:read`). The authorizer intersects the `search-service`
ceiling (which holds `collections:read` and `collections:admin`) with that permission, and Collections answers with the
caller's own access. Only a 200 is readable. A 403 or 404, a failed or slow call (3 seconds), no
human caller, a caller without `collections:read` or a deployment without `PLATFORM_API_BASE_URL`
reads as not readable. The answer is part of the materialized-ordering cache key, so a cursor made
for a caller who can read the collection does not page for one who cannot. The call also relays
the caller's team ids (`X-On-Behalf-Of-Teams`) and, for a tenant admin (`collections:admin`),
`X-On-Behalf-Of-Admin`, both taken from the search request's own authorizer context. The
authorizer surfaces them for `search-service` only (see [strategies](../auth/strategies.md)), and
adds `collections:admin` only because the `search-service` ceiling holds it, so a collection the
caller reaches through a team grant, team ownership or the tenant-admin role reads as readable.

### Filters

`filters` accepts only the keys `values`, `ranges`, `presence`, `entities` and `collectionId`. Another key is a
400 that names the allowed keys.

- `values` maps a field id to a list of values. Values of one field are alternatives (`OR`);
  different fields combine with `AND`. Non-string values (booleans, numbers) are accepted and match
  as sent.
- `ranges` maps a field id to `{gte, lte}`. Empty bounds are dropped.
- `presence` maps a field id to `exists` or `missing`. Any other mode is a 400.
- `entities` is described in [Entity filter](#entity-filter).
- `collectionId` is described in [Collection filter](#collection-filter).

A selection on a field the profile does not expose as a facet is ignored and recorded as
`fieldNotExposedByProfile`. A field the profile exposes but a lane's projection does not bind for
filtering compiles to `match_none` on that lane, so the lane contributes nothing instead of
returning unfiltered rows, and the plan records `projectionBindingMissing` with the channel id.
Profile-owned scope filters whose field is unbound are dropped and recorded as
`scopeFilterUnbound`.

Every request also applies the system filters of [retrieval](retrieval.md): the tenant, the
profile's document kinds and, unless `includeDeleted` is set, the lifecycle exclusions.

### Paging

- Relevance: the cursor carries an offset into the materialized ordering. A malformed, negative or
  undecodable cursor is read as offset 0. `nextCursor` is `null` when the ordering is exhausted.
- Lane merge: the cursor carries one position per channel. A channel resumes after the last row
  taken from it, and a channel that contributed nothing keeps its incoming position. Switching sort
  between pages restarts from the first page, because a cursor of the other regime carries no
  position for the lane.
- The plan's `pagination` entry reports the `regime` (`materialized` or `composite`), `cacheHit`,
  `boundedAt` (the fusion depth, or `null`) and the `offset`.
- Paging to the end of an ordering that filled the fusion depth records a
  `resultsBoundedByFusionDepth` degradation. The counts still report the true totals.

### Narrowing the response

`types` and `fields` only narrow.

- `types` takes `asset`, `segment` and `entity`; the plurals and `moment` and `moments` are accepted
  as aliases. The request intersects the types with the kinds the profile's channels read. A type
  the profile does not search, an unknown type, or more than 8 entries is a 400. A channel whose
  projection holds no requested kind is not dispatched, and the plan reports it with the skip
  reason `typeNotRequested`. The requested types are part of the result-set key.
- `fields` takes at most 64 entries of at most 256 characters. A name is matched as sent and then in
  `snake_case`, and a dotted path reaches into an object field. The first segment must be a field
  of a searched projection; otherwise the request is a 400. Identity and ranking fields always
  come back: `document_kind`, `doc_id`, `asset_id`, `segment_id`, `entity_id`, `namespace`,
  `start_ms`, `end_ms`, `merged`, `contributors`, `contributing_namespaces`, `owning_asset`,
  `score`, `matched_by`, `matchedBy`, `highlight` and `semanticMoment`. Projection happens after
  retrieval and on both paging regimes; it shrinks the response, not the OpenSearch read.

### Entity filter

`filters.entities` is `{ids, typeIds}`. Both lists are optional. Each holds non-empty strings of at
most 128 characters; `ids` holds at most 32 entries and `typeIds` at most 16. When the profile
names `entities.scopeTypes`, every `typeIds` entry must be one of them. The filter is sorted and
de-duplicated.

The profile decides what the filter does. With `entities.assetCombination` set to `and`, the ids
and type ids narrow every media channel (asset, segment and vector lanes) on the entity fields
that `entities.linkDepth` selects: `asset.entities` and `asset.entityTypes` for `related`,
`asset.entitiesDirect` and `asset.entityTypesDirect` for `direct`. With `none`, media channels are
not narrowed. The entity channel is never narrowed by this filter. The plan reports the filter, the
combination, the depth and the channels it narrowed under `entityFilter`.

### Response

| Member | Content |
|---|---|
| `items` | Documents in order. Each carries its `score`, `matchedBy` (the channel ids that retrieved it), merge overlay fields and, for a moment, the owning asset's card facts under `owning_asset`. |
| `pagination` | `nextCursor`, `hasMore` and `pageSize`. |
| `merge` | Whether moment merging applied, with its settings, moment count, contributor count and `rowsRemoved`. |
| `counts` | `byDocumentKind`, `assetsByChannel`, `segments` and `matchedDocuments`. |
| `facets` | One entry per facet, in the profile's order, each with a label. |
| `searchPlan` | The plan described below. |

A row whose document cannot be fetched is omitted and the plan records `rowNoLongerAvailable`.

### Counts and facets

Each projection holds one kind, so per-kind counts and `matchedDocuments` add across channels. A
distinct-asset count does not add, so the response reports it per channel in `assetsByChannel`.

A multiselect facet lists at most 50 buckets per channel. Each bucket has a `value`, a `count` of
distinct assets and a `documentCount`. When two channels aggregate the same field, `documentCount`
sums, `count` takes the larger of the two and the bucket sets `assetCountIsLowerBound`. A range
facet reports `min` and `max`. A boolean field's buckets are offered as the strings `true` and
`false`. The counts are computed on the filtered set, so they never include documents the system
filters exclude.

### Search plan

The plan states, for every response: the profile id, revision and status; the search mode; whether
semantic retrieval was requested and applied; the original and parsed text; the applied filters
with their source (system, profile or user) and whether the reader can edit or remove each; the
degradations; the projection and revision of the lead channel; one entry per declared channel
(`channelId`, `index`, `state`, `searched`, `reason`, `detail`, `documents`, `total`); the fusion,
diversity and rerank stages; the pagination regime; and `partial`. Vector channel entries carry a
`label` with the route's display name when the Indexes service supplies it. The plan also carries:

- `timings`: `totalMs`, `phasesMs` (profile, lexical, vector, queryEmbed, routerWait, materialize,
  resultSetSave, hydrate), `lanesMs` per vector lane and `queryVectorSource` (`memory`, `table` or
  `model`);
- `entityFilter` when an entity filter was sent;
- `fieldOrder` after a field order over a fused set;
- `channelRanks` and `fusedKeys` only when `SEARCH_PLAN_CHANNEL_RANKS` is `true`.

`partial` is `true` when any declared channel did not return a result set, including a channel the
request chose not to run. A degradation with `userVisible: false` is for operators; the reader is
not told that part of the search was optional.

### Capabilities

`GET /search/capabilities` resolves the profile the same way as a search (the `profileId` query
parameter names a candidate) and reports only what resolves: the profile id, revision, status and
name; the search mode; the scope policy and the scopes available; the entity settings; whether the
semantic toggle is offered, its default and whether semantic retrieval is executable; the syntax
policy; the targets; the searchable, facet, sort, inline command and suggestion fields; the
degradations; and the provider's availability, active provider and the provider channels the profile
declares. It does not fail when the provider read fails.

`GET /search/profiles` lists the profiles the caller may select. An unauthorized profile is absent,
not disabled. Each item carries `profileId`, `name`, `description`, `icon`, `status`,
`isTenantDefault` and `degraded`.

### Suggestions

`POST /search/suggestions` takes a `prefix`, an optional `profileId`, an optional `limit` (1 to 50,
default 20) and an optional `fieldId`.

- With `fieldId`, the route returns values of that field. The field must be one of the profile's
  suggestion fields or a non-range facet; otherwise the request is a 400. A field with no binding
  returns an empty list and a `fieldNotProvisioned` degradation.
- Without `fieldId`, one aggregation request returns values for every suggestion field, grouped
  by field with labels.

Values come from a `terms` aggregation on the physical field, filtered by tenant, with a
case-insensitive prefix pattern. Suggestions carry no counts.

### Telemetry

`POST /search/telemetry` records one impression or click. It always answers 202 with
`{recorded: true}` or `{recorded: false}`, and it does not resolve a profile.

- The tenant and user come from the request context. The event identifier, `occurred_at` and
  `ingested_at` come from the server.
- The body names a `kind` (`impression` or `click`) and an `impressionId`, which the client supplies.
  A body with another kind or no impression id is dropped.
- An impression keeps at most 100 rows, listed in its `rows` member. Each row needs a `docId` and an integer `position`, and
  may name a `documentKind`. It also takes `matchedDocuments`, and `scope`, `scopeSource` and
  `transitionOrigin` from closed vocabularies (scope `assets`, `entities` or `all`; source `query`,
  `url`, `profile` or `unavailable`; origin `new`, `edit`, `refine`, `replay` or `profile-change`),
  and `railRowsRemoved`.
- A click needs a `docId` and an integer `position`.
- Both kinds take `query` (cut to 256 characters), `searchSessionId`, `querySequence` and
  `previousQuery` (cut to 256 characters), and a summary of the `searchPlan`: profile and
  revision, search mode, semantic requested and applied, sort, pagination regime, channels,
  fusion strategy, routing mode, weight source, channel weights, router outcome, skip reason and
  latency, rerank applied, suppressed rows, sorted degradation kinds and filtered field ids.
- The summary reads `status` on each channel entry (`skipped` or `failed` marks a skip) and
  `suppressed` on the diversity entry. The search plan emits `state` on channel entries and
  `rowsSuppressed` on the diversity entry, so a plan forwarded unchanged lists every channel as
  dispatched and carries no `diversity_suppressed`.
- The event is indexed into the `search-telemetry-write` alias without a refresh. A failed write
  returns `recorded: false`.

### Clients

The web client sends the scope of each result rail as `types`: the asset rail sends `asset` and
`segment`, and the entity rail sends `entity`. The client compiles `#` tokens in the query to the
entity rail and `@` entity tokens to `filters.entities`. These are conventions of the web
application; the server sees only `types` and `filters`.

| Query | Side | Meaning |
|---|---|---|
| `#topic` | Entities | All entities of type `topic`. |
| `#topic politics` | Entities | Topics, ranked by the text. |
| `#topic:Politics` | Entities | That topic entity. |
| `@topic` | Media | Media linked to any topic (`filters.entities.typeIds`). |
| `@topic politics` | Media | The same, with the text searched in the media. |
| `@topic:Politics` | Media | Media linked to that topic (`filters.entities.ids`). |
| `@format:mp4 sunset` | Media | A facet filter on the field `format`. |

A token that does not resolve stays in the query as literal text.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `POST /search` | `search:read` | Execute one search. |
| `GET /search/capabilities` | `search:read` | Report the resolved profile's executable features. |
| `GET /search/profiles` | `search:read` | List the profiles the caller may select. |
| `POST /search/suggestions` | `search:read` | Suggest values for suggestion fields. |
| `POST /search/telemetry` | `search:read` | Record an impression or a click. |

See [API](api.md) for the generated route reference.

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `VALIDATION_ERROR` | A member has the wrong type or range (`pageSize`, `limit`, `sort`, `order`, `filters`, `types`, `fields`, `filters.presence`), `filters` carries an unknown key, `fieldId` is not suggestible, or a sort field the profile offers is unbound (`sortFieldNotBound`). |
| 403 | `FORBIDDEN` | OpenSearch denied the search, suggestion or fetch under its field-level access rules. |
| 409 | `PROFILE_REVISION_CHANGED` | `profileRevision` differs from the resolved profile's revision. The detail carries the current revision. |
| 503 | `PROFILE_UNAVAILABLE` | No selectable, executable profile resolves for the request. |
| 503 | `SEARCH_UNAVAILABLE` | No retrieval lane produced a result set. The details list each channel's state and reason. The response is never an empty page. |

## Limits

| Limit | Value |
|---|---|
| `pageSize` | 1 to 100, default 24 |
| Suggestion `limit` | 1 to 50, default 20 |
| `types` | At most 8 entries |
| `fields` | At most 64 entries, each at most 256 characters |
| `filters.entities` | At most 32 ids and 16 type ids, each at most 128 characters |
| Facet buckets | At most 50 per channel and field |
| Telemetry impression rows | At most 100 |
| Telemetry `query` and `previousQuery` | 256 characters |

## Related

- [Retrieval](retrieval.md)
- [Ranking](ranking.md)
- [Profiles](profiles.md)
- [API](api.md)
- [Overview](overview.md)

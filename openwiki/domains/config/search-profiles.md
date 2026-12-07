---
type: Domain Topic
title: Config search profiles
description: How tenants author search profiles in Config, the profile model, its lifecycle and routes, the field catalog, and the binding projection that the publish gate reads.
status: draft
owners:
- media-platform
sources:
- id: config-search-profile-model
  title: backend/src/config/domain/search_profile.py
  resource: ../../../backend/src/config/domain/search_profile.py
- id: config-search-profile-routes
  title: backend/src/config/api/routes/search_profiles.py
  resource: ../../../backend/src/config/api/routes/search_profiles.py
- id: config-search-profile-repository
  title: backend/src/config/infra/search_profile_repository.py
  resource: ../../../backend/src/config/infra/search_profile_repository.py
- id: config-search-binding
  title: backend/src/config/domain/search_binding.py
  resource: ../../../backend/src/config/domain/search_binding.py
- id: config-schema-gateway
  title: backend/src/config/infra/schema_gateway.py
  resource: ../../../backend/src/config/infra/schema_gateway.py
- id: config-indexes-gateway
  title: backend/src/config/infra/indexes_gateway.py
  resource: ../../../backend/src/config/infra/indexes_gateway.py
- id: config-project-binding-revision
  title: backend/src/config/workers/project_binding_revision/handler.py
  resource: ../../../backend/src/config/workers/project_binding_revision/handler.py
- id: config-service-stack
  title: infra/stacks/config_service_stack.py
  resource: ../../../infra/stacks/config_service_stack.py
- id: projection-revision-activated-schema
  title: contracts/events/projection-revision-activated.schema.json
  resource: ../../../contracts/events/projection-revision-activated.schema.json
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Config search profiles

## Overview

A **search profile** is a tenant's search experience: which kinds of document a search covers,
which indexes it reads, which fields it searches, facets and sorts, how channel results are
fused, and how rows are limited per asset. The Config service owns the authoritative profile
record and its lifecycle. The Search service keeps its own read model and builds it from the
profile events that Config publishes, so a search never calls Config; see
[search](../search/overview.md).

A profile binds **logical schema fields**, never physical index fields. The Schema service
declares which fields may take part in each operation; a profile may narrow that declaration and
never widen it. A profile grants no data access. Tenant isolation and lifecycle filters come from
the request context at query time, and `selectionPermission` controls only who may choose the
profile.

The publish gate that decides a profile's status is described in
[search profile validation](search-profile-validation.md).

## Rules and behaviour

### The profile

| Block | Content |
|---|---|
| `display`, `availability` | Name (required), description, icon, whether users may select the profile and make it their default, and the permission needed to select it. |
| `targets` | The document kinds searched: `assets`, `segments` or `entities`. Default `assets`. |
| `channels` | One per index the profile reads. A channel has an id (default: its projection), a `projection` (`asset-search`, `segment-search` or `entity-search`), a `kind` and a `retrieveDepth` (default 100). |
| `retrievalPolicy` | `retrievalMode`, `showSemanticToggle`, `semanticDefault` and the keyword `syntax` policy. |
| `momentMerge` | Whether segments that describe one instant merge into one row, with span, adjacency and clip limits and `semanticGranularity`. |
| `fusion`, `rerank`, `diversity` | How channel results combine, the optional rerank stage, and `maxRowsPerAsset` (default 3). |
| `entities`, `scope`, `scopeFilters` | How entity selections filter media, which result kinds a search opens on, and fixed filters the user cannot remove. |
| `facets`, `sorts`, `inlineCommands`, `rankingRules`, `suggestFieldIds` | The controls and boosts built on bound fields. |

The three channel kinds differ in what they read.

| Kind | Reads | Needs |
|---|---|---|
| `lexical` | The projection's own text, ranked by BM25F with phrase matching. | `keywordFields`, each a field id with `boost`, `highlight` and `required`. |
| `vector` | An embedding index, by nearest neighbour. | `routeAlias` or `indexId`. |
| `provider` | The tenant's search provider. | `providerId`. |

An empty `namespaces` list on a channel means every bound namespace. The profile's search mode is
never stored. It derives from the channels: `keyword` for no semantic channel, `embedding` for no
lexical channel, otherwise `hybrid`. A request that sets `searchMode` or
`retrievalPolicy.keyword.fieldBindings` is rejected, because both derive from the channels.

Fusion has two strategies, `rrf` (default, with `rrfK` 60) and `convex_combination`. Only `rrf`
can be published: `convex_combination` is accepted when authored, and the publish gate blocks it
with `fusionStrategyNotExecutable`. See
[search profile validation](search-profile-validation.md). Fusion
`depth` defaults to 300, `routingMode` to `replace`, and `channelWeights` multiply a channel's
reciprocal-rank contribution. `retrievalMode` is `channels` (default, every channel contributes)
or `provider` (the provider channel alone produces relevance). Rerank is off by default, with
`depth` 100 and `timeoutMs` 2,000. `scope.defaultScope` is `assets`, `entities` or `all`
(default), and `entities.assetCombination` and `entities.linkDepth` control how an entity filter
narrows media.

### Editing

- `POST /config/settings/search/profiles` creates a profile in `draft` at revision 1. The id is
  the request's `profileId` or `sp-` and twelve hex digits. Creation fails with `409` when the id
  exists.
- `PUT /config/settings/search/profiles/{profileId}` replaces the profile, raises the revision by
  one and returns it to `draft`. It is conditional on the stored revision, so an edit built from
  a stale read returns `409`. An archived profile cannot be edited.
- A `PUT` that omits `channels`, `fusion`, `rerank`, `entities`, `scope`, `scopeFilters`,
  `retrievalPolicy.retrievalMode`, `showSemanticToggle`, `semanticDefault` or
  `diversity.maxRowsPerAsset` keeps the stored value. An explicit empty `channels` list clears
  the channels. Every other block that the body omits takes its default.
- The service rejects at the edge an unknown channel kind, a channel with no projection, a
  duplicate channel id, a vector channel with neither `routeAlias` nor `indexId`, a provider
  channel with no `providerId`, a non-boolean flag, a non-numeric or non-finite number, a syntax
  operator other than `and` and `or`, `maxTerms` or `maxOrGroups` outside 1 to 1,024, and a facet
  label longer than 80 characters.
- `DELETE` removes the profile and publishes `SearchProfileDeleted`. It returns `204`. The tenant
  default cannot be deleted.

### Publishing and the default

- `POST …/{profileId}/validate` runs the publish gate and changes nothing. It returns
  `wouldPublishAs`, the bound projections, the degradations and `boundFieldCount`.
- `POST …/{profileId}/publish` runs the gate, stores the resulting status and degradations, and
  publishes `SearchProfilePublished`, `SearchProfileDegraded` or `SearchProfileBlocked` to match.
  The event carries the whole profile. The response adds `published`, which is `false` for a
  blocked profile. The route does not check the profile's current status, so it also publishes an
  archived profile again.
- `POST …/{profileId}/archive` sets `archived` and publishes `SearchProfileArchived`. The tenant
  default cannot be archived.
- `PUT /config/settings/search/default-profile` takes `profileId`, requires a `published` or
  `published_degraded` profile, stores a pointer row and publishes `SearchDefaultProfileChanged`.
  `GET` returns the current `profileId`, which is `null` when none is set.
- `GET /config/settings/search/profiles` lists every profile of the tenant, sorted by id, with
  `isTenantDefault`. It accepts a `status` filter and is not paginated.
- `GET …/{profileId}/dependencies` reports, for each keyword, facet, sort and suggest field, whether
  a binding serves it, the physical field and the projection.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> draft : create
    draft --> published : publish, all bindings intact
    draft --> published_degraded : publish, optional binding missing
    draft --> blocked : publish, required binding missing
    published --> draft : edit
    published_degraded --> draft : edit
    blocked --> draft : edit
    published --> archived : archive
    published_degraded --> archived : archive
    blocked --> archived : archive
    draft --> archived : archive
    archived --> published : publish
    archived --> published_degraded : publish
    archived --> blocked : publish
```

The diagram shows the statuses a profile takes and the action that moves it. `published` and
`published_degraded` are the executable statuses. The enumeration also holds `validating`, which
no route writes.

## Interfaces

### Field catalog

`GET /config/settings/search/fields` returns every field an author may bind. It merges the
fields that the tenant's activated binding projections serve with the fields that Schema
declares, so a field declared but not yet bound appears with `bound: false`. Each entry carries
the field id, its projection, display name, mapping type, the operations it serves, and the
declared ceiling for keyword, facet, sort, suggest and filter use. A field is eligible for an
operation only when Schema declares it and the projection serves it. `search` filters the list by
case-insensitive text in the field id or display name. The response has `schemaAvailable: false`
when Schema did not answer, in which case the list holds the bound fields only.

`GET /config/settings/search/vector-indexes` lists the tenant's active vector indexes for the
channel picker, reading at most five pages of 100 from the Indexes service. It returns `503`
`VECTOR_INDEXES_UNAVAILABLE` when that service cannot be read.

### Permissions

| Routes | Permission |
|---|---|
| `GET` routes, including `validate` | `search:read` |
| `POST` create, `PUT`, `DELETE`, `publish`, `archive` and the default-profile `PUT` | `search:update` |

### Binding projection

Config keeps its own copy of each tenant's activated bindings, which the field catalog and the
publish gate read. The worker `project_binding_revision` receives `ProjectionRevisionActivated`
from the event bus through the queue `config-binding-projection` (batches of 10, partial batch
failure, 360-second visibility timeout), as described by
`contracts/events/projection-revision-activated.schema.json`. It writes one row per projection
and revision, `BINDINGPROJECTION#{projection}#{revision}`, with the revision zero-padded to six
digits, and the gate reads the highest revision. It drops an operation it does not know, ignores
an event that lacks the tenant, projection or revision, and keeps the previous revision when an
event carries no usable binding. Each row holds the whole binding set, so a replay is safe.

The field catalog calls Schema with signed requests (`GET` on `/v1/schemas/blocks` and the
compiled artifact of each block), with a 5-second timeout and a 300-second cache of the compiled
schemas and of the schema list. The Config API function holds `execute-api:Invoke` on those routes and the vector index
list only.

## Errors

| Status | Condition |
|---|---|
| 400 | A body that fails the edge checks above, or `profileId` missing from the default-profile request. |
| 404 | The profile does not exist. |
| 409 | An archived profile edited, a stale revision, a duplicate profile id, or the tenant default deleted, archived or replaced by a profile that is not executable. |
| 500 | A facet or a sort with no `fieldId`, or an inline command with no `commandId` (unhandled `KeyError`). |
| 503 | `VECTOR_INDEXES_UNAVAILABLE`. |

A facet or a sort with no `fieldId`, and an inline command with no `commandId`, raise an
unhandled `KeyError` in the request parser instead of a validation error. A keyword field with no
`fieldId` is skipped without an error. Creating a profile returns `201` with the profile.

## Limits

| Limit | Value |
|---|---|
| Facet label | 80 characters. |
| `maxTerms`, `maxOrGroups` | 1 to 1,024. |
| Channel `retrieveDepth` default | 100. |
| Fusion `depth` default and ceiling | 300 and 1,000. |
| Rows per asset default | 3. |
| Clips per asset default and ceiling | 15 and 100. |
| Moment span default and ceiling | 30 and 600 seconds. |

## Related

- [Overview](overview.md)
- [Search profile validation](search-profile-validation.md)
- [Events](events.md)
- [Search](../search/overview.md)
- [Schema](../schema/overview.md)
- [Indexes](../indexes/overview.md)

---
type: Domain Topic
title: Search profiles
description: How Search holds search profiles as a read model built from Config events, resolves and validates them at query time, and seeds the system default profile.
status: draft
owners:
- media-platform
sources:
- id: search-profile
  title: backend/src/search/domain/profile.py
  resource: ../../../backend/src/search/domain/profile.py
- id: search-profile-store
  title: backend/src/search/infra/profile_store.py
  resource: ../../../backend/src/search/infra/profile_store.py
- id: search-profile-projector
  title: backend/src/search/workers/project_search_profiles/handler.py
  resource: ../../../backend/src/search/workers/project_search_profiles/handler.py
- id: search-list-profiles
  title: backend/src/search/api/routes/list_profiles.py
  resource: ../../../backend/src/search/api/routes/list_profiles.py
- id: config-search-profile
  title: backend/src/config/domain/search_profile.py
  resource: ../../../backend/src/config/domain/search_profile.py
- id: seed-search-profile
  title: infra/custom_resources/seed_search_profile/handler.py
  resource: ../../../infra/custom_resources/seed_search_profile/handler.py
- id: search-stack
  title: infra/stacks/search_service_stack.py
  resource: ../../../infra/stacks/search_service_stack.py
- id: search-constants
  title: infra/constants/_services/search.py
  resource: ../../../infra/constants/_services/search.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Search profiles

## Overview

A search profile defines one search experience for a tenant. Config authors, validates and
publishes profiles. Search executes them from its own copy, the `SEARCHPROFILE#` rows of the
`search-config` table, so the query path never calls Config. A Config event moves each change into
that copy. The query path then resolves one profile per request and checks it against the active
field bindings.

## Rules and behaviour

### What a profile declares

| Group | Settings |
|---|---|
| Display and availability | `name`, `description`, `icon`, `allowUserSelection`, `selectionPermission`, `allowUserDefault` |
| Targets | The document kinds searched: `assets`, `segments`, `entities`. Default `assets`. |
| Channels | The retrieval lanes: kind, projection, keyword fields with boost, highlight and required flags, namespaces, `retrieveDepth`, vector and provider addressing, and an optional syntax override. |
| Retrieval policy | `retrievalMode` (`channels` or `provider`), `semanticDefault`, `showSemanticToggle`, the keyword syntax policy |
| Moment merge | `enabled`, `maxSpanSeconds`, `adjacencyScoreEpsilon`, `adjacencyGapSeconds`, `semanticGranularity`, `maxClipsPerAsset` |
| Fusion | `strategy`, `rrfK`, `normalization`, `combination`, `channelWeights`, `depth`, `routingMode` |
| Rerank | `enabled`, `modelRef`, `depth`, `timeoutMs` |
| Diversity | `maxRowsPerAsset` |
| Scope and entities | `scope.defaultScope`, `scope.userSelectable`, `entities.scopeTypes`, `entities.assetCombination`, `entities.linkDepth` |
| Controls | Scope filters, facets, sorts, inline commands, ranking rules, suggestion field ids |

Status is one of `draft`, `validating`, `published`, `published_degraded`, `blocked` and `archived`.
Only `published` and `published_degraded` profiles execute.

The search mode is derived from the channels and is not stored: `keyword` with only lexical
channels, `embedding` with only vector or provider channels, `hybrid` with both. The semantic
toggle is offered only in a semantic mode, and only when the profile shows it.

**Syntax policy.** A profile and each channel can carry a syntax policy.

| Setting | Default |
|---|---|
| `implicitOperator` | `and` |
| `commaOperator` | `or`, fixed |
| `allowQuotedPhrases` | `true` |
| `allowExplicitOperators`, `allowedExplicitOperators` | `true`, `and` and `or` |
| `allowNegation` | `false` |
| `allowParentheses` | `false` |
| `minimumShouldMatch` | none |
| `maxTerms` | 20 |
| `maxOrGroups` | 8 |
| `prefixLastTerm` | `false` |

**Scope and entities.** `scope.defaultScope` is `all` (the default), `assets` or `entities`, and
`scope.userSelectable` defaults to `true`. The scopes a profile can serve come from its channels:
`all` always, `assets` when any channel reads a projection other than `entity`, and
`entities` when a channel reads `entity`. `entities.assetCombination` is `and` (default) or
`none`, and `entities.linkDepth` is `related` (default) or `direct`. These settings control the
[entity filter](query.md).

### Projection from Config events

The profile projector (`project_search_profiles`) consumes the six profile lifecycle events of
Config through the `search-profiles` queue (batch size 10, partial batch failures reported).

| Event | Effect |
|---|---|
| `SearchProfilePublished`, `SearchProfileDegraded`, `SearchProfileBlocked`, `SearchProfileArchived` | Rebuild the profile from the event's embedded wire payload and upsert it. |
| `SearchDefaultProfileChanged` | Write the `SEARCHPROFILE#DEFAULT` pointer row with the profile id. |
| `SearchProfileDeleted` | Delete the profile row. |

An event without `tenant_id` or `profile_id` is skipped. Any other detail type is ignored.

The upsert writes the profile only when the row is absent or its stored `revision` is at most the
incoming one. A lower revision is dropped as stale, and a redelivery of the same revision converges.
The condition is part of the write, so concurrent deliveries cannot move a profile backwards.

Blocked and archived profiles are projected too. A profile that exists but cannot run lets profile
resolution fall through to the tenant default, instead of treating the profile as absent.

The wire parser reads defensively, so a profile can always be projected:

- an unknown fusion enum falls back to its default, and `routingMode` defaults to `replace`;
- a missing or unreadable rerank block means rerank is disabled;
- an unknown `retrievalMode` means `channels`, and an unknown `semanticGranularity` means `segment`;
- an unknown channel `kind` reads as lexical, and a channel with no `projection` is dropped;
- a channel weight that is not a number is dropped;
- a degradation of an unknown kind is dropped, and the legacy kind `fieldUnavailable` maps to
  `fieldNotProvisioned`;
- a missing `diversity.maxRowsPerAsset` means 3, and the merge settings default as in
  [retrieval](retrieval.md);
- the search mode is not read, because it is derived from the channels.

### Resolution

For each request the route lists the tenant's profiles and keeps those a caller can select: the
status executes, `allowUserSelection` is true, and the caller holds the profile's
`selectionPermission` when it has one. It then resolves one profile: the requested id, the
last-used id, the user default id and the tenant default id, in that order, each only if it is in
the selectable list. A requested id that is not served records `requestedProfileUnavailable`.
`GET /search/profiles` returns the same list.

### Executable view

Resolution loads the latest binding projection of every projection the profile's channels read,
then validates the profile against those bindings. The executable view drops what no binding
serves, and each drop is a named degradation:

- keyword fields of a channel, per channel;
- facets, sorts and suggestion fields;
- ranking rules;
- scope filters, which are removed rather than left to widen the profile silently;
- inline commands with no remaining field (`allCommandFieldsUnavailable`).

A channel whose keyword fields were all dropped stays declared, so the plan reports it. The
semantic toggle is forced off when the profile has no semantic half. Fusion, rerank, diversity and
syntax are carried through unchanged.

### Validation rules

Config runs the publish gate and Search holds the same rules in `domain/profile.py`, which it
applies when it builds the executable view. A rule either blocks the profile or degrades it.

| Check | Reason | Result |
|---|---|---|
| A required binding is unavailable | `projectionBindingMissing` | Blocks |
| The schema does not declare a field eligible for the feature that binds it | `capabilityNotDeclared` | Blocks when the binding is required, otherwise degrades |
| An optional binding is unavailable | `projectionBindingMissing` | Degrades |
| A keyword field is not analyzed text | `keywordFieldNotAnalyzed` | Blocks |
| Fields times `maxTerms` exceed 1,024 clauses | `clauseBudgetExceeded` | Blocks |
| A keyword weight is below 1.0 | `keywordWeightBelowMinimum` | Blocks. At query time a stored weight below 1.0 is raised to 1.0 and recorded. |
| A lexical channel has no usable keyword field | `noUsableKeywordField` | Degrades, and blocks when every lexical channel is in that state |
| A target names no document kind | `unknownProfileTarget` | Degrades |
| No target resolves to a document kind | `noTargetableDocumentKind` | Blocks |
| A moment-merge value is not finite, a span is not above 0 or exceeds 600, an epsilon is below 0 or above 0.5, or a gap is below 0 or above 5 | `momentMergeSettingNotFinite`, `momentSpanNotPositive`, `momentSpanExceedsCeiling`, `momentAdjacencyEpsilonNegative`, `momentAdjacencyEpsilonExceedsCeiling`, `momentAdjacencyGapNegative`, `momentAdjacencyGapExceedsCeiling` | Blocks |
| `maxClipsPerAsset` is below 1 or above 100 | `maxClipsPerAssetNotPositive`, `maxClipsPerAssetExceedsCeiling` | Blocks |
| The fusion strategy is `convex_combination` | `fusionStrategyNotExecutable` | Blocks |
| `rrfK` is not above 0 | `rrfKNotPositive` | Blocks |
| The fusion depth is below 1 or above 1,000 | `fusionDepthNotPositive`, `fusionDepthExceedsCeiling` | Blocks |
| A channel weight names an undeclared channel | `channelWeightUnknownChannel` | Blocks |
| `maxRowsPerAsset` is below 1 | `maxRowsPerAssetNotPositive` | Blocks |
| Rerank is enabled with no `modelRef`, a depth or timeout not above 0, or a depth above the fusion depth | `rerankModelNotSet`, `rerankDepthNotPositive`, `rerankTimeoutNotPositive`, `rerankDepthExceedsFusionDepth` | Blocks |
| `scope.defaultScope` is not served by any channel | `defaultScopeUnavailable` | Blocks |
| An embedding-only profile has no executable vector or provider channel | `embeddingRetrievalUnavailable` | Blocks |
| A hybrid profile has no executable vector or provider channel | `semanticHalfUnavailable` | Degrades |
| The semantic toggle is shown without a semantic mode | `semanticToggleWithoutSemanticMode` | Degrades |

A vector channel is executable when it names a route alias, a model id and dimensions. A provider
channel is executable when it names a provider id. A profile with any blocking result is `blocked`,
one with only degradations is `published_degraded`, and one with neither is `published`.

### Degradation kinds

| Kind | Meaning |
|---|---|
| `fieldNotEnabled` | The profile does not enable the field for the operation. The remedy is a profile edit. |
| `fieldNotProvisioned` | The field is enabled but no projection binding serves it. The remedy is a binding. |
| `commandUnavailable` | An inline command lost its fields. |
| `strategyUnavailable` | A requested strategy could not run. |
| `termsTruncated` | The query exceeded the term or group limit. |
| `profileSubstituted` | A profile other than the requested one served the request. |
| `targetUnavailable` | A document kind or row was not available. |
| `channelUnavailable` | A channel did not contribute. Query path only. |
| `rerankUnavailable` | The rerank stage did not run. Query path only. |

### The system default profile

A custom resource seeds the profile `system-content-search` and the field bindings it needs for the
`default` tenant when the stack is created and whenever its seed revision changes. A `TenantCreated` event runs the same seed for each new tenant
through the `search-profile-tenant-seed` function, with up to 8 retries. Without a published profile,
`POST /search` answers 503 `PROFILE_UNAVAILABLE`.

The seed writes both the `search-config` table and the Config table, because the Config publish
gate validates a profile against bindings it must read from its own store. Every write is
conditional: a binding projection is refreshed only while its manifest hash starts with `seed:`,
the profile only while its revision is still 1, and the default pointer only while it names a seeded profile. A re-run
never overwrites an edit. The seed also retires two legacy profiles when unedited.

The seeded profile is named `Search` and has these properties:

| Setting | Value |
|---|---|
| Targets | `assets`, `segments`, `entities` |
| Lexical channels | One per projection that has seeded keyword fields: `asset`, `segment`, `entity`. The entity channel uses an implicit `or` and prefix matching on the last term. |
| Vector channels | `video-visual`, `video-audio` and `video-text` over the asset projection, with route aliases `video-visual-segment`, `video-audio-segment` and `video-text-segment`, a retrieve depth of 50, a 512-dimension embedding, and the representation ids `visual`, `audio` and `text` |
| Fusion | `rrf`, `rrfK` 60, depth 300, no channel weights |
| Rerank | Disabled, depth 100, timeout 2,000 ms |
| Rows per asset | 3 |
| Moment merge | Enabled, span 30 s, adjacency epsilon 0.05, gap 0.25 s, granularity `segment`, 15 clips per asset |
| Scope | Default `all`, user selectable |
| Entities | No scope types, `assetCombination` `and`, `linkDepth` `related` |
| Semantic toggle | Shown, default off |
| Provenance fields | `asset.generatedByModel`, `asset.generatedByProvider` and `asset.origin` bound as filter and facet fields, multiselect. See [provenance](../../concepts/provenance.md). |

The seed does not declare a provider channel.

## Interfaces

| Interface | Use |
|---|---|
| `GET /search/profiles` | List the profiles the caller may select. See [search requests](query.md). |
| `GET /search/capabilities` | Report the resolved profile's executable features. |
| Config events | `SearchProfilePublished`, `SearchProfileDegraded`, `SearchProfileBlocked`, `SearchProfileArchived`, `SearchProfileDeleted`, `SearchDefaultProfileChanged`. See [events](events.md). |
| `TenantCreated` | Seeds the default profile for a new tenant. |

Authoring routes live in [Config](../config/overview.md).

## Errors

| Status | Code | Condition |
|---|---|---|
| 503 | `PROFILE_UNAVAILABLE` | No selectable, executable profile resolves. |
| 409 | `PROFILE_REVISION_CHANGED` | The client's `profileRevision` is not the current revision. |

## Limits

| Limit | Value |
|---|---|
| Profile projection batch | 10 events |
| Retries of the tenant seed | 8 |
| Clause budget per lexical channel | 1,024 |
| Fusion depth | At most 1,000 |
| Moment span | At most 600 s |
| Clips per asset | At most 100 |

## Related

- [Retrieval](retrieval.md)
- [Ranking](ranking.md)
- [Search requests](query.md)
- [Projections](projections.md)
- [Events](events.md)
- [Config](../config/overview.md)
- [Overview](overview.md)

---
type: Domain Topic
title: Config search profile validation
description: The publish gate that turns a search profile and the tenant's activated bindings into a status, each reason it reports, and which reasons block publication.
status: draft
owners:
- media-platform
sources:
- id: config-search-profile-model
  title: backend/src/config/domain/search_profile.py
  resource: ../../../backend/src/config/domain/search_profile.py
- id: config-search-binding
  title: backend/src/config/domain/search_binding.py
  resource: ../../../backend/src/config/domain/search_binding.py
- id: config-search-profile-routes
  title: backend/src/config/api/routes/search_profiles.py
  resource: ../../../backend/src/config/api/routes/search_profiles.py
---

# Config search profile validation

## Overview

The publish gate is the function `validate_profile` in `domain/search_profile.py`. The routes
`POST /config/settings/search/profiles/{profileId}/validate` and `…/publish` call it with the
profile, the tenant's latest activated binding set from every projection (`asset-search`,
`segment-search` and `entity-search`), and a capability table. The gate does no I/O. It returns a
status and a list of degradations.

| Status | Meaning |
|---|---|
| `published` | Every binding resolves and no gate reports anything. |
| `published_degraded` | The profile runs, with the features that the degradations name left out. |
| `blocked` | At least one gate reports a fault that makes some or every query fail. The profile is stored with this status, announced with `SearchProfileBlocked`, and cannot become the tenant default. |

A **degradation** has a `kind`, a `reason`, and, where it applies, a `fieldId`, `channelId` and
`feature`, plus a `detail` sentence and a `userVisible` flag. Every omission is named; the gate
never publishes a profile with an unexplained gap.

| Kind | Meaning |
|---|---|
| `fieldNotEnabled` | The profile's own settings or Schema's declaration rule the field out. |
| `fieldNotProvisioned` | The profile enables the field and no binding serves it. |
| `commandUnavailable` | An inline command has no available field. |
| `strategyUnavailable` | A retrieval, fusion or rerank setting cannot run. |
| `targetUnavailable` | A target, scope or merge setting cannot be served. |
| `profileSubstituted` | A request named a profile that was not available. |
| `termsTruncated` | A query's terms were cut to the profile's limit. |

The capability table comes from the same binding rows. For each bound field, keyword use needs the
`keyword` operation, and facets, sorts, suggestions and inline filters need the matching
operation. When the table is not empty, a field that has no entry fails every feature except a
scope filter, so a field that no projection binds reports `capabilityNotDeclared` and not
`projectionBindingMissing`.

## Rules and behaviour

The gate runs these checks in order. A **block** sets the status to `blocked`; a **degrade** only
adds a degradation.

### Targets, merge and clips

| Reason | Outcome | Condition |
|---|---|---|
| `unknownProfileTarget` | Degrade | A target other than `assets`, `segments` or `entities`. |
| `noTargetableDocumentKind` | Block | No target maps to a document kind. |
| `momentMergeSettingNotFinite` | Block | A merge number is `NaN` or infinite. Checked only when merging is on. |
| `momentSpanNotPositive` | Block | `maxSpanSeconds` is 0 or less. |
| `momentSpanExceedsCeiling` | Block | `maxSpanSeconds` is above 600. |
| `momentAdjacencyEpsilonNegative`, `momentAdjacencyEpsilonExceedsCeiling` | Block | `adjacencyScoreEpsilon` is below 0 or above 0.5. |
| `momentAdjacencyGapNegative`, `momentAdjacencyGapExceedsCeiling` | Block | `adjacencyGapSeconds` is below 0 or above 5. |
| `maxClipsPerAssetNotPositive`, `maxClipsPerAssetExceedsCeiling` | Block | `maxClipsPerAsset` is below 1 or above 100. Checked whether or not merging is on. |

### Retrieval mode and scope

| Reason | Outcome | Condition |
|---|---|---|
| `semanticHalfUnavailable` | Degrade | A hybrid profile has a vector or provider channel that is not executable. |
| `embeddingRetrievalUnavailable` | Block | An embedding-only profile has such a channel. |
| `semanticToggleWithoutSemanticMode` | Degrade | `showSemanticToggle` is on and the channels have no semantic half. |
| `defaultScopeUnavailable` | Block | `scope.defaultScope` needs a channel the profile lacks. `all` is always available; `assets` needs a channel on `asset-search` or `segment-search`; `entities` needs one on `entity-search`. |

A vector channel is executable when it has a `routeAlias`, a `modelId` and `dimensions`. A
provider channel is executable when it has a `providerId`. Every semantic channel must be
executable. A vector channel that pins only an `indexId` is accepted when authored and is not
executable.

### Fusion, rerank and diversity

Every fault in this group is a value in the profile itself, so each blocks.

| Reason | Condition |
|---|---|
| `fusionStrategyNotExecutable` | The strategy is `convex_combination`, which no query path runs. |
| `rrfKNotPositive` | The strategy is `rrf` and `rrfK` is 0 or less. |
| `fusionDepthNotPositive`, `fusionDepthExceedsCeiling` | `depth` is below 1 or above 1,000. |
| `channelWeightUnknownChannel` | `channelWeights` names a channel the profile does not declare. |
| `maxRowsPerAssetNotPositive` | `diversity.maxRowsPerAsset` is below 1. |
| `rerankModelNotSet` | Rerank is enabled with no `modelRef`. |
| `rerankDepthNotPositive`, `rerankDepthExceedsFusionDepth` | Rerank is enabled and its `depth` is below 1 or above the fusion depth. |
| `rerankTimeoutNotPositive` | Rerank is enabled and `timeoutMs` is below 1. |

The gate does not check that the `modelRef` names a model with the `rerank` capability.

### Keyword fields

| Reason | Outcome | Condition |
|---|---|---|
| `keywordWeightBelowMinimum` | Block | A keyword `boost` is below 1.0, which scoring rejects. |
| `keywordFieldNotAnalyzed` | Block | A keyword field of a lexical channel is bound in that channel's projection with a mapping type other than `text`, or with a physical field that ends in `.keyword`. |
| `clauseBudgetExceeded` | Block | One lexical channel's fields times `syntax.maxTerms` exceed 1,024 clauses. |
| `capabilityNotDeclared` | Block if required | Schema's capability for the field does not allow the feature. |
| `projectionBindingMissing` | Block if required | No binding serves the field for the operation. A channel's keyword field is looked up in that channel's own projection; every other field is looked up in any projection. |
| `noUsableKeywordField` | Degrade, or block | A lexical channel has no usable keyword field. The profile blocks when every lexical channel is in this state. |

Facets, sorts and keyword fields block only when marked `required`. Suggestions and inline command
fields never block. A scope filter always counts as required. A ranking rule whose field has no
filter binding adds a `projectionBindingMissing` degradation with feature `ranking` and never
blocks, because a projection change can unbind the field without any edit to the profile. An
inline command in which every field is unavailable is dropped from the executable profile and
reported as `allCommandFieldsUnavailable`.

## Errors

The gate raises no error. Faults come back as degradations in the response of `validate` and
`publish`, and in the stored profile.

## Related

- [Search profiles](search-profiles.md)
- [Overview](overview.md)
- [Search](../search/overview.md)

---
type: Domain Topic
title: Search ranking
description: How Search fuses channel rankings, weights channels with the intent router, caps rows per asset, reranks, orders by a field and caches the resulting ordering.
status: draft
owners:
- media-platform
sources:
- id: search-content-route
  title: backend/src/search/api/routes/content_search.py
  resource: ../../../backend/src/search/api/routes/content_search.py
- id: search-fusion
  title: backend/src/search/domain/fusion.py
  resource: ../../../backend/src/search/domain/fusion.py
- id: search-channel-weighting
  title: backend/src/search/domain/channel_weighting.py
  resource: ../../../backend/src/search/domain/channel_weighting.py
- id: search-modality-mapping
  title: backend/src/search/domain/modality_mapping.py
  resource: ../../../backend/src/search/domain/modality_mapping.py
- id: search-intent-router-gateway
  title: backend/src/search/infra/intent_router_gateway.py
  resource: ../../../backend/src/search/infra/intent_router_gateway.py
- id: search-diversity
  title: backend/src/search/domain/diversity.py
  resource: ../../../backend/src/search/domain/diversity.py
- id: search-rerank
  title: backend/src/search/domain/rerank.py
  resource: ../../../backend/src/search/domain/rerank.py
- id: search-rerank-rendering
  title: backend/src/search/domain/rerank_rendering.py
  resource: ../../../backend/src/search/domain/rerank_rendering.py
- id: search-rerank-gateway
  title: backend/src/search/infra/rerank_gateway.py
  resource: ../../../backend/src/search/infra/rerank_gateway.py
- id: search-field-order
  title: backend/src/search/domain/field_order.py
  resource: ../../../backend/src/search/domain/field_order.py
- id: search-result-set
  title: backend/src/search/domain/result_set.py
  resource: ../../../backend/src/search/domain/result_set.py
- id: search-result-set-store
  title: backend/src/search/infra/result_set_store.py
  resource: ../../../backend/src/search/infra/result_set_store.py
- id: search-profile
  title: backend/src/search/domain/profile.py
  resource: ../../../backend/src/search/domain/profile.py
- id: search-diagnostics
  title: backend/src/search/infra/diagnostics.py
  resource: ../../../backend/src/search/infra/diagnostics.py
- id: search-stack
  title: infra/stacks/search_service_stack.py
  resource: ../../../infra/stacks/search_service_stack.py
---

# Search ranking

## Overview

The relevance regime turns the outcomes of all channels into one ordering. Scores differ in scale
between channels and between indexes, so fusion compares ranks, not scores. The stages run in this
order, and each depends on the one before:

1. Merge moments inside each channel ([retrieval](retrieval.md)).
2. Resolve channel weights, optionally from the intent router.
3. Fuse the channels with weighted reciprocal rank fusion.
4. Cap the rows per asset over the whole ordering.
5. Rerank the head of the ordering with a model, optionally.
6. Order by a requested field, when the request sorts by a field and asked for semantic retrieval.
7. Store the ordering as a result set, and cut the requested page from it.

```mermaid
sequenceDiagram
    participant Client
    participant Route as content_search
    participant Router as intent_router_gateway
    participant OS as OpenSearch
    participant Lanes as vector and provider lanes
    participant Store as result_set_store
    Client->>Route: POST /search
    Route->>Route: resolve profile, compile one body per lexical channel
    Route->>Store: load(key) only when the cursor offset is not zero
    Route->>Router: start route_query on a worker thread, unless skipped
    Route->>OS: one multi-search for the lexical channels
    Route->>Lanes: vector and provider lanes, concurrently
    Route->>Router: await the answer
    Route->>Route: merge moments, map modalities, resolve weights, fuse, cap, rerank
    Route->>Store: save only when a next page exists
    Route-->>Client: items, counts, facets, searchPlan
```

The diagram shows the control flow of the relevance regime on a result-set cache miss.

## Rules and behaviour

### Fusion

The query path always fuses with reciprocal rank fusion. Each row's score is the sum over the
channels that returned it of `weight / (rrfK + rank)`, with 1-based ranks. `rrfK` defaults to 60.
Rows sort by descending score, and ties break by the first channel and rank in which the row
appeared, so the ordering is total and reproducible. The ordering keeps the first `fusion.depth`
rows (300 by default, at most 1,000). A row remembers every channel that returned it as
`matchedBy`.

The profile's fusion settings include a `strategy`, `normalization` and `combination`. The publish
gate in Config refuses a profile whose strategy is `convex_combination` (`fusionStrategyNotExecutable`),
so the query path never executes anything but reciprocal rank fusion. Weights act only as rank-space
multipliers; they never change how many documents a channel retrieves.

### Channel weights

`resolve_channel_weights` produces one weight per fusing channel and records where it came from in
the plan as `weightSource`.

| Situation | Weights | `weightSource` |
|---|---|---|
| No router answer, fewer than two distinct fusing channels, or no usable router weight | The profile's `channelWeights`, 1.0 for a channel it does not name | `profile`, or `even` when the profile has none. `weightSkippedReason` is `singleChannel` or `noUsableWeights` when a router answer was set aside. |
| A router answer, `routingMode` `replace` | The router's weights rescaled so the routed channels average 1.0. A channel the router did not weight keeps its profile weight. | `router` |
| A router answer, `routingMode` `multiply` | Each routed weight multiplied by the profile weight, then rescaled to average 1.0 | `router×profile` |

A router weight that is negative, not finite, a boolean or not a number is dropped with a
`channelWeightNotUsable` degradation. A weight for a channel that does not fuse is dropped with
`channelWeightUnknownChannel`. A set whose weights all drop, or sum to 0, counts as unusable. The
resolver applies no floor.

### Intent router

The intent router is a runtime model that returns weights over four modalities: `visual`, `audio`,
`transcription` and `metadata`. It does not know profiles or channels. The service maps the
modality weights onto the channels that actually fuse.

**When the query path consults it.** The route decides before retrieval and records the decision as
`fusion.routerOutcome`. The first matching reason, in this order, records `skipped`:

| Reason | Condition |
|---|---|
| `providerExclusive` | The profile takes relevance from its provider only. |
| `profileRoutingOff` | The profile's `fusion.routingMode` is `off`. |
| `singleChannel` | Fewer than two channels can fuse: dispatched lexical channels, plus vector and provider channels when semantic retrieval is requested. |
| `deploymentDisabled` | `SEARCH_INTENT_ROUTER_ENABLED` is not `true`. |
| `emptyQuery` | The query text is blank. |

Otherwise the route submits the call to a pool of four threads before retrieval starts, and awaits
it before fusion. The outcome is `answered`, `cached` (both with `latencyMs`) or `unavailable` when
the call returned nothing or raised. Routing is off unless `intent_router.consult_on_query` is
`true`.

**The gateway.** `route_query` never raises. It returns nothing, and the route fuses with the
profile's weights, when: the query is blank, routing is disabled, no router resolves, the function
reports an error, the call fails, or the payload has no usable weights. A payload is usable when it
is not marked `degraded` and holds a non-negative finite number for each of the four modalities
with a positive sum. The gateway rescales a usable answer to sum to 1 and sets `renormalized` when
the raw sum differed from 1 by more than 0.05.

**Resolution.** The stack names the one function alias the gateway may call:
`{prefix}-{env}-model-search-intent-router:live`. The gateway reads the deployment of that function
from the models runtime table (index `endpoint-index`) and caches the result for 60 seconds. It
routes only when exactly one deployment is `ready` and its descriptor names exactly that alias. The
model artifact is `{installationId}@{currentVersion}`. A call has one attempt, a 1-second connect
timeout and a read timeout equal to the budget. The budget (`SEARCH_INTENT_ROUTER_BUDGET_MS`,
default 8000 ms) is read at import, so a change applies from the next cold start.

**Answer cache.** An answer is stored in the `search-result-set` table as `ROUTERANSWER#{key}` for
3,600 seconds. The key hashes the normalized query text (whitespace collapsed, lower-cased), the
prompt version and the model artifact; it does not include the profile, filters or page. A read
treats an expired row, a row with another `tenant_id` or an unreadable row as absent, a failed write
is ignored, and a cache hit is returned with `cached` set.

**Modality mapping.** `channel_weights_from_modalities` derives each fusing channel's modalities
and gives the channel the largest router weight among them.

| Channel | Modalities |
|---|---|
| Vector | By `representation_ids`: `visual`, `audio`, `speech` map to `visual`, `audio`, `transcription`. `text` maps to `transcription` when the channel's modalities include `video` or `audio`, and to `metadata` otherwise. `multimodal` maps to `visual`, `audio` and `transcription`. |
| Provider | By declared modalities: none declared gives `visual`, `audio` and `transcription`. `video` or `image` gives `visual`. `video` or `audio` also gives `audio` and `transcription`. |
| Lexical | By projection: `asset` and `entity` give `metadata`. `segment` gives `transcription`. |

A channel with no derivable modality gets the neutral weight 1.0 and a `channelModalityUnknown`
degradation, and the response adds one `modalityMappingIncomplete` degradation. A channel whose
modalities the router did not cover also gets 1.0. Both degradations are not user visible.

The plan's `fusion` entry carries the profile's fusion settings, the used `channelWeights`,
`weightSource`, `weightSkippedReason` when set, `rowsFused`, `routerOutcome` and, when the router
answered, a `router` block: `modalityWeights`, `modelId`, `cached`, `latencyMs`, `reasoning`,
`promptVersion`, `modelArtifact` and `renormalized`.

### Per-asset cap

The cap keeps at most `max_rows_per_asset` rows of one asset (3 by default) and drops the rest. It
runs over the whole fused ordering so that page 2 does not show what page 1 suppressed. A row with
no asset id passes. A cap below 1 is refused by the publish gate. The plan's `diversity` entry
reports `maxRowsPerAsset`, `rowsSuppressed` and `assetsCapped`.

### Rerank

Rerank reorders the head of the capped ordering with a cross-encoder model. It never changes which
rows exist, the counts or the facets, and every failure returns the fused order.

- The stage runs only when the profile enables rerank and names a `modelRef`. A blank query skips
  it (`rerankNoRenderableRows`).
- The window is the first `rerank.depth` rows (100 by default, never more than the rows present).
  Rows past the window keep their positions behind every reranked row. A row in the window that
  received no score sorts after the scored rows and keeps its relative order.
- Each row renders to text: a spine per kind (asset: title and tags; moment: contributor text in
  time order, then namespace, then asset title; entity: name and aliases), then the profile's
  bound free-text fields, joined with ` · ` and cut to 2,000 characters.
- The Models service scores the text in batches of 25, at most four batches at once, under one
  shared deadline of `rerank.timeout_ms` (2,000 ms by default). The request names the model by alias.
- The plan's `rerank` entry reports `requested`, `applied`, and on success the `model`, `depth`,
  `rerankedThrough`, `rowsScored`, `positionDeltas` and `elapsedMs`.

A stage that was requested and did not apply records a `rerankUnavailable` degradation with one of
these reasons:

| Reason | Condition |
|---|---|
| `rerankRequiresRelevanceSort` | The request is a field sort without semantic retrieval, which merges lanes and never reranks. Recorded only when the profile enables rerank. |
| `rerankTimedOut` | The deadline passed before every batch returned. |
| `rerankModelError` | No Models URL is configured, a batch failed, returned non-2xx or returned no scores. |
| `rerankNoRenderableRows` | No row in the window had text, or the query was blank. |

The reason `rerankNotEnabled` appears only as the plan's `rerank.reason` when the profile does not enable rerank. It records no degradation.

### Field order after fusion

A field sort with semantic retrieval cannot delegate ordering to the index, because a vector lane
has no sort value. The route fuses as usual, then orders the fused and reranked window by the
requested field in process. The result is a correct order over the most relevant `fusion.depth`
rows, not over the whole corpus. Rows without a value for the field sort last in both directions,
and ties keep their fused order. When the field cannot be resolved, no row carries it, or no rows
exist, the order stays by relevance and the plan records a `strategyUnavailable` degradation with
the reason (`sortFieldNotResolvable`, `sortFieldAbsentFromRows` or `noRows`). The plan's `fieldOrder`
entry reports `applied`, `field`, `order`, `boundedAt`, `rowsWithoutValue` and the reason.

### Result sets

A result set is the ordered identity of every row of one search, stored so that page 2 continues
page 1's ordering.

- **Key.** A SHA-256 hash over the tenant, the profile id and revision, the normalized query text,
  the syntax including channel overrides, the split filters including the entity selection and the
  profile's entity mode, the sort and order, the targets narrowed by `types`, the ordered dispatched
  channel ids, the channel namespaces, the scope filters, the fusion and rerank settings,
  `mergeMoments`, the semantic flag, `includeDeleted` and the constant access scope `tenant-uniform`.
  Page size is not part of the key.
- **Rows.** Each row stores `docId`, `documentKind`, `matchedBy`, `score`, `assetId` and the merge
  overlay, never the document. The result set also stores the stage summary (channels, partial,
  diversity, fusion, rerank, merge, counts, facets, field order). The page's documents are fetched
  by id at read time and the order always comes from the stored rows.
- **Store.** Rows live in the `search-result-set` table as `RESULTSET#{key}` for 600 seconds. A
  payload over 300,000 bytes is not stored and later pages re-run the pipeline.
- **Read and write.** The route reads the store only when the cursor offset is not zero, and writes
  only when a next page exists. A failed read, an expired row or an unreadable payload is a miss.
  A row stored for another tenant raises `ResultSetTenantMismatch`.

### Diagnostics

When `intent_router.capture_channel_ranks` is `true`, the plan carries `channelRanks` (for each
fusing channel: id, kind, projection, representation ids, modalities, ranked keys and scores) and
`fusedKeys` (the first 100 fused keys before the cap). The setting is off by default because it
discloses retrieval depth and per-channel order.

### Offline evaluation

The service ships modules and scripts that score a change to the fused ordering without AWS. They
replay recorded per-channel result sets through the production weight resolver and the production
`rrf` function. `evaluation.py` compares two weightings and computes nDCG and reciprocal rank
against relevance judgments, and returns no value where a judgment is missing. `fusion_eval.py`
scores each channel alone, unweighted and weighted fusion, and a convex combination over normalized
scores, per query class, and reports parity with the served order and retrieval coverage.
`eval_stats.py` supplies paired bootstrap statistics with an explicit seed. `eval_run.py` parses a
recorded run strictly: version 2 of the spec, closed keys, and rank taken from list order. A query
counts as scored only when its replay reproduces the served order. The scripts
`scripts/eval_intent_router.py` and `scripts/eval_fusion.py` run them. The captured plan fields
`channelRanks` and `fusedKeys` supply a run's input.

## Interfaces

| Interface | Use |
|---|---|
| Models service rerank route | Cross-encoder scores for rendered rows. |
| Intent router function alias | Modality weights. |
| `search-result-set` table | Result sets, router answers and query vectors. |
| Models runtime table | Router deployment lookup. |

The plan members this topic fills are documented in [search requests](query.md).

## Errors

| Condition | Result |
|---|---|
| The router is disabled, unresolved, slow or answers without usable weights | The route fuses with the profile's weights. No error. |
| A rerank failure | The fused order is returned and the plan records `rerankUnavailable`. |
| A result set cannot be stored or read | The pipeline re-runs on the next page. |
| A stored result set belongs to another tenant | `ResultSetTenantMismatch` is raised. |

## Limits

| Limit | Value |
|---|---|
| `rrfK` | Default 60, must be above 0 |
| `fusion.depth` | Default 300, at most 1,000 |
| `max_rows_per_asset` | Default 3, at least 1 |
| `rerank.depth` | Default 100, at most `fusion.depth` |
| `rerank.timeout_ms` | Default 2,000, above 0 |
| Rerank batch | 25 documents, 4 batches at once |
| Rendered row text | 2,000 characters |
| Router budget | 8,000 ms by default |
| Router answer cache | 3,600 s |
| Router deployment cache | 60 s |
| Result-set cache | 600 s, at most 300,000 bytes |
| Captured fused keys | 100 |

## Related

- [Retrieval](retrieval.md)
- [Search requests](query.md)
- [Profiles](profiles.md)
- [Overview](overview.md)
- [Models](../models/overview.md)

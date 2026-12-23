---
type: Domain Topic
title: Search retrieval
description: "How a search profile's channels retrieve candidates: the keyword grammar, lexical queries, vector lanes, moment merging, channel outcomes and the filters every lane carries."
status: draft
owners:
- media-platform
sources:
- id: search-content-route
  title: backend/src/search/api/routes/content_search.py
  resource: ../../../backend/src/search/api/routes/content_search.py
- id: search-grammar
  title: backend/src/search/domain/grammar.py
  resource: ../../../backend/src/search/domain/grammar.py
- id: search-query-builder
  title: backend/src/search/domain/query_builder.py
  resource: ../../../backend/src/search/domain/query_builder.py
- id: search-channel-execution
  title: backend/src/search/domain/channel_execution.py
  resource: ../../../backend/src/search/domain/channel_execution.py
- id: search-gateway
  title: backend/src/search/infra/search_gateway.py
  resource: ../../../backend/src/search/infra/search_gateway.py
- id: search-vector-retrieval
  title: backend/src/search/infra/vector_retrieval.py
  resource: ../../../backend/src/search/infra/vector_retrieval.py
- id: search-vector-route-gateway
  title: backend/src/search/infra/vector_route_gateway.py
  resource: ../../../backend/src/search/infra/vector_route_gateway.py
- id: search-query-embedding-gateway
  title: backend/src/search/infra/query_embedding_gateway.py
  resource: ../../../backend/src/search/infra/query_embedding_gateway.py
- id: search-moment-merge
  title: backend/src/search/domain/moment_merge.py
  resource: ../../../backend/src/search/domain/moment_merge.py
- id: search-profile
  title: backend/src/search/domain/profile.py
  resource: ../../../backend/src/search/domain/profile.py
- id: search-composite-cursor
  title: backend/src/search/domain/composite_cursor.py
  resource: ../../../backend/src/search/domain/composite_cursor.py
- id: search-field-order
  title: backend/src/search/domain/field_order.py
  resource: ../../../backend/src/search/domain/field_order.py
---

# Search retrieval

## Overview

A search profile declares channels. Each channel is one retrieval lane with its own projection,
fields and depth. The request compiles one OpenSearch body per lexical channel, sends them in one
multi-search, retrieves vector and provider lanes separately when semantic retrieval is requested,
and turns every lane into a channel outcome. Fusion, rerank and caching are described in
[ranking](ranking.md).

## Rules and behaviour

### Channel kinds

| Kind | Reads | Retrieval |
|---|---|---|
| `lexical` | One projection (`asset`, `segment` or `entity`) through its read alias | A compiled keyword query in the shared multi-search. |
| `vector` | A vector route of the Indexes service, then the owning asset documents | The query is embedded and the route is queried. Runs only when semantic retrieval applies. |
| `provider` | The tenant's knowledge base, then the owning asset documents | See [providers](providers.md). Runs only when semantic retrieval applies. |

A channel names its `retrieve_depth` (100 by default). A lexical channel fetches the smaller of that
value and the profile's `fusion.depth`, and at least 1, documents. A vector or provider channel
asks for `retrieve_depth` hits, or 50 when the channel declares none, and the fusion depth does not
bound that request.

A profile with no channels is served from its targets: one lexical lane per projection of the
targeted kinds.

### Keyword grammar

User text never reaches OpenSearch unparsed. The grammar turns the text into groups of terms, under
the channel's syntax policy or the profile's when the channel has none.

| Rule | Behaviour |
|---|---|
| Commas | A top-level comma separates alternatives. A comma inside quotes does not. Groups combine with `OR`. |
| Whitespace | Terms in a group combine with the policy's implicit operator, `and` by default. |
| Quotes | A quoted string is one phrase term. An unbalanced quote makes the rest of the segment a phrase and sets `unbalancedQuote` in the parsed query. |
| Explicit operators | `AND` and `OR` are operators when the policy allows them and lists them. An `OR` makes its group's operator `or`. Otherwise the word is a plain term and is reported in `rejectedOperators`. |
| Negation | Off by default. When allowed, a leading `-` or `!`, or the word `NOT`, negates the next term. When off, the prefix is stripped and the term is positive. |
| Parentheses | Off by default. When off, surrounding parentheses are stripped from a word. |
| Limits | At most 20 terms in all and 8 groups by default. Dropped terms and groups are listed in the parsed query and recorded as `termsTruncated` degradations (`maxTermsExceeded`, `maxOrGroupsExceeded`). |

A channel can carry its own policy. The seeded entity channel uses an implicit `or` and reads the
last term as a prefix, so the entity rail receives the raw query with quoted phrases intact. The
route parses the query once per distinct policy.

### Lexical query

- Bare terms of a group compile to one `combined_fields` clause over the channel's weighted keyword
  fields, so the fields score as one pooled text field. Fuzziness is not used.
- A quoted phrase compiles to `match_phrase` on the combined text field (`content.searchText`) when
  the projection binds it, and otherwise to a phrase `multi_match` over the fields. The fallback is
  recorded as `projectionBindingMissing` on the combined field.
- When the combined text field is bound and named fields are listed, a plain word also matches
  the combined text through a second clause at weight 0.2 inside the same `must` slot. This is how
  a plain word finds a loose value or a tenant's own searchable field, as a quoted phrase already
  did. A named-field hit also matches the combined text, so it scores both clauses and outranks a
  loose-only hit. A combined field listed beside named fields leaves the weighted list and is only
  searched by this clause, which avoids counting a title term twice.
- A word that reads as part of a file name (a letter or digit, then `-`, `_` or `.`, then another)
  also matches as a phrase prefix, so `qa-version-sample` finds `qa-version-sample.png`.
- A channel with `prefix_last_term` adds a prefix match on the last term of its last group.
- An empty query compiles to `match_all`.

Keyword field resolution records a degradation and drops the field in these cases: no keyword
binding (`projectionBindingMissing`); the physical field is not analyzed text
(`keywordFieldNotAnalyzed`). A weight below 1.0 is raised to 1.0
(`keywordWeightBelowMinimum`). When no field remains, the lane compiles to `match_none` and records
`noUsableKeywordField`.

### Filters every lane carries

Every lexical body has these filters, all outside the user's control:

1. `tenant_id` equals the caller's tenant (plan filter `sys-tenant`).
2. `document_kind` is one of the kinds the profile's targets name (`sys-document-kind`). Targets
   `assets`, `segments` and `entities` map to the kinds `asset`, `segment` and `entity`. A profile
   whose targets resolve to no kind compiles to `match_none`.
3. Unless `includeDeleted` is set: `status` is not `deleted`, `archived`, `trashed` or `purging`
   (`sys-lifecycle`), and `lifecycle_state` is not `merged` (`sys-identity`).
4. When the channel names `namespaces`, `namespace` is one of them (`sys-namespace-{channelId}`). An
   empty list means every bound namespace.
5. The profile's scope filters, then the reader's selections ([search requests](query.md)).

Vector and provider lanes are held to the narrowing of the lexical compile over the same
projection (the profile's scope filters and the reader's selections): a document that narrowing
would not admit is dropped from the lane's result.

### Vector lanes

A vector lane runs after the multi-search and only when semantic retrieval is requested, either by
the request or by the profile's default. Otherwise the channel is skipped with
`semanticNotRequested`. A channel that names no route alias or no model id is skipped with
`semanticRetrievalUnavailable`.

1. **Embed the query.** The Models service embeds the text with the channel's model. The service
   tries a synchronous call, retries asynchronously when the model answers 409, and polls the job
   until a 20-second deadline. A vector is cached in process (256 entries) and in the
   `search-result-set` table for 30 days, keyed by model and text. A lane never embeds the same
   text with the same model twice in one request.
2. **Check the dimensions.** A vector whose length differs from the channel's `dimensions` makes
   the channel unavailable.
3. **Query the route.** The Indexes service answers the top `k` hits for the route alias.
4. **Shape the hits.** With `semantic_granularity` `segment` (the default), each asset keeps its
   best `max_clips_per_asset` clips (15 by default, at most 100), and each clip becomes one row with
   its time interval. With `asset`, each asset becomes one row scored by its best clip.
5. **Fetch the documents.** The asset documents are fetched by id `{tenantId}:{assetId}`, and each
   row carries the clip evidence as `semanticMoment` (`score`, `startSeconds`, `endSeconds`,
   `representation`, `routeAlias`, `clipCount`).

At most six vector and provider lanes run at the same time. A failure in a lane is contained: that
channel is unavailable and the others answer.

### Moment merging

When the profile enables `merge_moments` and the request does not disable it, each channel's
documents are merged into moments before fusion. Merging after fusion could not fix the bias that
finely segmented assets gain, because they would already have crowded out other assets' rows.

- Rows merge only within one asset and one segment level. Rows of different levels never merge.
- A chunk that records its source segments subsumes those segments when both match.
- Segments that overlap in time merge while the merged span stays within `max_moment_span_seconds`
  (default 30, at most 600).
- Segments that abut merge when the gap is at most `moment_adjacency_gap_seconds` (default 0.25, at
  most 5) and their scores differ by at most `moment_adjacency_score_epsilon` relatively (default
  0.05, at most 0.5). An epsilon of 0 turns adjacency merging off.
- The merged row's score is the maximum of its contributors, never the sum. Every contributor keeps
  its own score, and the row lists `contributors` and `contributing_namespaces`.

### Channel outcomes

Every declared channel yields one outcome.

| State | Meaning |
|---|---|
| `ok` | The channel returned a result set, which can be empty. |
| `skipped` | The channel was not dispatched, for a structural reason or because the request chose not to. |
| `unavailable` | The channel was dispatched and returned no usable result set. |

The route assigns the skip reasons `semanticRetrievalUnavailable`, `semanticNotRequested`,
`providerExclusive` and `typeNotRequested`. The vocabulary also defines `constraintOnly`,
`noBoundNamespace` and `noUsableKeywordField`, which no code path assigns. The set of expected skips also names `constraintOnly`. Failure reasons for an unavailable channel:
`indexMissing`, `channelErrored`, `channelForbidden`, `responseMissing` and `transportFailed`.

Each channel that did not contribute becomes a `channelUnavailable` degradation, and the plan's
`partial` is `true`. The skips that the request or the operator chose (`typeNotRequested`,
`semanticNotRequested`, `providerExclusive`) are recorded with `userVisible:
false`.

The multi-search fails as a whole in two cases. OpenSearch denying access returns 403 `FORBIDDEN`.
Any other OpenSearch error marks every dispatched channel unavailable with `transportFailed`. When
no channel returned a result set, the route answers 503 `SEARCH_UNAVAILABLE` with the per-channel
breakdown. A profile whose channels are all vector channels compiles its plan and filter
narrowing without dispatching a lexical lane, and runs its vector lanes when semantic retrieval is
requested; without it, the answer is the same 503.

### Provider-exclusive profiles

A profile with `retrievalMode` `provider` takes relevance from its provider channels and its entity
channels only. Its other lexical channels still run as constraints: the lexical lane resolves which
documents the reader's filters admit, and the provider's hits are intersected with that set. Other
vector channels are skipped with `providerExclusive`. Semantic retrieval is always on, so a request
that sends `semantic: false` records `providerRetrievalIsAlwaysSemantic`. The intent router is not
consulted. A provider-exclusive profile with no runnable provider retrieves nothing. When the
reader selected filters and no lexical lane could enforce them on the provider's projection, the
plan records `providerFiltersNotEnforceable`.

## Interfaces

| Interface | Use |
|---|---|
| OpenSearch `_msearch` on the read aliases | Lexical channels. |
| OpenSearch `ids` search | Document hydration for vector lanes, provider lanes and result pages. |
| Models service, embed route | Query embedding. |
| Indexes service, vector route query | Vector hits, with a 10-second timeout. |
| Indexes service, vector route list | Route display names for the plan, cached for 300 s (30 s after a failure). |

The two services are called with `X-Source-Service: search-service` and the tenant id. See
[search requests](query.md) for the request members and [API](api.md) for the routes.

## Errors

| Status or state | Code or reason | Condition |
|---|---|---|
| 403 | `FORBIDDEN` | OpenSearch denied the multi-search or a document fetch. |
| 503 | `SEARCH_UNAVAILABLE` | No channel returned a result set. |
| Channel `unavailable` | `channelErrored` | The query embedding failed, the dimensions differ, the route query failed, the documents could not be fetched, or the knowledge base retrieval failed. |
| Channel `unavailable` | `indexMissing`, `channelForbidden`, `responseMissing`, `transportFailed` | The multi-search response for the channel reported the named failure. |
| Channel `skipped` | `semanticRetrievalUnavailable` | The channel lacks a route alias or model id, the query is empty, or, for a provider channel, the provider is absent or not queryable. |

## Limits

| Limit | Value |
|---|---|
| Terms per query | 20 by default |
| `OR` groups per query | 8 by default |
| Lexical channel `retrieve_depth` | 100 by default, bounded by `fusion.depth` |
| Vector or provider hits requested | `retrieve_depth`, or 50 when unset |
| Concurrent vector and provider lanes | 6 |
| Clips per asset | 15 by default, at most 100 |
| Query embedding deadline | 20 s |
| Vector route query timeout | 10 s |
| Cached query vector | 256 in process, 30 days in the table |

## Related

- [Search requests](query.md)
- [Ranking](ranking.md)
- [Profiles](profiles.md)
- [Providers](providers.md)
- [Projections](projections.md)
- [Overview](overview.md)
- [Indexes](../indexes/overview.md)
- [Models](../models/overview.md)

---
type: Domain Topic
title: Search channels and field bindings
description: The three document kinds Search reads from a tenant's content indexes, how each channel identifier maps to a read alias, and how field bindings are derived from content index reconcile runs.
status: draft
owners:
- media-platform
sources:
- id: search-content-kinds
  title: backend/src/search/infra/content_kinds.py
  resource: ../../../backend/src/search/infra/content_kinds.py
- id: search-derive-bindings-handler
  title: backend/src/search/workers/derive_bindings/handler.py
  resource: ../../../backend/src/search/workers/derive_bindings/handler.py
- id: search-derive-bindings-logic
  title: backend/src/search/workers/derive_bindings/logic.py
  resource: ../../../backend/src/search/workers/derive_bindings/logic.py
- id: search-stack
  title: infra/stacks/search_service_stack.py
  resource: ../../../infra/stacks/search_service_stack.py
- id: search-gateway
  title: backend/src/search/infra/search_gateway.py
  resource: ../../../backend/src/search/infra/search_gateway.py
- id: assets-baseline
  title: contracts/indexes/assets.baseline.json
  resource: ../../../contracts/indexes/assets.baseline.json
- id: entities-baseline
  title: contracts/indexes/entities.baseline.json
  resource: ../../../contracts/indexes/entities.baseline.json
---

# Search channels and field bindings

## Overview

Search reads three kinds of document from a tenant's content indexes. The Indexes service creates
and maps those indexes; see [content indexes](../indexes/content-indexes.md). A search profile does
not name physical fields. It names logical field ids, and a field binding turns a logical field id
into the physical field that serves one operation on one document kind. The Search service derives
the bindings from `ContentIndexReconciled` events, because a mapped field is not queryable until
a binding exists.

## Rules and behaviour

### Channel identifiers and where each reads

Search profiles store a channel identifier, called a projection in the profile model. It is the document kind. Each
identifier names one document kind, and each kind lives in one family's index of the tenant.

| Channel identifier | Family | Document kind | Read alias |
|---|---|---|---|
| `asset` | `assets` | `asset` | `assets_{tenant}_read` |
| `segment` | `assets` | `segment` | `segments_{tenant}_read` |
| `entity` | `entities` | `entity` | `entities_{tenant}_read` |

All reads go through `shared_utilities.content_indexes`, which adds the `tenant_id` and
`document_kind` terms. An asset channel therefore never sees the segment documents that share
`assets_{tenant}`. The indexers of [Assets](../assets/overview.md) and
[Entities](../entities/overview.md) write the documents. Asset documents are fetched by the
id `{tenantId}:{assetId}`, through an `ids` search that applies the lifecycle clauses.

Every document carries `tenant_id`, `status`, `document_kind` and a `doc_id` that is unique across
kinds, because an `asset_id` is shared by an asset and its moments. The `doc_id` is the tiebreak
of every sort.

The top-level fields each kind maps come from the content index baselines
(`contracts/indexes/assets.baseline.json` and `contracts/indexes/entities.baseline.json`). The
Search package carries a byte-identical copy under `infra/baselines/`, and a test holds the two
equal. The query path uses the field list to validate the `fields` parameter.

### Mapping rules

- **Explicit mappings.** The baseline of each kind is created with `dynamic` set to `false`: a
  field the mapping does not declare is stored but never searchable. The `asset` and `segment`
  kinds declare a dynamic template that maps an unmapped string to `keyword`, as an ingestion
  backstop only. Nothing can query such a field until a binding exists.
- **Settings.** One primary shard, replicas auto-expanded from 0 to 1, and a total-fields limit of
  3,000. The Indexes service owns these settings.
- **Analyzer.** The default analyzer is the standard tokenizer with a lowercase filter, preceded by
  a character filter that drops the periods of initials, so `J.D.` and `JD` index and query as the
  same token. Identity resolution and the web client apply the same rule.
- **Combined text field.** Each of the `asset`, `segment` and `entity` kinds copies its main text
  sources into `search_text`, an analyzed field. The sources are: asset (`title`, `tags`,
  `description`), segment (`phrase_text`, `asset_title`) and entity (`name`, `aliases`,
  `related_entity_names`). A segment's `phrase_text` holds its own text plus text of the following
  unit, so a phrase can match across the seam. `extension_text` holds text from tenant extension
  values, which `copy_to` cannot reach.
- **Metadata namespaces.** The `metadata` object holds one sub-mapping per block namespace. It is
  not dynamic, so a field exists only after the Indexes service applies its mapping.
- **Entity links.** Media documents carry `entity_ids`, `entity_types` (the direct links plus one
  outgoing hop), `entity_ids_direct`, `entity_types_direct`, and the names and aliases of the
  linked entities. The seed binds them as `asset.entities`, `asset.entityTypes`,
  `asset.entitiesDirect` and `asset.entityTypesDirect`.
- **Provenance.** Asset documents carry the `provenance.*` projection of the version's stamp.
  See [provenance](../../concepts/provenance.md).

There is no shared projection to re-index. The Indexes service creates, maps and rebuilds each
tenant's index.

### Field bindings

A field binding links one logical field to the physical fields of one channel.

| Property | Meaning |
|---|---|
| `field_id` | The logical id that profiles use. |
| `mapping_type` | The OpenSearch type of the physical field. |
| `operations` | The physical field for each operation the mapping can serve: `keyword`, `filter`, `facet`, `sort`, `suggest`, `highlight`, `exactLookup`. |
| `sort_mapping_type` | The type a sort needs when it differs. |
| `source_path`, `normalizer`, `logical_name` | The document path, the value normalizer and the display name. |

A channel's bindings form a numbered binding projection: the row
`BINDINGPROJECTION#{projection}#{revision:06d}` of the `search-config` table. The read path serves
the highest revision. No query clause is built from a schema name, a guessed path or a type
convention: every clause resolves through a binding. A field that is exposed by a profile but
unbound in a channel is a named degradation, never a guessed field.

### Deriving bindings

The `derive_bindings` worker consumes `ContentIndexReconciled` from the Indexes service. The rule
delivers to the queue `derive-bindings` (batch size 10, partial batch failures reported, visibility
timeout 360 s), which has a dead-letter queue. The worker runs in the VPC under the read-only
`search` OpenSearch role. It writes no mapping.

1. **Select.** The worker ignores any event other than `ContentIndexReconciled`. An event without
   `tenant_id` or `family` raises. The worker also ignores an event whose family is not `assets`
   or `entities`, or whose `state` is not `active`.
2. **Group.** The event's `flagged_paths` are grouped by `kind`. A path without a `field_id` or a
   `kind` is skipped, because an invented id would disconnect a profile from Schema. A kind that
   no channel reads is skipped.
3. **Read mappings.** For each kind, one call reads the field mappings of the flagged paths
   (`metadata.{key}`) from the tenant's read alias. A failed read raises, so the record is retried.
4. **Derive.** The worker binds only the paths the index maps. A path the read does not return
   stays unbound until the next reconcile.
5. **Compare.** The worker merges the derived bindings over the latest revision by `field_id`. A
   binding the run does not report, such as a seeded platform binding, is carried forward with its
   own recorded revision.
6. **Write.** When any binding is new or differs, the worker writes revision `latest + 1` with
   the manifest hash `content-index:{family}:{reconcile revision}` and publishes
   `ProjectionRevisionActivated` with the full binding set. When nothing differs, no revision is
   written, so the 15-minute sweep mints nothing. A failure to publish the event is logged. The
   field stays queryable, and Config's authoring picker does not learn the revision.

An operation is enabled only when the mapping can serve it. The worker derives it from the mapping
the index holds, not from the declared capability.

| Mapping | Operations |
|---|---|
| `text` | `keyword` and `highlight` on the path. When a `keyword` sub-field exists: `filter`, `facet`, `sort`, `exactLookup` and `suggest` on `{path}.keyword`. |
| `keyword` | `filter`, `facet`, `sort`, `exactLookup` and `suggest` on the path. |
| `boolean`, integer and floating types, `date`, `date_nanos`, `ip` | `filter`, `facet`, `sort` and `exactLookup` on the path. |
| Any other type, including `object` and `flat_object` | No operation, so no binding. |

The binding's `source_path` is `metadata.{namespace}.{path}`, and its `logical_name` is the field
name within its two-segment namespace.

## Interfaces

| Interface | Use |
|---|---|
| `ContentIndexReconciled` (consumed) | Triggers the derivation. See [content indexes](../indexes/content-indexes.md). |
| `ProjectionRevisionActivated` (published) | Tells Config the bindings of a new revision. See `contracts/events/projection-revision-activated.schema.json`. |
| `search-config` table | Binding projection rows. |
| OpenSearch field-mapping read | A read on the tenant's read aliases, under the `search` role. |

## Errors

| Condition | Result |
|---|---|
| The event lacks `tenant_id` or `family` | The record fails and SQS redelivers it. |
| The field-mapping read fails | The record fails and SQS redelivers it, then dead-letters it. |
| A flagged path has no `field_id` | The path is skipped. |

## Limits

| Limit | Value |
|---|---|
| Fields per content index | 12,000, set by the Indexes service |
| Derive bindings batch | 10 events |
| Derive bindings visibility timeout | 360 s |

## Related

- [Content indexes](../indexes/content-indexes.md)
- [Profiles](profiles.md)
- [Retrieval](retrieval.md)
- [Events](events.md)
- [Schema](../schema/overview.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
- [Overview](overview.md)

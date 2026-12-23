---
type: Domain Topic
title: Schema compilation, mappings and capabilities
description: How the service compiles a block major into an artifact, derives content-index
  mappings, and builds the capabilities document.
status: draft
owners:
- media-platform
sources:
- id: block-compiler
  title: backend/src/schema/domain/block_compiler.py
  resource: ../../../backend/src/schema/domain/block_compiler.py
- id: mapping-generator
  title: backend/src/schema/domain/mapping_generator.py
  resource: ../../../backend/src/schema/domain/mapping_generator.py
- id: content-mappings
  title: backend/src/schema/domain/content_mappings.py
  resource: ../../../backend/src/schema/domain/content_mappings.py
- id: mappings-route
  title: backend/src/schema/api/routes/mappings.py
  resource: ../../../backend/src/schema/api/routes/mappings.py
- id: capabilities
  title: backend/src/schema/domain/capabilities.py
  resource: ../../../backend/src/schema/domain/capabilities.py
- id: capabilities-route
  title: backend/src/schema/api/routes/capabilities.py
  resource: ../../../backend/src/schema/api/routes/capabilities.py
- id: block-capabilities
  title: backend/src/schema/infra/block_capabilities.py
  resource: ../../../backend/src/schema/infra/block_capabilities.py
---

# Schema compilation, mappings and capabilities

## Overview

Three outputs derive from the block records and are never stored. The compiled
artifact tells a writer what an instance may contain. The content mapping tells the Indexes service
what to map for a block. The capabilities document tells a client which keys exist and what each
supports. Each is a pure function of the records, so a publish or a setting change shows in the next
read.

## Rules and behaviour

### Compiled artifact of a major

`GET /schemas/blocks/{blockId}/versions/{major}/artifact` compiles one major on its own. A block
is the value of its own namespace: there is no placement, no `$ref` into another block and no
composition. The fields land at the root of the object, which has `$id`
`urn:medialake:block:{blockId}@{major}`. The field snapshot of the published major supplies the
fields, so later edits of a field's presentation do not alter the artifact. A major with no fields
is `422` `SCHEMA-015`, because an artifact with no constraints validates anything.

- The object declares `_block` as a constant `{namespace}@{major}`, so a wrong stamp fails
  validation and a stamped value is never a loose key.
- A closed version (`open` false) uses `unevaluatedProperties: false`, so a key the block does not
  name is a validation error. The compiler emits no `additionalProperties: false` closure and no
  `$dynamicRef`.
- An open version accepts loose keys beside the named ones. A loose key matches
  `^[A-Za-z][A-Za-z0-9_.-]{0,127}$`, a value holds at most 200 keys, and loose keys nest at most 6
  deep. The limits are in the schema, so every consumer validator enforces them the same way.
- `x-medialake-capabilities` holds one entry per field. A technical or structural field on a
  representation block is read-only whatever its floor says. An entry whose field has a
  `source_tag` carries it as `sourceTag`, and so does the field's entry in the artifact route's
  `fields` list; the worker that stores a file's raw tags reads the tags from there.
- `x-medialake-compiler-format-version` records how the artifact was built.

The assets, entities and collections validators validate one block's artifact with a Draft 2020-12
validator, so they honour the closure and the loose-key limits without any code of their own.

### Content mappings

`mapping_for_block_major` derives the `metadata.{namespace}` mapping of a major from its field
snapshot. The publish route and the catalog seeder call it, so a tenant block and a platform block
map the same way. The result is the mapping, the list of queryable field names, and a map from
wire name to field identifier.

Only a named field with a flag gets a typed path. A field's flags are its creation-time capability
floor plus whatever the block's `indexing` setting turned on; a field with none is stored only and
has no path. The generator turns the flags into four capabilities: free text, exact, facet and
sort. `filterable` implies exact and facet, and facet and sort each need the exact term.

An open block whose `loose_blob_index` switch is on also maps one flat object, `metadata.{ns}._loose`,
for its loose keys, and a text field beside it, `metadata.{ns}._loose_text`, that holds the words of the
loose values and is copied into the free-text field (a flat object cannot be copied from). The indexers
write both only when the switch is on, so a loose word is found by free-text search with the switch on
and not with it off. Neither entry is ever filtered or sorted. The numeric, date and geo mappings of an
open block set `ignore_malformed`, so an old loose value that does not fit a newly named field is
skipped instead of failing the document. The namespace object keeps `dynamic: false`. A field type
maps to a physical type as listed in [fields](fields.md). An unknown type, or an array with no item
type, is refused, and the publish is `422` `SCHEMA-068`.

`GET /schemas/mappings` needs `schemas:read` and returns one item for each visible block whose
scope and plane write a content document.

| Block | Document kind |
|---|---|
| Scope `entity` | `entity` |
| Scope `asset`, segment plane | `segment` |
| Scope `asset`, asset plane | `asset` |
| Scope `representation`, asset plane | `asset`. The source file's named values are indexed on the asset document. |
| Scope `collection` or `relationship` | None. The block is left out. |

An item has `namespace`, `blockId`, `kind`, `revision` (the block's `publish_seq`, which a publish
and an index-affecting settings change both raise), `mapping`, `introducedAt` and `flaggedPaths`.
The mapping merges every non-draft major, earliest first, because an index only grows, and it is
derived with the block's current `indexing` and `loose_blob_index` settings. The route accepts a `kind` filter, repeatable or comma-separated, and
the usual page parameters. A block that has no non-draft major yields no item, so a page can hold
fewer items than `pageSize`. The Indexes reconciler reads this route.

### Capabilities document

`GET /schemas/capabilities` needs `schemas:read`. The service builds the document on every request
from the tenant's blocks.

| Part | Content |
|---|---|
| `resolvableTypes` | Each entity type, from the entity-scope blocks that are not archived, keyed by the namespace without its `entity.` qualifier. Then the `asset` family, a `representation` family when a representation block has fields, and a dormant `collection` family. An entity block with a non-empty `appliesTo` is an extension: it defines no type, and its fields join the type it names. |
| `grammar` | The mention grammar: sigil `#`, with the pattern `#{type}:{key}:{value}`. |

An entity type carries its kind, display names, the display field, the default key policy, a
resolver, and its keys. A deprecated type stays listed and flagged. A key carries `match`,
`editable`, `searchable`, `filterable`, `sortable` and `type`. The `asset` family lists a fixed
set of index-native keys plus one key for each field of the asset-scope, asset-plane blocks that apply. Which blocks apply is each block's `appliesTo` setting; segment-plane blocks are never asset fields. The optional query parameters `mediaType` and `purpose` narrow the asset and representation families to the blocks that apply to them; without them the families are the union over every block, and the `keys` shape does not change. The document holds no enum values, defaults or field values.

| Variant | Behaviour |
|---|---|
| Intrinsic (default) | The same bytes for every caller of the tenant. The `ETag` is a hash of the tenant and the document. `If-None-Match` equal to it returns `304`. `Cache-Control` is `private, max-age=60`, with `Vary: Authorization`. |
| Effective (`effective=true`) | Each key's `editable` stays true only when the caller holds a metadata grant with the `write` action for the type's scope, `entity` or `asset`. The document gains `metadataNamespaces`, the caller's own grants by namespace with `write`, `promote` and `rollback`. The `ETag` hashes the intrinsic hash with the grants string. `Cache-Control` is `private`. |

A caller whose grants are unknown, because the authorizer context was too large or carried none,
sees every key as not editable and an empty `metadataNamespaces`. The effective variant never
reads the permissions store.

## Interfaces

| Route | Permission |
|---|---|
| `GET /schemas/blocks/{blockId}/versions/{major}/artifact` | `schemas:read` |
| `GET /schemas/mappings` | `schemas:read` |
| `GET /schemas/capabilities` | `schemas:read` |

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA-068` | 422 | A major cannot be mapped for search. |
| `SCHEMA-015` | 422 | A major resolves to no field, so its artifact would validate anything. |
| `SCHEMA_VALIDATION_ERROR` | 422 | The artifact of a draft, or an invalid `mediaType` or `purpose` on the capabilities route. |
| `VALIDATION_ERROR` | 400 | An unknown `kind` on `GET /schemas/mappings`, or an invalid cursor. |

## Limits

| Limit | Value |
|---|---|
| Loose keys per value of an open block | 200 |
| Loose-key nesting depth | 6 |
| `pageSize` on mappings | Default 50, at most 200 |
| Capabilities `max-age` | 60 seconds, intrinsic variant only |
| Keyword `ignore_above` | 256 |

## Related

- [Overview](overview.md)
- [Fields](fields.md)
- [Lifecycle](lifecycle.md)
- [Indexes](../indexes/overview.md)
- [Assets](../assets/overview.md)

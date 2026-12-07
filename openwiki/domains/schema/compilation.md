---
type: Domain Topic
title: Schema compilation, mappings and capabilities
description: How the service compiles block majors and profile sets into artifacts, derives
  content-index mappings, and builds the capabilities document.
status: draft
owners:
- media-platform
sources:
- id: block-compiler
  title: backend/src/schema/domain/block_compiler.py
  resource: ../../../backend/src/schema/domain/block_compiler.py
- id: mount-table
  title: backend/src/schema/domain/mount_table.py
  resource: ../../../backend/src/schema/domain/mount_table.py
- id: instance-validator
  title: backend/src/schema/domain/instance_validator.py
  resource: ../../../backend/src/schema/domain/instance_validator.py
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

Three outputs derive from the block and profile records and are never stored. The compiled
artifact tells a writer what an instance may contain. The content mapping tells the Indexes service
what to map for a block. The capabilities document tells a client which keys exist and what each
supports. Each is a pure function of the records, so a publish or a mount edit shows in the next
read.

## Rules and behaviour

### Compiled artifact of a composition

`compile_composition` turns a mount table into one JSON Schema document of dialect Draft 2020-12.

- Each block appears once in `$defs`, and each mount references it with `$ref`. The block's
  entry declares `_block` as a constant `{namespace}@{major}`, so a wrong stamp fails validation and
  an error groups under the block that declared it.
- A mount closes its object with `unevaluatedProperties: false`. For cardinality `one` the closure
  sits beside the `$ref`. For `many` it sits inside `items`. A root mount compiles to `allOf`, with
  the closure on the root. The compiler emits no `additionalProperties: false` and no
  `$dynamicRef`.
- A representation-scope block is placed under
  `properties.representations.patternProperties["^rep-[0-9a-f-]+$"].properties.metadata.properties[{namespace}]`
  and never at the asset root. A mount that names purposes marks its site with `x-purposes`.
  The service records purposes in the artifact and does not filter a rendition's metadata by them.
- `x-medialake-capabilities` holds one entry per block and field. A block that is mounted twice
  yields one entry, which is why a mount cannot tighten a capability flag. A technical or
  structural field on a representation block is read-only whatever its floor says.
- `x-medialake-compiler-format-version` and `x-medialake-cache-key-inputs` record how the artifact
  was built.
- A table that resolves to no field is refused with `SCHEMA-015`, because an artifact with no constraints validates anything.

The mount table is the union of the mounts of the requested profiles. Its key is the block, the
path and the sorted purposes. Two tightenings of one key combine by intersection, so the result
does not depend on the order of the profiles. Composition validates the set before it compiles.

The cache key is a hash of the tenant, the compiler format version, a canonical digest of the
mount table, and the sorted content hashes of the pinned majors. The digest includes each mount's
purposes and revision, so any edit of a profile or a mount changes it. The artifact stores its
inputs so that a stale entry can be detected.

### Compiled artifact of a major

`GET /schemas/blocks/{blockId}/versions/{major}/artifact` compiles one major on its own. The
fields land at the root of the object and not behind a `$ref`, because there is no mount. The
artifact has `$id` `urn:medialake:block:{blockId}@{major}`. It is not closed against unknown keys,
because closure is a decision of a mount. The field snapshot of the published major supplies the
fields, so later edits of a field's presentation do not alter the artifact. A major with no fields
is `422`.

### Instance validation

`POST /schemas/compositions/validate` runs a Draft 2020-12 validator on the artifact. It follows
`$ref`, `$defs` and `unevaluatedProperties`. It collects every failure and groups them by the
`_block` stamp that owns the rule.

### Content mappings

`mapping_for_block_major` derives the `metadata.{namespace}` mapping of a major from its field
snapshot. The publish route and the catalog seeder call it, so a tenant block and a platform block
map the same way. The result is the mapping, the list of queryable field names, and a map from
wire name to field identifier.

The generator turns the capability floor into four capabilities: free text, exact, facet and sort.
`filterable` implies exact and facet, and facet and sort each need the exact term. A field type
maps to a physical type as listed in [fields](fields.md). An unknown type, or an array with no item
type, is refused, and the publish is `422` `SCHEMA-068`.

`GET /schemas/mappings` needs `schemas:read` and returns one item for each visible block whose
scope and plane write a content document.

| Block | Document kind |
|---|---|
| Scope `entity` | `entity` |
| Scope `asset`, segment plane | `segment` |
| Scope `asset`, asset plane | `asset` |
| Scope `representation`, `collection` or `relationship` | None. The block is left out. |

An item has `namespace`, `blockId`, `kind`, `revision` (the highest non-draft major), `mapping`,
`introducedAt` and `flaggedPaths`. The mapping merges every non-draft major, earliest first,
because an index only grows. The route accepts a `kind` filter, repeatable or comma-separated, and
the usual page parameters. A block that has no non-draft major yields no item, so a page can hold
fewer items than `pageSize`. The Indexes reconciler reads this route.

### Capabilities document

`GET /schemas/capabilities` needs `schemas:read`. The service builds the document on every request
from the tenant's blocks and profiles.

| Part | Content |
|---|---|
| `resolvableTypes` | Each entity type, from the entity-scope blocks that are not archived, keyed by the namespace without its `entity.` qualifier. Then the `asset` family, a `representation` family when a mounted representation block has fields, and a dormant `collection` family. |
| `grammar` | The mention grammar: sigil `#`, with the pattern `#{type}:{key}:{value}`. |

An entity type carries its kind, display names, the display field, the default key policy, a
resolver, and its keys. A deprecated type stays listed and flagged. A key carries `match`,
`editable`, `searchable`, `filterable`, `sortable` and `type`. The `asset` family lists a fixed
set of index-native keys plus one key for each field of the asset-scope blocks that asset profiles
mount. The document holds no enum values, defaults or field values.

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
| `POST /schemas/compositions/resolve`, `POST /schemas/compositions/validate` | `schemas:read` |
| `GET /schemas/mappings` | `schemas:read` |
| `GET /schemas/capabilities` | `schemas:read` |

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA-068` | 422 | A major cannot be mapped for search. |
| `SCHEMA-015` | 422 | The profile set resolves to no field, on `resolve` and `validate`. |
| `SCHEMA_VALIDATION_ERROR` | 422 | The artifact of a draft or of a major with no fields, an empty or oversize profile set. |
| `VALIDATION_ERROR` | 400 | An unknown `kind` on `GET /schemas/mappings`, or an invalid cursor. |

## Limits

| Limit | Value |
|---|---|
| Profiles per composition | 24 |
| `pageSize` on mappings | Default 50, at most 200 |
| Capabilities `max-age` | 60 seconds, intrinsic variant only |
| Keyword `ignore_above` | 256 |

## Related

- [Overview](overview.md)
- [Fields](fields.md)
- [Lifecycle](lifecycle.md)
- [Profiles and composition](profiles.md)
- [Indexes](../indexes/overview.md)
- [Assets](../assets/overview.md)

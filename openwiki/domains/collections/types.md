---
type: Domain Topic
title: Collections types
description: What a collection type holds, how the default type is created, how a type binds a Schema block that validates collection metadata, which item rules it enforces, and how types are managed.
status: draft
owners:
- media-platform
sources:
- id: collections-types-service
  title: backend/src/collections/domain/types_service.py
  resource: ../../../backend/src/collections/domain/types_service.py
- id: collections-type-actions
  title: backend/src/collections/domain/type_actions.py
  resource: ../../../backend/src/collections/domain/type_actions.py
- id: collections-metadata-validation
  title: backend/src/collections/domain/metadata_validation.py
  resource: ../../../backend/src/collections/domain/metadata_validation.py
- id: collections-type-routes
  title: backend/src/collections/api/routes/collection_types.py
  resource: ../../../backend/src/collections/api/routes/collection_types.py
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
- id: collections-defaults
  title: backend/src/collections/domain/defaults.py
  resource: ../../../backend/src/collections/domain/defaults.py
- id: collections-aux-repositories
  title: backend/src/collections/infra/aux_repositories.py
  resource: ../../../backend/src/collections/infra/aux_repositories.py
- id: collections-schema-source
  title: backend/src/collections/infra/schema_source.py
  resource: ../../../backend/src/collections/infra/schema_source.py
- id: collections-search-adapters
  title: backend/src/collections/infra/search_adapters.py
  resource: ../../../backend/src/collections/infra/search_adapters.py
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-type-rules
  title: backend/src/collections/domain/type_rules.py
  resource: ../../../backend/src/collections/domain/type_rules.py
---

# Collections types

## Overview

A collection type is a tenant-level record that names a kind of collection and carries its rules.
It holds a name, an icon and a color, the item kinds and media types it accepts, whether an asset
may appear only once, one Schema block that describes the collection's metadata, and the
[actions](actions.md) offered in three interface slots. Every collection has a type, set at
creation and never changed. Schema owns the block's fields and versions. The type stores only a
reference to the block and never copies a field.

## Rules and behaviour

### The type record

| Field | Meaning |
|---|---|
| `typeId` | Up to 128 characters of letters, digits, `.`, `_` and `-`, starting with a letter or digit. Fixed at creation. |
| `name`, `description` | At most 255 and 2,000 characters. |
| `icon`, `color` | A short token of at most 64 characters. |
| `allowedItemKinds` | A list of `asset`, `asset_segment` and `entity`. An empty list allows every kind. |
| `allowedMediaTypes` | At most 20 lower-case media types such as `audio`. An empty list allows every type. |
| `noDuplicateAssets` | True when an asset, with all its segments, may appear once per collection. |
| `versioned` | Reserved. Setting it true fails with `NOT_SUPPORTED`. |
| `block` | `{namespace, major}` of a Schema block of scope `collection`, or absent. |
| `actions` | The `toolbar`, `itemMenu` and `bulkBar` slots. |
| `isSystem`, `version` | Whether the type is a system type, and the counter that `expectedVersion` checks. |

### The default type

The system type `default` has the name "Default", no block and no rules. The service creates it
for a tenant on first use, with a conditional put, when a collection is created with it or when the
types are listed or read. Two concurrent first uses both succeed and neither overwrites an edit. A
system type cannot be changed or deleted (`COLLECTION_TYPE_IMMUTABLE`), and no other type may take
the id `default`.

### Managing types

- **Create.** `POST /collection-types` takes `typeId` and `name`, and optionally the other fields.
  It answers 201. An id that exists fails with `COLLECTION_TYPE_CONFLICT`. A block that Schema does
  not know, that is not of scope `collection`, or that has no such published major fails with
  `TYPE_BLOCK_INVALID`.
- **Update.** `PATCH /collection-types/{typeId}` takes `expectedVersion` and any field except
  `typeId`. A null clears `icon`, `color`, `block` or `actions`. A stale version fails with `VERSION_CONFLICT`. A block
  may rise to a newer major in the same namespace and never fall (`TYPE_BLOCK_MAJOR_LOWERED`).
  Binding a block, replacing it with another namespace or removing it fails with
  `COLLECTION_TYPE_IN_USE` while any collection uses the type, because it would change what every
  collection's metadata means.
- **Delete.** `DELETE /collection-types/{typeId}` removes a user type. It fails with
  `COLLECTION_TYPE_IN_USE` when the collections index holds a collection of the type. The check is
  a count on the index, never a scan, and it counts deleted collections until they are purged. The
  index lags the table by about a second.
- **Read.** `GET /collection-types` lists the tenant's types by name, with `limit` (100 by default,
  200 at most) and `cursor`. `GET /collection-types/{typeId}` returns one or
  `COLLECTION_TYPE_NOT_FOUND`. `GET /collection-types/{typeId}/schema` returns the compiled JSON
  Schema of the block (`?major=` selects an older major) for a form, with the namespace, major and
  content hash, or a null `schema` for a type with no block.

The type routes use their own permissions, `collection-types:*`, which are separate from ordinary
collection rights.

### Metadata and the block

A collection's `metadata` is checked whenever a collection is created, updated or upgraded.

- A type with no block takes no metadata. A non-empty object fails with
  `METADATA_VALIDATION_FAILED`.
- A type with a block takes metadata that satisfies the block's compiled schema. The service reads
  the block from Schema by namespace, requires scope `collection`, reads the compiled artifact for
  the major, and validates locally with a JSON Schema 2020-12 validator. A failure reports up to
  20 errors, each with its path and message, and the total as `errorCount`.
- A collection stores the major it was created with in `block_major`. An update validates against
  that major, never a newer one. A built validator is reused for 60 seconds, keyed by the schema's
  content hash, and at most 64 are kept.
- `POST /collections/{id}/upgrade-type` takes `major` and an optional `expectedVersion`. It needs
  the `editor` level. The major must be newer than the collection's (`TYPE_MAJOR_NOT_NEWER`) and at
  most the type's own (`TYPE_MAJOR_BEYOND_TYPE`), the type must have a block (`TYPE_HAS_NO_BLOCK`),
  and the collection's metadata must satisfy the newer major.
- Metadata is at most 64 KiB (`METADATA_TOO_LARGE`).

### Item rules

A type decides which items a person may add by hand. The checks run on every add and are described
with the add call in [items](membership.md): `allowedItemKinds`, `allowedMediaTypes` and
`noDuplicateAssets`. The media type of an asset comes from Assets, in batches of 100.

## Interfaces

| Route | Permission |
|---|---|
| `GET /collection-types` | `collection-types:list` |
| `POST /collection-types` | `collection-types:create` |
| `GET /collection-types/{typeId}` | `collection-types:read` |
| `GET /collection-types/{typeId}/schema` | `collection-types:read` |
| `PATCH /collection-types/{typeId}` | `collection-types:update` |
| `DELETE /collection-types/{typeId}` | `collection-types:delete` |
| `POST /collections/{id}/upgrade-type` | `collections:update` |

The routes are in [API](api.md). The service reads Schema over signed calls as
`collections-service`, with the capability `schemas:read`. The blocks themselves are managed in
the [Schema service](../schema/overview.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_TYPE_NOT_FOUND` | 404 | The type does not exist. |
| `COLLECTION_TYPE_CONFLICT` | 409 | A type with the id exists. |
| `COLLECTION_TYPE_IMMUTABLE` | 409 | A change or delete of a system type, or a create with the id `default`. |
| `COLLECTION_TYPE_IN_USE` | 409 | A delete, or a block bind, replace or removal, while collections use the type. |
| `VERSION_CONFLICT` | 409 | `expectedVersion` is stale. |
| `TYPE_BLOCK_INVALID` | 400 | The block is unknown, not of scope `collection`, has no such major, or compiles to an invalid schema. |
| `TYPE_BLOCK_MAJOR_LOWERED` | 400 | An update would lower the block's major. |
| `INVALID_ACTION` | 400 | An action does not follow the rules in [actions](actions.md). |
| `NOT_SUPPORTED` | 400 | `versioned` is set to true. |
| `METADATA_VALIDATION_FAILED` | 400 | Metadata does not satisfy the block, or a type with no block receives metadata. |
| `METADATA_TOO_LARGE` | 400 | Metadata exceeds 64 KiB. |
| `TYPE_HAS_NO_BLOCK`, `TYPE_MAJOR_NOT_NEWER`, `TYPE_MAJOR_BEYOND_TYPE` | 400 | An upgrade that the type or the collection's major does not allow. |
| `VALIDATION_ERROR` | 400 | A field of the type is invalid. |

## Limits

| Limit | Value |
|---|---|
| Type id | 128 characters |
| Name | 255 characters |
| Description | 2,000 characters |
| Icon and color | 64 characters |
| Allowed media types | 20 |
| Actions per slot | 10 |
| Metadata | 64 KiB |
| Reported metadata errors | 20 |
| Validator cache | 60 seconds, 64 validators |

## Related

- [Overview](overview.md)
- [Actions](actions.md)
- [Items and ordering](membership.md)
- [Data model](data-model.md)

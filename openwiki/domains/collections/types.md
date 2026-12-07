---
type: Domain Topic
title: Collections types
description: What a collection type is, how the default type is created, how custom types are managed, and which type fields the service stores without applying them.
status: draft
owners:
- media-platform
sources:
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-manage-rules-and-types
  title: backend/src/collections/api/routes/manage_rules_and_types.py
  resource: ../../../backend/src/collections/api/routes/manage_rules_and_types.py
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
- id: collections-api-models
  title: backend/src/collections/api/models.py
  resource: ../../../backend/src/collections/api/models.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
---

# Collections types

## Overview

A collection type is a tenant-level record that names a kind of collection and carries a few
presentation and metadata settings. Every collection has a type, set at creation and never changed.
The service ships one type, `default`.

## Rules and behaviour

- **The default type.** `default` is a system type with the name "Default" and the icon `folder`.
  The service creates it for a tenant on first use: when a collection is created with it, or
  when the types are listed. The creation is conditional, so two concurrent first uses both
  succeed.
- **Custom types.** `POST` `/collection-types` takes a `typeId` (up to 128 characters), a `name`
  (up to 255 characters) and optionally `description`, `icon`, `color`, `schemaId`,
  `allowedAssetTypes` and `defaultMetadata`. An id that already exists fails with `NAME_CONFLICT`.
  A custom type has `is_system` false.
- **Update.** `PUT` `/collection-types/{typeId}` changes any of the settings. It cannot clear a
  setting, because the route drops fields sent as null. A system type cannot be updated, and the
  call fails with `VALIDATION_ERROR`.
- **Delete.** `DELETE` `/collection-types/{typeId}` removes a custom type. A system type cannot be
  deleted. The service reads the tenant's active collections, page by page, and fails with
  `COLLECTION_TYPE_IN_USE` when one uses the type. A soft-deleted collection does not count, so a
  type can be deleted while a deleted collection still names it.
- **Reads.** `GET` `/collection-types` returns every type of the tenant, sorted by name, in one
  response. `GET` `/collection-types/{typeId}` returns one, or `COLLECTION_TYPE_NOT_FOUND`.
- **Use at creation.** `POST` `/collections` with a type that does not exist fails with
  `COLLECTION_TYPE_NOT_FOUND`. The type decides nothing else about the new collection: the
  service does not apply `defaultMetadata`, does not check `metadata` against the type's schema,
  and does not restrict the item kinds by `allowedAssetTypes`. It stores the values as sent.
- **Events.** Create, update and delete emit `CollectionTypeCreated`, `CollectionTypeUpdated` and
  `CollectionTypeDeleted`.
- **Permissions.** The route permissions are those of ordinary collection operations, so any
  caller who holds `collections:create`, `collections:update` or `collections:delete` manages types.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/collection-types` | `collections:list` |
| `POST` `/collection-types` | `collections:create` |
| `GET` `/collection-types/{typeId}` | `collections:read` |
| `PUT` `/collection-types/{typeId}` | `collections:update` |
| `DELETE` `/collection-types/{typeId}` | `collections:delete` |

The routes are in [API](api.md). The Config service has its own `GET` `/config/collection-types` route. It reads the Config
service's repository, not this service's records.

## Limits

| Limit | Value |
|---|---|
| Type id | 128 characters |
| Name | 255 characters |
| Description | 2,000 characters |
| Icon | 64 characters |
| Color | 32 characters |
| Schema id | 256 characters |

## Related

- [Overview](overview.md)
- [Data model](data-model.md)

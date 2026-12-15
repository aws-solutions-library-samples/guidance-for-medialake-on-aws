---
type: Domain Topic
title: Schema blocks
description: "How blocks are created, edited, copied and governed: namespace, plane and scope, presentation, display-name history, status and instance-metadata configuration."
status: draft
owners:
- media-platform
sources:
- id: blocks-routes
  title: backend/src/schema/api/routes/blocks.py
  resource: ../../../backend/src/schema/api/routes/blocks.py
- id: records
  title: backend/src/schema/domain/records.py
  resource: ../../../backend/src/schema/domain/records.py
- id: vocabulary
  title: backend/src/schema/domain/vocabulary.py
  resource: ../../../backend/src/schema/domain/vocabulary.py
- id: presentation
  title: backend/src/schema/domain/presentation.py
  resource: ../../../backend/src/schema/domain/presentation.py
- id: namespace
  title: backend/src/schema/domain/namespace.py
  resource: ../../../backend/src/schema/domain/namespace.py
- id: preconditions
  title: backend/src/schema/api/preconditions.py
  resource: ../../../backend/src/schema/api/preconditions.py
- id: lifecycle-contract
  title: contracts/schema/lifecycle.json
  resource: ../../../contracts/schema/lifecycle.json
---

# Schema blocks

## Overview

A block is a reusable set of fields with a stable identifier. The block record holds identity,
status and presentation. The fields live in the block's majors; see [lifecycle](lifecycle.md). The
`namespace` is the identity that other services use: stored metadata, grants, mapping paths and the
`_block` stamp are all built from it, so it never changes.

## Rules and behaviour

### Plane and scope

A block has a plane and a scope. Both are fixed at creation. `POST /schemas/blocks` accepts only
these pairs.

| Scope | Planes |
|---|---|
| `asset` | `asset`, `segment` |
| `representation` | `asset` |
| `entity` | `asset` |
| `collection` | `asset` |
| `relationship` | `asset` |

Any other pair is `422`. A `collection` block is the metadata definition of a
[collection type](../collections/types.md): the type names the block's namespace and a major, and
Collections validates a collection's `metadata` against the compiled artifact of that major. It has
no content document, so it adds nothing to a content index. A representation block describes one rendition of an asset, and its
values are read out of the file. A segment-plane block stores values anchored to a span of an
asset's timeline, and its majors carry a granularity policy.

An `entity` or `relationship` block needs a namespace of the form `entity.{kebab-name}` or
`relationship.{kebab-name}`, with the qualifier equal to the scope. Any other namespace is
`SCHEMA-069`. Namespaces of the other scopes are free-form.

### Creating a block

`POST /schemas/blocks` needs `schemas:create`. The body names `namespace` and `plane`. It may name
`blockId`, `scope` (default `asset`), `displayName` (default the namespace), `description`,
`isOutputContract`, `extensionSlot`, `presentation` and `variantOf`.

- A block starts `active` with `latestMajor` 0 and no fields.
- A supplied `blockId` follows the identifier rules in [fields](fields.md). A caller with
  platform authority who supplies one creates a system block.
- The service claims the namespace before it writes the block. A namespace already claimed in the
  tenant, or owned by the platform, is `409` `SCHEMA-043`.
- `extensionSlot` has three states. When the key is absent the slot is `ext`, or sealed for an
  output contract. A `null` seals the block. A string names the slot. A tenant extends a system
  block only through its slot.
- `variantOf` names a canonical block and a method. The canonical block must exist, share the
  plane and scope, and not itself be a variant.

A block that is an output contract declares what a producer may emit. It is sealed against
extension by default.

### Editing a block

`PATCH /schemas/blocks/{blockId}` needs `schemas:update`. It changes `displayName`, `description`,
`presentation` and `status`. A body that names `namespace`, `plane`, `blockId`, `origin`,
`ownerTenantId` or `isOutputContract` is `422` `SCHEMA-044`.

- A tenant that edits a system block receives `403` `SCHEMA-007`.
- The request may carry `If-Match`. A value that does not match the `ETag` of `GET` is `412`
  `SCHEMA-060`. When it is sent, the write also conditions on the stored revision. Without it, the
  last writer wins.
- A presentation is merged: only the keys that the request names are replaced.
- A new `displayName` writes a `NAMEREV#` row in the same transaction as the block.
- A `status` change must follow the block lifecycle below. The write records `BlockDeprecated` or
  `BlockArchived`. A change of presentation records `BlockPresentationUpdated`.

The response carries the new `ETag`. `GET /schemas/blocks/{blockId}` returns the block, its
`resolvableMajor` and an `ETag`.

### Block status

```mermaid
stateDiagram-v2
    [*] --> active
    active --> deprecated : deprecate
    deprecated --> archived : archive
    archived --> [*]
```

The diagram shows the block lifecycle in `contracts/schema/lifecycle.json`. A deprecated or
archived block accepts no new majors (`SCHEMA-064`). The majors of the block keep their own
lifecycle.

The contract requires every major to be archived before a block is archived, and names
`schemas:deprecate` and `schemas:archive` for the two transitions. The route checks only that the
transition is legal, and it needs `schemas:update`, as `PATCH` does for every attribute. A
transition that the lifecycle does not allow is `422` `SCHEMA-059`.

### Presentation

A presentation holds how clients draw the block.

| Keys | Scopes |
|---|---|
| `group`, `groupOrder`, `order`, `icon`, `color`, `levels`, `colorBy` | Every scope |
| `pluralDisplayName`, `titleField`, `subtitleField`, `thumbnailField`, `listColumns`, `facetOrder` | `entity` and `collection` only; any other scope is `SCHEMA-026` |

The payload model is closed, so an unknown key or a value over a bound is `422`
`SCHEMA_VALIDATION_ERROR`. Strings are at most 256 characters, a
field pointer at most 128, a list at most 32 entries, `levels` at most 64 entries, and the whole
payload at most 32 KiB.

A pointer field names a field of the block by its wire name. On `PATCH`, the service checks each
pointer against the union of the latest active major and the latest draft major, and skips the
check when the block has no majors. Publishing checks the pointers against the published major.
`facetOrder` is stored and validated, and no service reads it.

### Reading by namespace

| Route | Behaviour |
|---|---|
| `GET /schemas/blocks/by-namespace/{namespace}` | The block at the namespace in the tenant, or the system catalog. |
| `GET /schemas/blocks/by-namespace/{namespace}/config` | The block's config and the facts a caller that holds only a namespace needs. |

Both need `schemas:read`. The config response has `versioningEnabled`, `promotionPolicy`,
`aliasPolicy`, `blockId`, `namespace`, `displayName`, `scope`, `status`, `grain`, `activeMajor`,
`resolvableMajor` and `granularity`.

- `grain` is `segment` for a segment-plane block and `whole` for an asset-plane block.
- `activeMajor` is the highest active major, or null. A client reads null as a withdrawn type.
- `resolvableMajor` is the highest active major, or else the highest deprecated major, or null
  when every major is a draft or archived.
- `granularity` is the policy of the resolvable major, or null. A failure to read the majors
  yields nulls and does not fail the request.
- An `If-None-Match` equal to the response `ETag` returns `304`.

A block with no stored config answers `200` with the defaults, so that a `404` always means that
the namespace does not exist.

### Block config

`GET /schemas/blocks/{blockId}/config` returns `versioningEnabled`, `promotionPolicy` and
`aliasPolicy`, with an `ETag` and `304` support. `PATCH` needs `schemas:update` and an `If-Match`
header, and it accepts the three keys, each optional. A missing header is `428` `SCHEMA-061`, a
weak validator (`W/`) is also `428`, and a stale one is `412` `SCHEMA-060`. The value `*` matches
any `ETag`. The write conditions on the stored `revision`.

Changing `versioningEnabled` or `promotionPolicy.writeMode` also needs the tenant-plane
`schemas:admin` permission, or the request is `403` `SCHEMA-007`. The combination
`versioningEnabled: false` with `writeMode: review` is `422` `SCHEMA-026`.

The config governs instance metadata: whether values are versioned, and whether a write is
applied directly, gated or held for review. It does not touch the lifecycle of the block's
majors. `aliasPolicy` is stored and nothing reads it.

### Name history and copies

A block records every display name in a revision row. `GET /schemas/blocks/{blockId}/name-history`
lists them, oldest first, with `supersededBy` or `supersedes` when the block was copied. The
[name-history relay](events.md#name-history) announces each row.

`POST /schemas/blocks/{blockId}/copy` needs `schemas:create`. Because a namespace cannot be
renamed, a copy creates a new tenant block at a new namespace.

1. The new block takes the source's plane, scope, description, presentation, extension slot and
   variant link, and a display name from the request or the source.
2. The source's latest major is copied as draft major 1 of the new block. A source with no major
   copies no draft, and `draftMajor` is null.
3. The source records `supersededBy`. A source that is `active` becomes `deprecated`, and the
   write records `BlockDeprecated`.

The caller must be allowed to edit the source, so a copy of a system block needs platform
authority. `copyData: true` is `422`. A namespace equal to the source's, or a source that has been copied, is
`422`. A namespace that is taken or platform-owned is `409` `SCHEMA-043`. A new `entity.` or
`relationship.` namespace in a bad form is `422` `SCHEMA-069`. The response is `201` with `block`, `draftMajor`, `superseded` and a `review` note that says
the service does not change the pipelines and grants that name the old namespace.

### Listing blocks

`GET /schemas/blocks` accepts `status`, `plane`, `scope` and `origin`, each comma-separated. Values
within a parameter are alternatives, and parameters combine with AND. `search` matches a substring
of the namespace or display name. `sort` is `namespace`, `displayName`, `status` or `latestMajor`.
Every item carries `resolvableMajor`.

## Interfaces

| Route | Permission |
|---|---|
| `GET /schemas/blocks`, `GET /schemas/blocks/{blockId}` | `schemas:read` |
| `POST /schemas/blocks` | `schemas:create` |
| `PATCH /schemas/blocks/{blockId}` | `schemas:update` |
| `GET /schemas/blocks/by-namespace/{namespace}` and `.../config` | `schemas:read` |
| `GET`, `PATCH /schemas/blocks/{blockId}/config` | `schemas:read`, `schemas:update` |
| `GET /schemas/blocks/{blockId}/name-history` | `schemas:read` |
| `POST /schemas/blocks/{blockId}/copy` | `schemas:create` |
| `GET /schemas/blocks/{blockId}/dependents` | `schemas:read`; see [profiles](profiles.md) |

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA-007` | 403 | A system block is edited without platform authority, or a config transition lacks `schemas:admin`. |
| `SCHEMA-026` | 422 | A type-default presentation key on a scope that does not allow it, or versioning off with review mode. |
| `SCHEMA-043` | 409 | The namespace is already claimed. |
| `SCHEMA-044` | 422 | An immutable attribute was submitted on `PATCH`. |
| `SCHEMA-059` | 422 | The status transition is not legal. |
| `SCHEMA-060` | 412 | `If-Match` does not match. |
| `SCHEMA-061` | 428 | `If-Match` is missing on a block-config `PATCH`. |
| `SCHEMA-066` | 422 | The partition holds more blocks than a list can read. |
| `SCHEMA-069` | 422 | An entity or relationship namespace has the wrong form. |

## Limits

| Limit | Value |
|---|---|
| Presentation payload | 32 KiB |
| Presentation string, pointer | 256 characters, 128 characters |
| Presentation list, `levels` | 32 entries, 64 entries |
| Blocks read for one list | 2000 for a tenant, 500 for the system catalog |

## Related

- [Overview](overview.md)
- [Fields](fields.md)
- [Lifecycle](lifecycle.md)
- [Profiles and composition](profiles.md)
- [Events](events.md)

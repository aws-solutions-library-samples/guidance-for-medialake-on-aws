---
type: Domain Topic
title: Node blocks
description: How the Nodes service stores, derives, saves, updates and deletes blocks, the named
  subgraphs that a pipeline author places on the canvas as one unit.
status: draft
owners:
- media-platform
sources:
- id: nodes-blocks-domain
  title: backend/src/nodes/domain/blocks.py
  resource: ../../../backend/src/nodes/domain/blocks.py
- id: nodes-blocks-routes
  title: backend/src/nodes/api/routes/blocks.py
  resource: ../../../backend/src/nodes/api/routes/blocks.py
- id: nodes-block-repository
  title: backend/src/nodes/infra/block_repository.py
  resource: ../../../backend/src/nodes/infra/block_repository.py
- id: nodes-block-seeding
  title: backend/src/nodes/workers/seed_catalog/block_seeding.py
  resource: ../../../backend/src/nodes/workers/seed_catalog/block_seeding.py
- id: nodes-events
  title: backend/src/nodes/domain/events.py
  resource: ../../../backend/src/nodes/domain/events.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Node blocks

## Overview

A block is a named group of at least two connected nodes. It captures the members, the edges
between them and the `{{nodes.<alias>.output.…}}` references that cross those edges, so that an
author can place the whole group at once. A block is authoring vocabulary. Placing one adds
ordinary nodes to the canvas, and the pipeline compiles them as if the author had placed them one
at a time. A placed member records the block it came from.

A block is a sibling of a preset: it has a `system` or `tenant` origin, the same partition split,
and the same tombstone rule.

## Rules and behaviour

### Shape

- A block has an id, a name, a description, an icon, tags and a category.
- A block has `members`. Each member names a node type, an exact node version (a block is a
  snapshot, not a range), an alias, a label, a position relative to the block's origin, a
  configuration and optional face overrides. The alias matches `^[a-z][a-z0-9_]{0,31}$`. Other
  members' parameters address a member by its alias.
- A block has `edges`. Each edge joins two members, by member id and handle name. An edge that
  leaves the block is not part of it.
- A block has `inputs` and `outputs`, the ports it leaves open. The service derives them and never
  accepts them from a client.
- A block may carry `presets`: named sets of settings for its members, keyed by member id. Each
  member entry may reference a node preset (with an optional pinned version) and may add a partial
  `configuration` overlay. The overlay may not contain a `{{nodes.…}}` reference, because a block
  preset changes settings and never wiring.
- A block carries `revision`, `version`, `deprecated`, `deleted`, `deleted_at`, `created_by`,
  `created_at`, `updated_at` and, for a system block, `translations` by locale.

### Invariants

A block is valid only when:

- it has from 2 to 40 members;
- member ids are unique, and member aliases are unique;
- every edge joins two members of the block;
- block preset ids are unique within the block and match `^[a-z0-9][a-z0-9-]{0,63}$`;
- every member a block preset names is a member of the block;
- the name is non-empty after trimming and at most 80 characters, and the description is at most
  400 characters.

### Ports

The service derives what a block needs and what it gives from its members' catalog handles.

- An input handle with no internal edge into it is a **need**, except a handle of kind `trigger`,
  because a block does not start a pipeline.
- An output handle with no internal edge out of it is a **give**, except a handle of kind
  `error`, because a failure path is not a result.
- The handles of a member come from the catalog version the member pins. See the handle
  contract in [catalog](catalog.md#handles).

### Saving

`POST /nodes/blocks` saves a selection as a tenant block.

- Every member must name a node version that exists in the catalog. Otherwise the route fails with
  `422` `BLOCK_002_UNKNOWN_MEMBER`, listing the missing `nodeType@version` values.
- The route re-bases positions so that the top-left corner of the members' bounding box is the
  origin. A block can then be dropped at any point.
- The route derives `inputs` and `outputs` against the catalog.
- The block id is the lower-cased name reduced to `a-z0-9` runs joined by hyphens, truncated to 40
  characters, followed by `-` and 8 hexadecimal characters.
- The write is a conditional put in the caller's partition. A duplicate id fails with `409`
  `BLOCK_003_CONFLICT`.
- The route publishes `BlockCreated` and returns `201`. A failure to publish is logged and does not
  fail the request.
- Request bodies accept camelCase and snake_case field names. Unknown fields are ignored.

### Reading

- `GET /nodes/blocks` returns the system blocks and the caller's own blocks, system blocks first,
  then by name without regard to case. Tombstones are excluded. Deprecated blocks are excluded
  unless `includeDeprecated` is `true`.
- `GET /nodes/blocks/{blockId}` reads the caller's partition first and the shared partition second.
  It returns a tombstone with `deleted: true`, so that provenance can show a deleted block by name.
- Responses return `configuration`, `faceOverrides` and `translations` verbatim, because their keys
  are manifest field names and text paths.

### Updating

`PATCH /nodes/blocks/{blockId}` changes a tenant block. A system block fails with `403`
`BLOCK_004_IMMUTABLE`.

- Every field is optional: `name`, `description`, `icon`, `tags`, `category`, `members`, `edges`,
  `presets` and `expectedRevision`.
- Supplying `members` replaces the block's contents. `edges` can be sent only together with
  `members`, and a request with `edges` and no `members` fails validation. A request with `members`
  and no `edges` replaces the block's edges with none. The route repeats the checks of a save: member
  existence, position re-basing and port derivation.
- When `members` is replaced, the block keeps an existing preset only when every member that
  preset names still exists. Supplying `presets` replaces the list wholesale.
- The route validates the merged record against the invariants above. A violation fails with `422`
  `BLOCK_005_INVALID`.
- The write replaces the whole record and increments `revision`. With `expectedRevision`, a
  mismatch fails with `409` `BLOCK_003_CONFLICT`. A missing or tombstoned block fails with
  `BLOCK_001_NOT_FOUND`.
- The route publishes no event.

### Deleting

`DELETE /nodes/blocks/{blockId}` tombstones a tenant block with a conditional write and returns
`{blockId, deleted: true}`. A system block fails with `BLOCK_004_IMMUTABLE`, and an absent or
already deleted block with `BLOCK_001_NOT_FOUND`. The route publishes `BlockDeleted`. The service
has no route that restores a block.

### System blocks

The seeder writes system blocks from the shipped catalog; see [seeding](seeding.md#blocks). A
system block has no owner tenant, is versioned like a node, and carries translations. API writes
cannot change it.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `GET /nodes/blocks` | `nodes:read` | List system blocks and the caller's blocks. |
| `GET /nodes/blocks/{blockId}` | `nodes:read` | Read one block, including a tombstone. |
| `POST /nodes/blocks` | `nodes:update` | Save a selection as a tenant block. |
| `PATCH /nodes/blocks/{blockId}` | `nodes:update` | Update a tenant block. |
| `DELETE /nodes/blocks/{blockId}` | `nodes:update` | Tombstone a tenant block. |

Block writes are scoped to the caller's tenant. The reference is [API](api.md). The events are
`BlockCreated` and `BlockDeleted`; see [events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `BLOCK_001_NOT_FOUND` | 404 | The block does not exist, is tombstoned (for update and delete), or vanished between a read and a write. |
| `BLOCK_002_UNKNOWN_MEMBER` | 422 | A member names a node version that is not in the catalog. |
| `BLOCK_003_CONFLICT` | 409 | The generated id exists, or `expectedRevision` differs from the stored revision. |
| `BLOCK_004_IMMUTABLE` | 403 | An update or delete of a system block. |
| `BLOCK_005_INVALID` | 422 | The updated block violates a block invariant. |

## Limits

| Limit | Value |
|---|---|
| Members per block | 2 to 40 |
| Alias length | 1 to 32 characters |
| Name length | At most 80 characters |
| Description length | At most 400 characters |
| Block preset id length | 1 to 64 characters |

## Related

- [Presets](presets.md)
- [Catalog](catalog.md)
- [Seeding](seeding.md)
- [Events](events.md)

---
type: Domain Topic
title: Node presets
description: How the Nodes service stores, versions, searches and governs node presets of the
  system, platform and tenant origins.
status: draft
owners:
- media-platform
sources:
- id: nodes-presets-domain
  title: backend/src/nodes/domain/presets.py
  resource: ../../../backend/src/nodes/domain/presets.py
- id: nodes-version-ranges
  title: backend/src/nodes/domain/version_ranges.py
  resource: ../../../backend/src/nodes/domain/version_ranges.py
- id: nodes-presets-routes
  title: backend/src/nodes/api/routes/presets.py
  resource: ../../../backend/src/nodes/api/routes/presets.py
- id: nodes-preset-repository
  title: backend/src/nodes/infra/preset_repository.py
  resource: ../../../backend/src/nodes/infra/preset_repository.py
- id: nodes-preset-search-gateway
  title: backend/src/nodes/infra/preset_search_gateway.py
  resource: ../../../backend/src/nodes/infra/preset_search_gateway.py
- id: nodes-preset-search-mappings
  title: backend/src/nodes/infra/preset_search_mappings.py
  resource: ../../../backend/src/nodes/infra/preset_search_mappings.py
- id: nodes-search-indexer
  title: backend/src/nodes/workers/nodes_search_indexer
  resource: ../../../backend/src/nodes/workers/nodes_search_indexer
- id: nodes-construct
  title: infra/constructs/domain/nodes_service.py
  resource: ../../../infra/constructs/domain/nodes_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Node presets

## Overview

A preset is a named configuration for one node. A pipeline author applies a preset to a node
instance on the canvas; the preset leaves no runtime footprint, because the instance keeps a copy
of the configuration. A preset records the node version it was authored against and a version
range that says which node versions it applies to. The service validates a preset's configuration
against the configuration schema of its target version, with `required` checks lifted for a
partial preset.

## Rules and behaviour

### Origins

| Origin | Author | Mutable | Versioned | Visible to |
|---|---|---|---|---|
| `system` | The seeder, from the shipped catalog | Governance fields only | Yes, immutable versions | Every tenant |
| `platform` | A platform administrator through the API | Governance fields only | Yes, immutable versions | Every tenant |
| `tenant` | A tenant user | Yes, with an optimistic revision | No | The owning tenant |

- System and platform presets live in the shared partition `SYSTEM#NODES`. Each has a latest
  pointer row, `PRESET#{nodeId}#{presetId}`, and one immutable row per published version,
  `PRESET#{nodeId}#{presetId}#VERSION#{semver}`.
- A tenant preset is one row in the caller's partition `TENANT#{tenantId}#NODES` with `revision`
  starting at 0.
- Writes to the shared plane need a platform capability: one of `platform.nodes:manage`,
  `platform.nodes:*` or `platform:*`. A tenant `*:*` grant does not satisfy it.
- No API write creates a `system` preset. A `scope` of `system` in a create request fails request
  validation.

### Identity

- A new preset's id is the lower-cased name reduced to `a-z0-9` runs joined by hyphens, truncated
  to 40 characters, followed by `-` and 8 hexadecimal characters.
- The id `__default__` is reserved for the synthesized `Default` preset.

### Version binding

A preset stores `node_version_range` and `target_node_version`.

- `target_node_version` is the exact node version the configuration was validated against.
- `node_version_range` is one of: `*` (every version), an exact version, a caret range, or a
  space-separated set of comparators (`>`, `>=`, `<`, `<=`, `=`) that must all hold. A caret range
  `^X.Y.Z` accepts versions from `X.Y.Z` below the next major. For major 0, `^0.Y.Z` accepts versions below
  `0.(Y+1).0`, and `^0.0.Z` accepts only `0.0.Z`.
- A range or version that cannot be parsed matches nothing. An empty range matches everything.
- When a create, save-from-instance or publish request omits `nodeVersionRange`, the service uses
  `^{targetNodeVersion}`. A caller who means every version sends `*`.

### The Default preset

When a list request names a node version, the service builds a read-only preset from that version's
default parameter values and places it first. The preset is absent when the node version does not exist. It has id `__default__`, origin `system`, the name
`Default`, and is never stored, edited or deleted. A copy or a read of `__default__` by id fails
with `PRESET_002_NOT_FOUND`.

### Listing for one node

`GET /nodes/{nodeId}/presets` and `GET /nodes/{nodeId}/versions/{version}/presets` merge the
shared presets of the node with the caller's own tenant presets by two partition queries.

- Deprecated presets are excluded unless `includeDeprecated` is `true`.
- Tombstoned presets are always excluded.
- With a node version (the path parameter, or `nodeVersion` on the first route), the service keeps
  only presets whose range the version satisfies, and prepends the `Default` preset.

### The library

`GET /nodes/presets` lists presets across nodes for the caller.

| Parameter | Meaning |
|---|---|
| `scope` | `mine` (the caller's own presets, the default), `shared` (system and platform presets) or `all` (both). Any other value is read as `mine`. |
| `search` | Text query over name (weight 3), tags (weight 2), description and node id, with automatic fuzziness. |
| `nodeId` | Comma-separated node ids, any of which may match. |
| `origin` | Comma-separated origins. |
| `tags` | Comma-separated tags, all of which must match. |
| `sort_by` | `name` (the default), `updated_at`, `created_at`, `origin`, `node_id` or `revision`. An unknown value is read as `name`. |
| `sort_order` | `asc` (the default) or `desc`. |
| `includeDeprecated` | Includes deprecated presets when `true`. |
| `pageSize`, `cursor` | Page size from 1 to 100, 50 by default, and the opaque cursor. The aliases `page_size` and `next_cursor` are accepted. |

`GET /nodes/presets/facets` returns the distinct node ids, origins and tags across the presets the
caller may see, with a count per value. It accepts `scope`. It counts deprecated presets and
excludes tombstoned ones. The service returns at most 200 node values, 10 origins and 200 tags.

#### Search and the library

The library and the facets read the `nodes-presets` index, not the table.

- **Visibility.** Every query carries a mandatory filter: the preset's owner is the caller's
  tenant, or its origin is `system` or `platform`. `scope` selects one half of that filter and
  cannot widen it. A caller with no tenant is limited to shared presets.
- **Tombstones.** Every query excludes presets flagged `deleted`.
- **Paging.** Results sort by the requested field and then by a unique document key, so rows that
  tie on the requested field neither repeat nor disappear across pages. The service returns a
  cursor only when the page is full. A cursor that cannot be decoded, or that does not have one
  value per sort clause, is discarded and the first page is returned. A cursor must be sent with
  the same `sort_by` and `sort_order` that produced it.
- **Search unavailable.** When OpenSearch fails, `GET /nodes/presets` reads one table partition
  instead: the caller's partition, or the shared partition for `scope=shared`. The result is
  unsearched and unsorted, the `nodeId`, `origin` and `tags` filters are ignored, `scope=all` returns only the caller's own presets, and the response
  carries `meta.summary` with `degraded: true` and `reason: SEARCH_UNAVAILABLE`. An invalid cursor
  on this path fails with `PRESET_004_INVALID_CURSOR`. The facets route returns empty axes.
- **Index missing.** When the index does not exist, the library returns an empty page.

#### The index projection

The `nodes-presets` index is a projection of the table, kept by the preset indexer worker.

- The indexer reads the table stream. It indexes only preset pointer rows, those whose sort key
  starts with `PRESET#` and does not contain `#VERSION#`. Node rows, block rows and version rows
  are skipped.
- An insert or modify writes the document, including presets flagged `deleted`. A remove deletes
  the document. Removes occur only by time-to-live or direct deletion; the API soft-deletes.
- The document id is the partition key and sort key joined by `#`, so a tenant's copy of a preset
  and the system preset it was copied from stay separate.
- A preset's `configuration` and `translations` are stored in the document but not indexed.
  Strings that no explicit mapping covers map to `keyword`. The index has 1 shard, 1 replica and a
  1-second refresh interval.
- On its first invocation in a container, the indexer installs an index template and creates the
  index with the mapping when it is missing.
- The indexer reports failures per record, so the event source retries the failing record alone.
- **Rebuild.** Invoking the indexer with `{"action": "reindex"}` drops the index, recreates it and
  re-indexes every preset pointer row by scanning the table. The rebuild is not serialized with
  live writes. Searches during the drop return an empty page, and a stream event that lands during
  the scan can be overwritten by an older scanned row.

### Creating presets

- `POST /nodes/{nodeId}/presets` creates a preset with `scope` `tenant` (the default) or
  `platform`.
  - A `platform` scope requires a platform capability, otherwise `PRESET_001_PLATFORM_ADMIN_REQUIRED`.
  - The service validates `configuration` against the schema of `targetNodeVersion`. A missing
    version fails with `NODE_002_VERSION_NOT_FOUND`; an invalid configuration fails with `422`
    `PRESET_003_INVALID_CONFIGURATION`, with one detail per schema error.
  - A tenant preset is a conditional put. A platform preset writes version `1.0.0` and the pointer.
- `POST /nodes/{nodeId}/presets/from-instance` saves a configured node instance as a tenant preset.
  With `overwritePresetId`, the route updates that tenant preset in place, bumps its revision, and
  honours `expectedRevision`. The target must be a tenant preset of the caller, otherwise
  `PRESET_002_NOT_FOUND`. Without `expectedRevision` the overwrite is last write wins.
- `POST /nodes/{nodeId}/presets/{presetId}/copy` copies a system or platform preset into a new
  tenant preset named `{name} (copy)` unless the request gives a name. The copy records
  `copied_from` with the source origin, id and latest version. A source that is not a system or
  platform preset, including every tenant preset, fails with `PRESET_002_NOT_FOUND`, because the
  lookup reads only the shared partition.
- Request bodies use camelCase and refuse unknown keys.

### Updating presets

`PATCH /nodes/{nodeId}/presets/{presetId}` acts by origin.

| Origin | Allowed | Otherwise |
|---|---|---|
| `tenant` | `name`, `description`, `icon`, `nodeVersionRange`, `tags`, `configuration`, `partial` and `deprecated`, each when present. Every update bumps `revision`; `expectedRevision` makes it conditional. | A mismatch fails with `409` `PRESET_008_REVISION_CONFLICT`. `sunsetAt` or `sunsetNote` fails with `PRESET_015_SUNSET_NOT_APPLICABLE`. |
| `platform` | `deprecated` and the sunset fields, by a caller with a platform capability. | A caller without the capability fails with `PRESET_001_PLATFORM_ADMIN_REQUIRED`; a `configuration` fails with `PRESET_011_IMMUTABLE_CONFIGURATION`; a body that changes nothing allowed fails with the same code. |
| `system` | `deprecated` and the sunset fields, by a caller with a platform capability. | Any other caller or body fails with `PRESET_010_SYSTEM_READ_ONLY`. |

- A tenant update that carries `configuration` re-validates it against the schema of the preset's
  stored `target_node_version`, using the request's `partial` or the stored one.
- A tenant PATCH does not change `target_node_version`.
- **Sunset.** `sunsetAt` is an ISO 8601 date or datetime, and `sunsetNote` explains it. An empty
  `sunsetAt` clears both. A note without a date fails validation. A sunset is an announcement and
  is independent of `deprecated`; the date passing deprecates nothing.
- Setting `deprecated` to `true` on a system or platform preset publishes `NodePresetDeprecated`.
  A tenant update publishes `NodePresetUpdated` instead.

### Publishing versions

`POST /nodes/{nodeId}/presets/{presetId}/versions` publishes a new immutable version of a platform
preset and requires a platform capability.

- A system preset fails with `PRESET_010_SYSTEM_READ_ONLY`, and a preset that is not a system
  or platform preset, including every tenant preset, with `PRESET_002_NOT_FOUND`, because the lookup
  reads only the shared partition.
- The configuration is validated against `targetNodeVersion` (the request's, or the preset's).
- The version row is written once; an existing version fails with `409` `PRESET_012_VERSION_EXISTS`.
- The latest pointer moves only forward by version. The service reads the stored version, skips the
  move when the stored version is equal or newer, and otherwise writes conditionally on the value it
  read. It retries once when it loses a race, and then leaves the pointer for the next publish.
- `GET /nodes/{nodeId}/presets/{presetId}/versions` and the version-by-number route read the
  history of a system or platform preset. The list fails with `PRESET_005_NOT_VERSIONED` for a
  tenant preset, and a missing version fails with `PRESET_006_VERSION_NOT_FOUND`.

### Deleting and restoring

- `DELETE /nodes/{nodeId}/presets/{presetId}` tombstones a tenant preset by setting `deleted` and
  `deleted_at` in one conditional write. A repeat delete fails with `PRESET_002_NOT_FOUND`. A system
  or platform preset fails with `PRESET_013_NOT_DELETABLE`; the way to withdraw one is to
  deprecate it.
- `POST /nodes/{nodeId}/presets/{presetId}/restore` clears the tombstone, under the condition that
  it is set. Restoring a preset that is not deleted fails with `409` `PRESET_014_NOT_DELETED`, and a
  non-tenant preset with `PRESET_013_NOT_DELETABLE`.
- `GET /nodes/{nodeId}/presets/{presetId}` returns a tombstoned preset with `deleted: true`, so that
  a pipeline that recorded the preset still resolves it. No list or search returns a tombstone,
  and no update, copy or publish acts on one.
- The edge requires `nodes:update` for deletion and restore. The handler enforces that the preset
  is a tenant preset of the caller's tenant.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active : create, copy, seed
    active --> deprecated : PATCH deprecated true
    deprecated --> active : PATCH deprecated false
    active --> deleted : DELETE (tenant only)
    deprecated --> deleted : DELETE (tenant only)
    deleted --> active : restore
```

The diagram shows the lifecycle states of a preset pointer and the actions that move it between
them. A shared preset moves only between `active` and `deprecated`. A sunset announcement is a
separate attribute set on shared presets and does not change the state.

## Interfaces

| Route | Purpose |
|---|---|
| `GET /nodes/presets`, `GET /nodes/presets/facets` | The cross-node library and its filter values. |
| `GET /nodes/{nodeId}/presets`, `GET /nodes/{nodeId}/versions/{version}/presets` | Presets for one node. |
| `POST /nodes/{nodeId}/presets`, `POST /nodes/{nodeId}/presets/from-instance`, `POST /nodes/{nodeId}/presets/{presetId}/copy` | Create. |
| `GET`, `PATCH` and `DELETE /nodes/{nodeId}/presets/{presetId}`, `POST /nodes/{nodeId}/presets/{presetId}/restore` | Read, update, delete and restore. |
| `GET` and `POST /nodes/{nodeId}/presets/{presetId}/versions`, `GET /nodes/{nodeId}/presets/{presetId}/versions/{version}` | Version history and publication. |

The reference is [API](api.md). The events are `NodePresetCreated`, `NodePresetUpdated`,
`NodePresetVersionPublished`, `NodePresetDeprecated` and `NodePresetDeleted`; see
[events](events.md). Preset routes publish through a wrapper that logs a suppressed or failed
publication and never fails the request.

## Errors

| Code | Status | Condition |
|---|---|---|
| `PRESET_001_PLATFORM_ADMIN_REQUIRED` | 403 | A platform write by a caller without a platform capability. |
| `PRESET_002_NOT_FOUND` | 404 | The preset does not exist, was tombstoned, or vanished between a read and a write. A copy or a version publication of a tenant preset also answers it. |
| `PRESET_003_INVALID_CONFIGURATION` | 422 | The configuration does not validate against the target version's schema. |
| `PRESET_004_INVALID_CURSOR` | 400 | The cursor of the degraded library read does not decode. |
| `PRESET_005_NOT_VERSIONED` | 400 | Version history of a tenant preset. |
| `PRESET_006_VERSION_NOT_FOUND` | 404 | The preset version does not exist. |
| `PRESET_007_ALREADY_EXISTS` | 409 | The generated id or version `1.0.0` already exists. |
| `PRESET_008_REVISION_CONFLICT` | 409 | `expectedRevision` differs from the stored revision. |
| `PRESET_009_NOT_COPYABLE` | 400 | Not reachable through the API, because the copy lookup reads only the shared partition. |
| `PRESET_010_SYSTEM_READ_ONLY` | 403 | A write other than governance to a system preset, or publication on one. |
| `PRESET_011_IMMUTABLE_CONFIGURATION` | 400 | A configuration change, or an empty change, on a platform preset. |
| `PRESET_012_VERSION_EXISTS` | 409 | The published version already exists. |
| `PRESET_013_NOT_DELETABLE` | 403 | Deletion or restore of a system or platform preset. |
| `PRESET_014_NOT_DELETED` | 409 | Restore of a preset that is not deleted. |
| `PRESET_015_SUNSET_NOT_APPLICABLE` | 400 | A sunset on a tenant preset. |

A create, save or update against a node version that does not exist fails with
`NODE_002_VERSION_NOT_FOUND`.

## Limits

| Limit | Value |
|---|---|
| `name` | 1 to 100 characters |
| `description` | At most 2,000 characters |
| `icon` | At most 100 characters |
| `tags` | At most 20 |
| `nodeVersionRange` | At most 50 characters |
| `targetNodeVersion` and `version` | 5 to 20 characters |
| `sunsetAt` | At most 40 characters |
| `sunsetNote` | At most 500 characters |
| Library page size | 1 to 100, 50 by default |
| Indexer batch | 25 records, 3 retries, with batch splitting on error |

## Related

- [Catalog](catalog.md)
- [Blocks](blocks.md)
- [Seeding](seeding.md)
- [Events](events.md)
- [Pipelines](../pipelines/overview.md)

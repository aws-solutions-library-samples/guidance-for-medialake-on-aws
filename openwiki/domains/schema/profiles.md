---
type: Domain Topic
title: Schema profiles, mounts and composition
description: How axes, profiles and mounts are authored, which conflicts the service refuses, and
  how a set of profiles compiles to one artifact.
status: draft
owners:
- media-platform
sources:
- id: profiles-routes
  title: backend/src/schema/api/routes/profiles.py
  resource: ../../../backend/src/schema/api/routes/profiles.py
- id: compositions-routes
  title: backend/src/schema/api/routes/compositions.py
  resource: ../../../backend/src/schema/api/routes/compositions.py
- id: conflicts
  title: backend/src/schema/domain/conflicts.py
  resource: ../../../backend/src/schema/domain/conflicts.py
- id: mount-table
  title: backend/src/schema/domain/mount_table.py
  resource: ../../../backend/src/schema/domain/mount_table.py
- id: co-occurrence
  title: backend/src/schema/domain/co_occurrence.py
  resource: ../../../backend/src/schema/domain/co_occurrence.py
- id: path-removal
  title: backend/src/schema/domain/path_removal.py
  resource: ../../../backend/src/schema/domain/path_removal.py
- id: preconditions
  title: backend/src/schema/api/preconditions.py
  resource: ../../../backend/src/schema/api/preconditions.py
---

# Schema profiles, mounts and composition

## Overview

A profile is a set of mounts. A mount places one block, pinned to one major, at a path of the
instance. An axis classifies instances, and a profile is selected by one value of an axis. For
example, the media-type axis selects the video profile for a video asset. A set of profiles
composes into one compiled artifact that writers validate against.

## Rules and behaviour

### Axes

`POST /schemas/axes` creates an axis with `schemas:create`. The body requires `exclusive` and
accepts `axisId`, `displayName` and `assignment` (`asserted` by default, or `derived`). An
exclusive axis carries one value per instance. `GET /schemas/axes` and `GET /schemas/axes/{axisId}`
need `schemas:read`. An axis has no update route. The create route does not set the axis `values`
or `fallbackValue`.

### Profiles

`POST /schemas/profiles` creates a profile with `schemas:create`. A new profile has revision 1 and
no mounts. The body accepts `profileId`, `displayName`, `axisId`, `axisValue` and `assignment`. A
profile bound to an axis must name its value. `PATCH /schemas/profiles/{profileId}` changes
`displayName` and `assignment`. The axis binding does not change, because it selects the profile
for every instance.

`GET /schemas/profiles` lists profiles with their mounts. It accepts `axisId`, `search` (display
name, identifier or axis value, case-insensitive) and `sort` (`displayName` or `profileId`).

A profile record has a `scope`, which decides the block scopes that it may mount:

| Profile scope | Block scopes it may mount |
|---|---|
| `asset` | `asset`, `representation` |
| `entity` | `entity` |
| `collection` | `collection` |
| `relationship` | `relationship` |

No create or update route sets a profile's scope. Every profile therefore has scope `asset`.

A collection type does not mount a profile. It names a block of scope `collection` directly, so a
collection profile and the axis that would select one by a type value are not used. Moving a type
to the profile model needs a profile scope on create and seeded collection profiles. That change is
not built, and Collections reads the block through one adapter
(`backend/src/collections/infra/schema_source.py`), the only place that would change.

### Mounts

`POST /schemas/profiles/{profileId}/mounts` adds a mount with `schemas:update`.

| Attribute | Rule |
|---|---|
| `kind` | `path` (default) or `slot`. A path mount has a `path` and no parent. A slot mount names `parentBlockId` and `slotName` and has no authored path. |
| `blockId`, `major` | The block and the major that the mount pins. Both must exist. |
| `cardinality`, `required` | One of them is required, or the request is `SCHEMA-057`. `cardinality` is `one` or `many`. |
| `purposes` | The first-level representation purposes that the mount applies to. Only a `representation` block accepts them. An empty list means every rendition. Unknown or repeated values are `422`. |
| `tightenings` | Per field name, narrowing constraints. See below. |

A mount does not check the status of the major that it pins. The routes accept a draft, a
deprecated or an archived major, so long as the major exists.

A tightening may narrow and never widen. It must name a field of the pinned major, and its keys
come from `enum`, `minimum`, `maximum`, `minLength`, `maxLength`, `minItems`, `maxItems`,
`required` and `pattern`. A tightening may not touch a capability flag. Two tightenings of one
mount combine by taking their intersection.

`PATCH .../mounts/{mountId}` changes `major`, `cardinality`, `purposes`, `required` and
`tightenings`. The path, kind, block and slot are the mount's identity, so moving a block is a new
mount and a removal. `GET` of the mounts is unpaged.

`DELETE .../mounts/{mountId}` removes a mount and answers `202` with the profile and a
`pathRemoval` plan. The plan lists each removed path with `removed`, or `retained_shared` when a
profile that can share an instance still mounts the path. Stored values stay in both cases, and
the mapping is never reclaimed. The delete records `PathRemovalRequested`, and the
[recorder](events.md#path-removal) writes the plan to a `PATHREMOVAL#` row. The recorder edits no
index. `reindexRequired` is always false.

### Concurrency

`PATCH` of a profile, and `POST`, `PATCH` and `DELETE` of a mount, need an `If-Match` header with
the `ETag` that `GET` of the profile returned. The `ETag` covers the revision and the mounts.

| Condition | Result |
|---|---|
| No header, or a weak validator | `428` `SCHEMA-061` |
| A value that does not match | `412` `SCHEMA-060` |

The write is one transaction of the profile row and its mount rows. The profile put conditions on
the revision that the route read, so a race that the `ETag` check missed is also `412`. The route
reads the profile with a consistent read. Every change increments the profile `revision`, and the
revision is part of the compilation key. Each of these writes answers with the new `ETag`.

A tenant that changes a system profile receives `403` `SCHEMA-007`. A platform caller changes it
in the `SYSTEM` partition.

### Conflict checks

A new or changed mount runs these checks before the write.

1. **Authoring**, for the one mount: the shape is declared, the purposes and tightenings are valid,
   and a segment-plane block is not mounted at an asset-plane target. Mounting a block whose scope
   the profile cannot take is `SCHEMA-070`.
2. **Set**, for the whole profile with the change applied. A mount that is valid alone can still
   make the set incoherent.
3. **Co-occurrence**, against every other profile that can share an instance with this one. Two
   profiles bound to different values of one exclusive axis never meet. Any other pair can.

The set check recognises these classes.

| Class | Conflict | Code |
|---|---|---|
| 3 | Two tightenings of one mount whose intersection is empty | `SCHEMA-054` |
| 4 | Two different blocks at one path | `SCHEMA-052` |
| 5 | One block resolved at two majors | `SCHEMA-053` |
| 6 | Two profiles from one exclusive axis, with different values | `SCHEMA-058` |
| 7 | A segment-plane block at an asset-plane target, or with purposes | `SCHEMA-055` |
| 9 | One asset-plane block at two paths whose purposes overlap | `SCHEMA-056` |

A path conflict with another profile is `SCHEMA-051`. Each of these is `409`. Class 9 exists
because asset metadata is stored per namespace and not per path, so two paths of one block would
share a row.

### Composition

`POST /schemas/compositions/resolve` and `POST /schemas/compositions/validate` take `profileIds`.
Both need `schemas:read`, because they persist nothing. The set has at most 24 profiles, and
duplicates collapse. A missing profile is `404` `SCHEMA-001`. A mount that names a missing block or major is `422`. Either way the request is refused, so that the artifact never
describes fewer profiles than the request named.

- The set is validated before it compiles, so a conflict names its sources and path.
- Composition does not depend on order. The same set in any order compiles to the same artifact.
- Resolve returns `contentHash`, `cacheKeyInputs` and the `artifact`, and the `ETag` is the
  compilation key. The key hashes the tenant, the compiler format version, the mount table and the
  content hashes of the pinned majors.
- Validate also takes an `instance`. It always answers `200`, with `valid`, `contentHash`,
  `errors` (`field`, `rule`, `message`, `block`) and `errorsByBlock`. It uses a Draft 2020-12
  validator, and reports every failure at once.

How the artifact is built is in [compilation](compilation.md).

## Interfaces

| Route | Permission |
|---|---|
| `GET /schemas/axes`, `GET /schemas/axes/{axisId}` | `schemas:read` |
| `POST /schemas/axes` | `schemas:create` |
| `GET /schemas/profiles`, `GET /schemas/profiles/{profileId}` | `schemas:read` |
| `POST /schemas/profiles` | `schemas:create` |
| `PATCH /schemas/profiles/{profileId}` | `schemas:update` |
| `GET /schemas/profiles/{profileId}/mounts`, `GET .../mounts/{mountId}` | `schemas:read` |
| `POST .../mounts`, `PATCH .../mounts/{mountId}`, `DELETE .../mounts/{mountId}` | `schemas:update` |
| `POST /schemas/compositions/resolve`, `POST /schemas/compositions/validate` | `schemas:read` |

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA-007` | 403 | A tenant changes a system profile. |
| `SCHEMA-051` | 409 | A path of the edit collides with a co-occurring profile. |
| `SCHEMA-052` | 409 | Two blocks at one path. |
| `SCHEMA-053` | 409 | One block at two majors. |
| `SCHEMA-054` | 409 | An empty intersection of tightenings. |
| `SCHEMA-055` | 409 | A segment-plane block at an asset-plane target, or with purposes. |
| `SCHEMA-056` | 409 | One block at two paths for one target. |
| `SCHEMA-057` | 422 | A mount declares neither `cardinality` nor `required`. |
| `SCHEMA-058` | 409 | Two profiles from one exclusive axis. |
| `SCHEMA-060` | 412 | `If-Match` does not match, or the profile changed during the write. |
| `SCHEMA-061` | 428 | `If-Match` is missing or weak. |
| `SCHEMA-015` | 422 | A composition resolves to no field. |
| `SCHEMA-070` | 422 | The profile scope cannot mount the block scope. |
| `SCHEMA-001` | 404 | The profile, axis or mount does not exist, or a composition names an unknown profile. |
| `SCHEMA_VALIDATION_ERROR` | 422 | A mount names an unknown block or major (field `blockId` or `major`). |

## Limits

| Limit | Value |
|---|---|
| Profiles in one composition | 24 |
| `pageSize` | Default 50, at most 200, on axes and profiles |
| Profiles read for one list | 2000 for a tenant, 500 for the system catalog |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Compilation](compilation.md)
- [Events](events.md)

---
type: Domain Topic
title: Schema blocks
description: "How blocks are created, edited, copied, deleted and governed: namespace, plane and scope, appliesTo and extension blocks, presentation, display-name history, status and instance-metadata configuration."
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
- id: applies-to
  title: backend/src/schema/domain/applies_to.py
  resource: ../../../backend/src/schema/domain/applies_to.py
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

An `entity` or `relationship` block that defines a type needs a namespace of the form
`entity.{kebab-name}` or `relationship.{kebab-name}`, with the qualifier equal to the scope. Any
other namespace is `SCHEMA-069`. An extension block (see below) and the blocks of the other scopes
take free-form namespaces.

### What a block applies to

`appliesTo` is a block setting stored on the block config. It decides which blocks show for a
media type, an entity type or a file purpose. It never refuses a write to the block. The values
allowed depend on the scope.

| Scope | Allowed values |
|---|---|
| `asset` (both planes) | Media types. Empty means every media type. |
| `representation` | Media types and `type/subtype` purposes, such as `proxy/video`. |
| `entity` | Entity type ids, such as `person`. Empty means the block defines a type itself. |
| `relationship`, `collection` | None. A non-empty list is `422`. |

A value outside the list for its scope is `422` with field `appliesTo`. The list is cleaned
(trimmed, duplicates dropped) and holds at most 64 entries. An entity type id does not have to
exist yet.

An `entity` block with a non-empty `appliesTo` is an **extension block**. It defines no type. Its
fields join the capability document of each type it names. Its namespace is two lower-case names
joined by a dot, such as `acme.credits`, and may not start with `entity.` or `relationship.`, so it
can never be read as a type. An entity block cannot move between empty and non-empty `appliesTo`,
because that would turn a type into an extension or the reverse; create a new block instead. An
extension may change which types it names.

A tenant that wants different fields on a system block copies it (see
[name history and copies](#name-history-and-copies)) or adds an extension block.

### Creating a block

`POST /schemas/blocks` needs `schemas:create`. The body names `namespace` and `plane`. It may name
`blockId`, `scope` (default `asset`), `displayName` (default the namespace), `description`,
`isOutputContract`, `appliesTo`, `presentation` and `variantOf`.

- A block starts `active` with `latestMajor` 0 and no fields.
- A supplied `blockId` follows the identifier rules in [fields](fields.md). A caller with
  platform authority who supplies one creates a system block.
- The namespace claim, the block and, when `appliesTo` is non-empty, its first config row are written
  in one transaction, for create and for copy. A failure leaves none of them, so an extension block
  never exists without its `appliesTo`. A namespace already claimed in the tenant, or owned by the
  platform, is `409` `SCHEMA-043`.
- `appliesTo` is validated by scope, as above. The response carries `appliesTo`.
- `variantOf` names a canonical block and a method. The canonical block must exist, share the
  plane and scope, and not itself be a variant.

A block that is an output contract declares what a producer may emit.

### Editing a block

`PATCH /schemas/blocks/{blockId}` needs `schemas:update`. It changes `displayName`, `description`,
`presentation` and `status`. A body that names `namespace`, `plane`, `blockId`, `origin`,
`ownerTenantId` or `isOutputContract` is `422` `SCHEMA-044`.

- A tenant that edits a system block receives `403` `SCHEMA-007`.
- The request needs `If-Match`. A missing value is `428` `SCHEMA-061`, and a value that does not
  match the `ETag` of `GET` is `412` `SCHEMA-060`. The write also conditions on the stored
  revision.
- A presentation is merged: only the keys that the request names are replaced. A list key such as
  `fieldDisplay` is replaced whole.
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
| `group`, `groupOrder`, `order`, `icon`, `color`, `levels`, `fieldDisplay`, `unnamedKeys` | Every scope |
| `pluralDisplayName`, `listColumns`, `facetOrder` | `entity` and `collection` only; any other scope is `SCHEMA-026` |
| `job` on a `fieldDisplay` entry | Where the job's rule says; see [Field jobs](#field-jobs) |

The payload model is closed, so an unknown key or a value over a bound is `422`
`SCHEMA_VALIDATION_ERROR`. Strings are at most 256 characters, a
field pointer at most 128, a list at most 32 entries, `levels` at most 64 entries, and the whole
payload at most 32 KiB.

`listColumns` and `facetOrder` name fields of the block by their wire name. On `PATCH`, the service
checks each name against the union of the latest active major and the latest draft major, and skips
the check when the block has no majors. Publishing checks them against the published major.
`facetOrder` is stored and validated, and no service reads it.

A presentation has no pointer keys for a field's role. The keys `titleField`, `subtitleField`,
`thumbnailField`, `geoField`, `colorBy` and `confidenceField` are refused: a request that sends one
is `422`, and a stored block cannot hold one.

#### Field display

`fieldDisplay` is one ordered list of `{name, show, job}` that tells a detail card how to draw the
block's fields. The list order is the draw order. `show` is `card` (a row on the card), `more`
(behind the `＋ N more fields` pill) or `hidden` (not drawn on a detail card at all). A field the
list does not name is `card`, drawn after the listed ones in the version's own order.
`unnamedKeys` (`more`, the default, or `hidden`) says what a card does with a payload key the block
does not name; it is stored on any block and has an effect only where such keys exist. `job` says what
a field is for on a screen (see [Field jobs](#field-jobs)). All of these are **display only**: a hidden, folded or reordered field is still
returned by every read, searched, filtered, exported and editable, version history and compare
still show it, and no read filter, write check, index mapping or grant looks at them. They need no
draft, no publish and no version change, and `PATCH` replaces the list whole when the request names
it.

- The list holds at most 256 entries. A name is at most 128 characters, matches
  `^[a-z][a-zA-Z0-9]*$` and appears once; `show` is one of the three states, and a missing or
  `null` `show` is `card`. The request model checks all of these, so a bad list is a `422` before it
  reaches the store.
- `PATCH` checks each submitted name against the union of the latest draft and the live version,
  and refuses an unknown one with `422` `SCHEMA-081` that names the names. The check runs only when
  the request carries `fieldDisplay`, so an unrelated edit is never refused over an entry an
  earlier write left behind. Create accepts the names unchecked, because a template import sends
  them before the fields exist.
- A `job` is checked as described in [Field jobs](#field-jobs): at `PATCH` against the draft and live
  fields, and again at publish against the published fields.
- Publish removes every entry the new version does not carry and keeps the order of the rest. The
  prune is written with the version in the publish transaction, conditioned on the block revision
  the publish read, and records `BlockPresentationUpdated` beside `BlockVersionPublished`; display
  settings never block a publish.
- A block read carries the settings in the stored record's key names (`field_display`, with `job` in
  each entry, and `unnamed_keys`). The entity type catalog projects the list and `unnamedKeys` onto
  its row and `GET /entities/types` returns them as `presentation.fieldDisplay` and
  `presentation.unnamedKeys`, beside `presentation.fieldFormats` (see [Field jobs](#field-jobs)).
- The old `collapsedFields` and `fieldOrder` keys are gone, with no reader and no migration.
- A tenant that edits a platform block keeps the `403` `SCHEMA-007` refusal. In a single-tenant
  install the administrator holds platform authority, so the setting then holds for everyone.

#### Field jobs

A field's job is what it is for on a screen. It is the `job` on the field's `fieldDisplay` entry and
is stored nowhere else. A block gives a field at most one job, and holds each job on at most one
field. `job` is `null` for no job. A job does not depend on `show`: a field that holds `title` and
is `hidden` is the title of the row and absent from the details.

| Job | Held on | Accepts field types | Screen draws |
|---|---|---|---|
| `title` | `entity`, `collection`, segment plane | `string`, `text`, `enum` | the entity header and card title; the segment row title |
| `subtitle` | `entity`, `collection` | `string`, `text`, `enum`, `number`, `integer`, `date`, `datetime` | the entity card subtitle |
| `thumbnail` | `entity`, `collection` | `string` | the key art slot |
| `geo` | `entity`, `collection` | `geoPoint` | the map point of the type |
| `confidence` | segment plane | `number` | the row's confidence chip |
| `color_key` | segment plane | `string`, `enum`, `integer`, `number` | the entity a row is about; its colour |
| `prose` | segment plane | `string`, `text` | a full-width paragraph under the title |
| `progress` | segment plane | `string`, `enum` | value `live` draws the In progress chip |
| `row_kind` | segment plane | `string`, `enum` | value `ad_break` draws the row as an ad break |
| `part_number` | segment plane | `integer`, `number` | the n of Part n of m |
| `part_ranges` | segment plane | `array` | the length of the list is the m of Part n of m |

- A job outside the set is `422` from the request model. `progress`, `row_kind` and `part_ranges`
  read a value the job defines (`live`, `ad_break`, two or more parts); the value is part of the
  job, not a name.
- A job on a scope or plane that does not use it is `422` `SCHEMA-026`. A job held by two fields is
  `422` `SCHEMA-082` and names both. A job on a field whose type it does not accept is `422`
  `SCHEMA-083` and names the field, its type and the types the job takes.
- `PATCH` reads the field types from the live major's snapshot and from the draft's field records,
  only when the request submits a list that holds a job. A name both majors carry must fit in both.
  Create checks the scope and a job held twice, and leaves names and types to the first publish.
  Publish checks the frozen snapshot before it prunes the list: a version that drops a field that
  holds a job is refused, naming the field and the job, and an entry with no job is pruned.
- The entity type catalog and the events keep `title_field`, `subtitle_field`, `thumbnail_field` and
  `geo_field` as **derived** values, computed from the jobs in one place
  (`Presentation.event_dict`). Nothing stores them, and no consumer outside the service changed.
  The marker bars read the `color_key` job from the blocks list as the lane's `colorBy`.
- The entity type row's field summary carries each field's `unit`, and `GET /entities/types`
  returns `presentation.fieldFormats`, a map from field name to `{type, unit}`.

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
- `granularity` is the policy of the resolvable major, or null when the major has none.
- A failed read of the namespace, the config, the majors or the granularity answers `503`
  (`DependencyUnavailableError`). A null never means "could not read". The by-id config route
  answers `503` the same way. List and `GET /schemas/blocks/{blockId}` do not degrade either.
- An `If-None-Match` equal to the response `ETag` returns `304`.

A block with no stored config answers `200` with the defaults, so that a `404` always means that
the namespace does not exist.

### Block config

`GET /schemas/blocks/{blockId}/config` returns `versioningEnabled`, `promotionPolicy`,
`aliasPolicy`, `appliesTo`, `indexing` and `looseBlobIndex`, with an `ETag` and `304` support.
`PATCH` needs `schemas:update` and an `If-Match` header, and it accepts the six keys, each
optional. `appliesTo` changes in place and takes effect on the next capabilities read. A missing header is `428` `SCHEMA-061`, a
weak validator (`W/`) is also `428`, and a stale one is `412` `SCHEMA-060`. The value `*` matches
any `ETag`. The write conditions on the stored `revision`.

Changing `versioningEnabled` or `promotionPolicy.writeMode` also needs the tenant-plane
`schemas:admin` permission, or the request is `403` `SCHEMA-007`. The combination
`versioningEnabled: false` with `writeMode: review` is `422` `SCHEMA-026`.

The config governs instance metadata: whether values are versioned, and whether a write is
applied directly, gated or held for review. It does not touch the lifecycle of the block's
majors. `aliasPolicy` is stored and nothing reads it.

### Index settings

`indexing` and `looseBlobIndex` are block settings: they change in place on the config row, outside
the version, and they never block a write.

- `indexing` is `{field name: {searchable, filterable, sortable}}`. A request is merged into the
  stored flags. A flag may name only a field of the live version (`422` `SCHEMA-077`) and only a
  capability the field's type and index level allow (`422` `SCHEMA-078`): free-text search needs a
  text type, an `openMap` field is word search only, and a structural type has no typed path. A
  field's creation-time floor is the default, so a flag the floor already turns on may be restated.
  A flag that is on is never turned off in place (`422` `SCHEMA-079`), because an index mapping
  only grows. To stop indexing a field, a new major leaves it out or names a new field.
- `looseBlobIndex` is off by default. Turning it on for a block whose live version is not open is
  `422` `SCHEMA-080`: it is refused, not ignored, so a stored switch always means what it says.
  Turning it off is always allowed. The seeder writes it on for open `technical.*` and `embedded.*`
  blocks.
- A change to `indexing`, `looseBlobIndex` or `appliesTo` raises the block's `publish_seq` in the
  same conditional write as the config and records `BlockSettingsUpdated`. A change to any other
  setting records nothing.

### Index state

`GET /schemas/blocks/{blockId}/index-state` (`schemas:read`) answers what the block puts in the
tenant's content index, from schema-owned data only: `flaggedPaths` (each flagged field's
`namespace.name` path with its type and effective flags, from the same mapping
`GET /schemas/mappings` serves), `introducedAt`, `revision` (the block's `publish_seq`) and
`budget` (`{family, used, limit}`: the fields the block's partition maps into its family,
counted as the publish check counts them, so `used` past `limit` is what `SCHEMA-067` refuses).
A relationship or collection block writes no content document and answers with `family`,
`budget` and every path empty. Whether the indexes service has applied a path is that service's
reconcile state and is not part of the response. The block screen reads it from
`GET /indexes/content-indexes/{family}/paths` (see [content indexes](../indexes/content-indexes.md))
and shows one state per flagged field:

| State | Meaning |
|---|---|
| Applied | The path's backfill finished, or the reconcile has read the block's `revision` and the path was already mapped. |
| Being applied | The flag is on and the mapping or the backfill is not finished, or no run has read the block's `revision` yet. The screen re-reads every 5 seconds while any field is in this state and stops when none is. |
| Failed | The index refused the path, or its backfill failed on 2 consecutive reconcile runs. The screen shows the reason the reconcile recorded. A single failed run stays "Being applied". |

A caller without `search:read`, or a tenant with no index record yet, sees no field state and the
screen says it cannot tell. The schema service makes no call to the indexes service or the search
cluster for this.

### Name history and copies

A block records every display name in a revision row. `GET /schemas/blocks/{blockId}/name-history`
lists them, oldest first, with `supersededBy` or `supersedes` when the block was copied. The
[name-history relay](events.md#name-history) announces each row.

`POST /schemas/blocks/{blockId}/copy` needs `schemas:create`. Because a namespace cannot be
renamed, a copy creates a new tenant block at a new namespace.

1. The new block takes the source's plane, scope, description, presentation, `appliesTo` and
   variant link, and a display name from the request or the source.
2. The live row of the source's latest major is copied as the new block's draft, with no base,
   so its first publish is `1.0.0`. A source with nothing published copies no draft, and
   `hasDraft` is false.
3. For a tenant source, the source records `supersededBy`. A source that is `active` becomes
   `deprecated`, and the write records `BlockDeprecated`. The caller must be allowed to edit the
   source.

A copy of a **system** block is a fork. The system record is not changed: it gets no
`supersededBy`, no deprecation and no event, and it still serves every tenant. The fork is owned by
the tenant and has its own block id and namespace, so an entity fork is a new type id. `superseded`
is null in the response. `copyData: true` is `422`. A namespace equal to the source's, or a source that has been copied, is
`422`. A namespace that is taken or platform-owned is `409` `SCHEMA-043`. A new `entity.` or
`relationship.` namespace in a bad form is `422` `SCHEMA-069`. The response is `201` with `block`, `hasDraft`, `superseded` and a `review` note that says
the service does not change the pipelines and grants that name the old namespace.

### Deleting a block

`DELETE /schemas/blocks/{blockId}` needs `schemas:delete`, which only admins hold. It deletes a
block that has never had a published version, with its drafts, config and namespace claim. A block
with any version that is `active`, `deprecated` or `archived` is `409` `SCHEMA-075`; deprecate or
archive it instead. A tenant cannot delete a system block (`403` `SCHEMA-007`).

`GET /schemas/blocks/{blockId}/impact` is the read to make before a delete or an archive. It lists
the live versions, the extension blocks that name the type, the variant lanes and the name history,
all from schema-owned data. Other services bind a namespace in their own tables, so the caller joins
them.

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
| `GET /schemas/blocks/{blockId}/impact` | `schemas:read`. Live versions, extension blocks that name the type, variant lanes and name history, from schema-owned data only. Other services bind a namespace and are joined by the caller. |
| `DELETE /schemas/blocks/{blockId}` | `schemas:delete` (admins). Only a block with no published version; otherwise `409` `SCHEMA-075`. |

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA-007` | 403 | A system block is edited without platform authority, or a config transition lacks `schemas:admin`. |
| `SCHEMA-026` | 422 | A type-default presentation key on a scope that does not allow it, or versioning off with review mode. |
| `SCHEMA-043` | 409 | The namespace is already claimed. |
| `SCHEMA-044` | 422 | An immutable attribute was submitted on `PATCH`. |
| `SCHEMA-059` | 422 | The status transition is not legal. |
| `SCHEMA-060` | 412 | `If-Match` does not match. |
| `SCHEMA-061` | 428 | `If-Match` is missing on a block `PATCH` or a block-config `PATCH`. |
| `SCHEMA-066` | 422 | The partition holds more blocks than a list can read. |
| `SCHEMA-069` | 422 | An entity or relationship namespace has the wrong form. |
| `SCHEMA-075` | 409 | A delete names a block that has a published version. |
| `SCHEMA-077` | 422 | An `indexing` entry names a field the live version does not have. |
| `SCHEMA-078` | 422 | An `indexing` flag asks for a capability the field's type or index level does not allow. |
| `SCHEMA-079` | 422 | An `indexing` flag that is on is set to off. |
| `SCHEMA-080` | 422 | `looseBlobIndex` is turned on for a block that is not open. |
| `SCHEMA-081` | 422 | A name in `fieldDisplay` is not a field of the block. |
| `SCHEMA-082` | 422 | A `fieldDisplay` list gives one job to two fields. |
| `SCHEMA-083` | 422 | A `fieldDisplay` entry gives a job to a field whose type the job does not accept. |
| `SCHEMA-084` | 422 | A field's `unit` is outside the closed set, or sits on a type that is not `number` or `integer`. |

## Limits

| Limit | Value |
|---|---|
| Presentation payload | 32 KiB |
| Presentation string, pointer | 256 characters, 128 characters |
| Presentation list, `levels` | 32 entries, 64 entries |
| `fieldDisplay` | 256 entries, 128 characters a name |
| Blocks read for one list | 2000 for a tenant, 500 for the system catalog |

## Related

- [Overview](overview.md)
- [Fields](fields.md)
- [Lifecycle](lifecycle.md)
- [Events](events.md)

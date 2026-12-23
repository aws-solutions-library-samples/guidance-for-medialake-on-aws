---
type: Domain Topic
title: Assets metadata
description: How an asset's metadata is stored in versioned namespaces, who may write it, how a
  write reaches production, and the limits that apply.
status: draft
owners:
- media-platform
sources:
- id: assets-manage-metadata
  title: backend/src/assets/api/routes/manage_metadata.py
  resource: ../../../backend/src/assets/api/routes/manage_metadata.py
- id: assets-manage-base
  title: backend/src/assets/api/routes/manage_base.py
  resource: ../../../backend/src/assets/api/routes/manage_base.py
- id: assets-metadata-service
  title: backend/src/assets/domain/metadata_service.py
  resource: ../../../backend/src/assets/domain/metadata_service.py
- id: assets-metadata-enforcement
  title: backend/src/assets/domain/metadata_enforcement.py
  resource: ../../../backend/src/assets/domain/metadata_enforcement.py
- id: assets-base-metadata
  title: backend/src/assets/domain/base_metadata.py
  resource: ../../../backend/src/assets/domain/base_metadata.py
- id: assets-metadata-events
  title: backend/src/assets/domain/metadata_events.py
  resource: ../../../backend/src/assets/domain/metadata_events.py
- id: assets-reclassify-asset
  title: backend/src/assets/api/routes/reclassify_asset.py
  resource: ../../../backend/src/assets/api/routes/reclassify_asset.py
- id: assets-reclassify-representation
  title: backend/src/assets/api/routes/reclassify_representation.py
  resource: ../../../backend/src/assets/api/routes/reclassify_representation.py
- id: assets-apply-embedded-metadata
  title: backend/src/assets/workers/apply_embedded_metadata
  resource: ../../../backend/src/assets/workers/apply_embedded_metadata
- id: assets-embedded-named-fields
  title: backend/src/assets/domain/embedded_named_fields.py
  resource: ../../../backend/src/assets/domain/embedded_named_fields.py
- id: assets-global-metadata
  title: backend/src/assets/domain/global_metadata.py
  resource: ../../../backend/src/assets/domain/global_metadata.py
- id: assets-manage-representation-metadata
  title: backend/src/assets/api/routes/manage_representation_metadata.py
  resource: ../../../backend/src/assets/api/routes/manage_representation_metadata.py
- id: assets-schema-validator-adapter
  title: backend/src/assets/infra/schema_validator_adapter.py
  resource: ../../../backend/src/assets/infra/schema_validator_adapter.py
- id: assets-namespace-config-resolver
  title: backend/src/assets/infra/namespace_config_resolver.py
  resource: ../../../backend/src/assets/infra/namespace_config_resolver.py
---

# Assets metadata

## Overview

An asset's metadata is organised in **namespaces**, such as `descriptive.base` or `technical.model`.
Each namespace has its own numbered, immutable versions and an alias that names which version is
in `production`, which is the `candidate` and which is the `latest`. The production value of every
namespace is mirrored onto the asset core, where search and the API read it. The schema that a
namespace's values follow is owned by the Schema service; this service validates against it.

## Rules and behaviour

### Writing

`PATCH /assets/{assetId}/metadata` accepts two shapes:

- a **user patch**: a partial value for one or more namespaces, merged over the current value;
- a **system envelope**: `{namespace, value, ...}`, a complete value written by a pipeline or a
  service.

Every write is validated against the namespace's block and measured against the size limits.
The value checked is the value that will be stored: a user patch is merged over the current value
first, so a required field the patch does not name does not fail it, and an error on a key the
patch did not send (a stored value that does not fit a field named later) is not reported. The
block is read at the **newest live major** of the namespace (the highest `active`, else the
highest `deprecated`, from the namespace's configuration); nothing pins a major to an asset, and
no stored value is re-checked when a new major or minor publishes. A value that does not follow
the block is refused. A valid value is stored as a new version with a compliance status
(`compliant`, or `unvalidated` when the namespace config named no major), the full
`MAJOR.MINOR.PATCH` of the artifact it was checked against, and then moved to
production or held according to the namespace's **write mode**:

| Write mode | Outcome of a valid write |
|---|---|
| `direct` | Becomes production. |
| `gated` | Becomes production if it passes the namespace's gate, for example a confidence threshold; otherwise it is held as the candidate. |
| `review` | Held as the candidate until a person promotes it. |

The response's `gateReason` says what happened, for example `gate_pass`, `gate_hold`,
`forced_candidate` or `superseded_by_newer_version`.

### Who may write

- A caller needs the `write` metadata grant on the namespace, as well as the route permission
  `assets:update`.
- A pipeline step skips the caller's namespace grant only with **pipeline authority**: a service
  principal writing for a run that the Pipelines service verified. A user or API key always needs
  the grant, whatever the body says.
- `declaredWriteTargets` in the body can only narrow a write; it never grants one.
- `writeModeOverride` may tighten the mode (`direct` to `gated` to `review`) freely. Loosening it
  past the namespace's mode needs the caller's `promote` grant on that namespace, for every caller
  including pipeline steps. Otherwise the write is refused with `403` and nothing is stored.
- A body `confidence` counts only from a service caller. From a user or API key it is ignored, so
  a namespace with a confidence threshold holds the write.

### Concurrent writes

- The core's metadata mirror is written one namespace at a time, so writers on different
  namespaces do not overwrite each other.
- The alias only moves forward: a version replaced by a newer one before its alias moved is kept
  as history, and the write answers `gateReason: superseded_by_newer_version` without publishing
  `MetadataAliasUpdated`.
- Promote and rollback are conditioned on the `production` (and `candidate`) versions they read.
  A concurrent change answers `409`, and the caller retries.
- A base-metadata write (`PATCH /assets/{assetId}/base`) names `expectedVersion`; if production
  has moved since, it is refused with `409 VERSION_CONFLICT` and nothing is written. A concurrent
  version allocation on `PATCH /assets/{assetId}/metadata` answers `409 CONFLICT`.

### Promote, rollback and history

| Route | Effect |
|---|---|
| `POST /assets/{assetId}/metadata/{namespace}/versions/{n}/promote` | Make version `n` production. The alias moves; nothing is copied. |
| `POST /assets/{assetId}/metadata/{namespace}/versions/{n}/rollback` | Make an earlier version `n` production again. |
| `GET /assets/{assetId}/metadata/{namespace}/versions` | The namespace's versions, newest first, paginated by cursor. |
| `GET /assets/{assetId}/metadata/{namespace}/diff?from=&to=` | The difference between two versions. |
| `GET /assets/{assetId}/metadata` | Every namespace's production value and version information. |

### Base metadata

An asset's description and tags are metadata in the namespace `descriptive.base`. The title is
not metadata: it is the asset's name, stored on the core and changed by renaming
([lifecycle](lifecycle.md)).

- `PATCH /assets/{assetId}/base` takes `{description?, tags? | addTags?/removeTags?,
  expectedVersion}`, where `expectedVersion` is the `base.version` from `GET /assets/{assetId}`.
  It is a user patch on `descriptive.base`, with the same grants and write mode as any other.
- On every path, `descriptive.base` is checked by its block, which names only `description` and
  `tags` and is closed. `title` there is refused as an unknown key
  (`422 ASSET_VALIDATION_FAILED`, rule `unevaluatedProperties`). The write path only normalizes
  tags and applies the length limits.
- Tags are lower-cased and de-duplicated.
- Tags in a registration request become the asset's first `descriptive.base` value. It reads as
  version 1; its first edit stores it as version 1 and writes version 2.

### System-written metadata

| Source | Namespace | Written by |
|---|---|---|
| `EmbeddedMetadataExtracted` from a node that read a file's own headers | Embedded blocks per representation version and standard | `apply_embedded_metadata` worker |

There is no asset-level `technical` namespace. The default pipelines store the MediaInfo probe of a
file (and, for an image, its raw EXIF tags) as an embedded block of the source file's
representation, written by an `update-asset-metadata` step at representation grain with
`embedStandard` set to `mediainfo` or `exif`. `embedOnly` keeps raw tags out of the
representation's own `technical` values. The `source-media-info` node itself writes no asset
metadata.

Embedded blocks are read with `GET /assets/{assetId}/embedded` and
`GET /assets/{assetId}/representations/{repId}/embedded`.

### Per-file metadata

Technical and embedded values belong to a file, not to the asset. They live on the file's raw-tag
rows (one META row per file version and standard) and are filled by the worker that stores the tags.

- **Named fields.** A block of scope `representation` (`technical.general`, `technical.video`,
  `technical.audio`, `embedded.exif`) names a field's raw tag with `source_tag`, written
  `<standard>:<path>` (`mediainfo:video.width`, `exif:exif-ifd0-Make`). When the worker stores a
  standard's tags it reads each such path out of the payload, turns a string into the field's
  number type where that is unambiguous, checks the values against the block's artifact and keeps
  them on the same META row as `named` (`{namespace: {field: value}}`), with the block version each
  was checked against as `block_versions`. A value that fails its field's type is left out and the
  raw tag stays. An exposure time kept as text is written `N/D` in lowest terms (`1/250`, from
  libvips' `1 250` or a slash form) or `N` for whole seconds; an unreadable one is left out. A re-run replaces the rows and removes the parts the new run does not write.
- **If the schema service is down** the event is retried, not skipped.
- **Block list cache.** The worker keeps each tenant's list of per-file blocks for 60 seconds
  (the schema client's bound for its other mutable reads), so a block published or archived is
  seen within a minute. A failed read is not kept.
- **Source file.** The asset core holds `source_representation_id`: the registered file, or for a
  live-source asset its identity rendition (it moves with the renditions summary). It reads back as
  `sourceRepresentationId`. With no pointer an asset has no global values.
- **Global values are a view.** `GET /assets/{assetId}/metadata` also returns the source file's
  named namespaces, marked `readOnly`, `versioned: false`, with the file's id and version under
  `source`; they replace a mirror value of the same name. Nothing is copied to the asset.
  `GET /assets/{assetId}/representations/{repId}/metadata` (`?versionId=`, default current)
  returns one file's named namespaces (`standard`, `blockVersion`, `value`) and the raw-tag count
  per standard; an unknown asset or file is `404`. Both need `assets:read`.
- **Read-only.** No route writes `named`.
- **Index.** After the rows are stored, and only when the file is the asset's source file, the
  worker publishes one `AssetMetadataUpdated` (`versioned: false`) per written namespace so the
  asset is reindexed. The asset document carries the source file's current named values under
  `metadata.{namespace}.{field}`; other files' values are stored only.
- **Link as version** copies the source file's tag rows to the new version of the target file before
  the source asset is removed; the target keeps its own pointer.

### Schema resolution

The write path reads two things from the Schema service through the shared schema client,
signed as `asset-service`: the namespace's configuration (write mode, gate and schema bindings)
and the compiled artifact of each bound block major. The client holds a configuration for
60 seconds and an artifact by its content hash, and reads the artifact's status again after
60 seconds. A `404` and a failure are not held, so the next write asks again.

A metadata write needs a block that can validate it. Every namespace of a write is resolved
before the first one is written, so one refused namespace leaves all of them unwritten:

| The Schema service answers | The write is |
|---|---|
| A clean `404`: no block claims the namespace | Refused `422 METADATA_NAMESPACE_NOT_GOVERNED`. Nothing is stored. |
| A block with no usable major (only drafts, or the block is archived) | Refused `422 METADATA_NAMESPACE_NO_USABLE_MAJOR`. Nothing is stored. |
| Nothing readable: a timeout, a 5xx, an authorization failure, an unreadable body or no base URL | Refused `503 SCHEMA_UNAVAILABLE`. Nothing is stored. |

The rule covers the user patch, the system envelope, the base-metadata route and every segment
write, commit and edit. Promote and rollback of a metadata version, and promote and reject of a
segment version, read the namespace's `requireDistinctPromoter` flag first. When the config cannot
be read they answer `503 SCHEMA_UNAVAILABLE` and change nothing; a namespace with no block or no
usable major answers the two 422 errors (a segment namespace with no block stays 404). The write functions take the resolver as a required
argument, so no code path answers `direct` for a namespace it could not read. The three gate
modes, candidates, promote and rollback and grants are unchanged. The enforcement order of a user
patch is grants, namespace rule, merge and validate, editability, size, gate. The grant check is
first, so a caller without the grant learns nothing about a namespace.

The namespace rule also checks the block's **scope**. A block of scope `representation` (a per-file
namespace such as `embedded.exif`) cannot be written at asset level: a user patch, a system
envelope or a pipeline's whole-asset write to it is refused `422
METADATA_NAMESPACE_WRONG_SCOPE`, and nothing is stored (the whole patch is refused when one
namespace is). `fail_on_invalid: false` on a pipeline node does not soften it.

#### Closed and open blocks, and the version stamp

- A **closed** block refuses each key it does not name, with one error per key (rule
  `unevaluatedProperties`, field the key). An **open** block stores a key it does not name as a
  loose field and still type-checks the named ones.
- A **deprecated-only** block (no `active` major) accepts the write with a `SCHEMA-017` warning.
- The editability floor (`editable: false`) reads the artifact just checked, so it now applies to
  every namespace the write is checked against.
- Each version row stores `block_version`, the full `MAJOR.MINOR.PATCH` of the artifact, beside
  the value and never inside it. The versions read and the metadata read return it
  (`blockVersion`). Rows written before the stamp existed have none. A namespace with versioning
  off keeps only its mirror value and has no version row, so it records no stamp: the metadata read
  returns `blockVersion: null` for it, never a missing key. That is a known limit, because the stamp
  needs a version row to sit beside.

Metadata keys are stored and returned exactly as the writer sent them: the API camelCases only
the response envelope, and every metadata read keeps the stored subtree as it is. A block field
name has to equal the key the writer sends.

- A bound artifact that cannot be read fails closed on an asset metadata write: `503
  SCHEMA_UNAVAILABLE`, nothing stored. A segment lane bound to a schema is strict: a write is refused with the
  `schema_unresolvable` validation rule, and an edit with `SEGMENT_SCHEMA_UNAVAILABLE`. Nothing
  is written. See [segments](segments.md).
- The validator applies the artifact's status, so a deprecated major still validates, with a
  warning. An archived major rejects every write.

### Reclassification

| Route | Effect | Event |
|---|---|---|
| `PATCH /assets/{assetId}/classification` | Change the asset's closed media type and rebuild its search document. | `AssetReclassified` |
| `PATCH /assets/{assetId}/representations/{repId}` | Change a representation's purposes or technical metadata. No version is created. | `RepresentationReclassified` |

### Provenance

Every metadata and segment version, representation and embedding set is stamped with who or what
produced it. Prompt and model contributions are kept only when the Pipelines service verified the
run. See [provenance](../../concepts/provenance.md).

### How the screens draw a value

The metadata screens draw a value from the catalog field that governs it, never from its name. A
number field with a unit reads by that unit: `bytes` as a size (`583.65 MB`), `bps` as a bit rate
(`8 Mbps`), `ms` as a duration, `plain` as digits with no grouping. A number with no unit is grouped,
a boolean reads Yes or No, a `date` or `datetime` field is drawn by its type, and a `string` field
is shown as written whatever it looks like (`00123` and `2026-08-17` stay as stored). A key the block
does not name has no field, so it is shown by its runtime type only. An enum value is drawn by
the catalog's name for it (`valueNames`) in the same order. A field's label is its catalog
display name in the user's language, then the default name, then a humanized key. The asset card
reads each field's type, unit and names from the live version's field snapshot
(`frontend/src/features/asset-detail/api/namespace-catalog.ts`); the formatter is
`frontend/src/shared/utils/fieldValue.ts`. A rendition's technical keys (the Files deck's spec grid and the provider facts) are drawn by one
lookup, first match wins: the `technicalFormats` the asset read returns on each representation
(`{key: {type, unit}}` for the quantities a producer reports, such as sizes, durations, bit rates and
counters declared `plain`), then the format of the same name in the `technical.*` blocks, else the
runtime type. A key nothing declares is never given a unit from its name. A segment lane's row reads the field that holds each
job of the lane block (title, confidence, paragraph, progress chip, ad break, part) from the block's
display list, so the row code names no payload field except `timerange`. See
[schema blocks](../schema/blocks.md).

## Interfaces

Events: `AssetMetadataUpdated` for each production write, with namespace, scope, grain, resource
and author; `MetadataAliasUpdated` for each alias move, with `promoted` or `rolled_back` and the
version it moved from. See [events](events.md).

## Errors

| Code | Condition |
|---|---|
| `VERSION_CONFLICT` (409) | Base metadata: `expectedVersion` is not the current production version. |
| `CONFLICT` (409) | A version allocation, promote or rollback raced another change. |
| `PAYLOAD_TOO_LARGE` (413) | The request body exceeds 1 MiB, or a namespace value or the asset core would exceed its size limit. Nothing is stored. |
| `ASSET_VALIDATION_FAILED` (422) | The value does not follow the namespace's block (the result would be `non_compliant`): a type or rule failure, a key a closed block does not name, or a locked (`editable: false`) field. Nothing is stored. |
| `METADATA_NAMESPACE_NOT_GOVERNED` (422) | No schema block claims the namespace. Nothing is stored. |
| `METADATA_NAMESPACE_NO_USABLE_MAJOR` (422) | The namespace's block has no active or deprecated major (only drafts, or archived). Nothing is stored. |
| `METADATA_NAMESPACE_WRONG_SCOPE` (422) | An asset-level write names a block of scope `representation`. Nothing is stored. |
| `SCHEMA_UNAVAILABLE` (503) | The Schema service could not answer. Nothing is stored. |
| `FORBIDDEN` (403) | The caller lacks the namespace grant, or loosened the write mode without `promote`. |

## Limits

| Limit | Value |
|---|---|
| One namespace value, as JSON | 256 KiB |
| Asset core, including the metadata mirror | 350 KiB |
| Request body | 1 MiB |
| One page of `versions` | 4 MiB of records |
| `description` | 4,096 characters |
| `tags` | 100 tags of at most 128 characters each |

## Related

- [Segments](segments.md)
- [Metadata versioning](../../concepts/metadata-versioning.md)
- [Provenance](../../concepts/provenance.md)
- [Schema](../schema/overview.md)

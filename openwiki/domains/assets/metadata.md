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
- id: assets-apply-technical-metadata
  title: backend/src/assets/workers/apply_technical_metadata
  resource: ../../../backend/src/assets/workers/apply_technical_metadata
- id: assets-apply-embedded-metadata
  title: backend/src/assets/workers/apply_embedded_metadata
  resource: ../../../backend/src/assets/workers/apply_embedded_metadata
- id: assets-schema-validator-adapter
  title: backend/src/assets/infra/schema_validator_adapter.py
  resource: ../../../backend/src/assets/infra/schema_validator_adapter.py
- id: assets-namespace-config-resolver
  title: backend/src/assets/infra/namespace_config_resolver.py
  resource: ../../../backend/src/assets/infra/namespace_config_resolver.py
---

# Assets metadata

## Overview

An asset's metadata is organised in **namespaces**, such as `descriptive.base` or `technical`.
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

Every write is validated against the namespace's schema and measured against the size limits.
A value that does not follow the schema is refused. A valid value is stored as a new version
with a compliance status (`compliant`, or `unvalidated` when no schema applies), and then moved to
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
- On every path, `descriptive.base` accepts only `description` and `tags`. `title` there is
  refused.
- Tags are lower-cased and de-duplicated.
- Tags in a registration request become the asset's first `descriptive.base` value. It reads as
  version 1; its first edit stores it as version 1 and writes version 2.

### System-written metadata

| Source | Namespace | Written by |
|---|---|---|
| `SourceMediaInfoExtracted` from the `source-media-info` pipeline node | `technical` by default | `apply_technical_metadata` worker |
| `EmbeddedMetadataExtracted` from a node that read a file's own headers | Embedded blocks per representation version and standard | `apply_embedded_metadata` worker |

Embedded blocks are read with `GET /assets/{assetId}/embedded` and
`GET /assets/{assetId}/representations/{repId}/embedded`.

### Schema resolution

The write path reads two things from the Schema service through the shared schema client,
signed as `asset-service`: the namespace's configuration (write mode, gate and schema bindings)
and the compiled artifact of each bound block major. The client holds a configuration for
60 seconds and an artifact by its content hash, and reads the artifact's status again after
60 seconds. A failure is not held, so the next write asks again.

- A namespace the Schema service does not know (`404`) is ungoverned: writes use `direct`.
- Any other failure to read the configuration, including a response that cannot be read, fails
  closed: the write is held as the `candidate`.
- An artifact that cannot be read leaves that namespace `unvalidated` on an asset metadata
  write. A segment lane bound to a schema is strict: a write is refused with the
  `schema_unresolvable` validation rule, and an edit with `SEGMENT_SCHEMA_UNAVAILABLE`. Nothing
  is written. See [segments](segments.md).
- The validator applies the artifact's status, so an existing assignment to a deprecated major
  still validates.

### Reclassification

| Route | Effect | Event |
|---|---|---|
| `PATCH /assets/{assetId}/classification` | Change the asset's closed media type and rebuild its search document. | `AssetReclassified` |
| `PATCH /assets/{assetId}/representations/{repId}` | Change a representation's purposes or technical metadata. No version is created. | `RepresentationReclassified` |

### Provenance

Every metadata and segment version, representation and embedding set is stamped with who or what
produced it. Prompt and model contributions are kept only when the Pipelines service verified the
run. See [provenance](../../concepts/provenance.md).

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
| `ASSET_VALIDATION_FAILED` (422) | The value does not follow the namespace's schema (the result would be `non_compliant`), or breaks the fixed model of `descriptive.base`. Nothing is stored. |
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

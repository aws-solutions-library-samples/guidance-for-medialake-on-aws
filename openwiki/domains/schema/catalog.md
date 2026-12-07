---
type: Domain Topic
title: Schema platform catalog and crop lanes
description: How the seeded platform catalog is declared, written and changed, how tenants read
  it, and how reframe crop lanes are created.
status: draft
owners:
- media-platform
sources:
- id: catalog
  title: backend/src/schema/domain/catalog.py
  resource: ../../../backend/src/schema/domain/catalog.py
- id: seeder
  title: backend/src/schema/workers/seed_catalog/handler.py
  resource: ../../../backend/src/schema/workers/seed_catalog/handler.py
- id: schema-construct
  title: infra/constructs/domain/schema_service.py
  resource: ../../../infra/constructs/domain/schema_service.py
- id: hydration-stack
  title: infra/stacks/pipeline_hydration_stack.py
  resource: ../../../infra/stacks/pipeline_hydration_stack.py
- id: origin-fence
  title: backend/src/schema/domain/origin_fence.py
  resource: ../../../backend/src/schema/domain/origin_fence.py
- id: reframe-crop
  title: backend/src/schema/domain/reframe_crop.py
  resource: ../../../backend/src/schema/domain/reframe_crop.py
- id: block-versions-routes
  title: backend/src/schema/api/routes/block_versions.py
  resource: ../../../backend/src/schema/api/routes/block_versions.py
---

# Schema platform catalog and crop lanes

## Overview

The platform ships a catalog of fields, blocks, profiles and the media-type axis. The catalog is declared as
three JSON manifests beside `backend/src/schema/domain/catalog.py` (`fields.json`, `blocks.json` and
`profiles.json`), which that module loads and checks at import. The seeder writes it once to the `TENANT#SYSTEM`
partition by the catalog seeder. Every tenant reads it through the repository merge, so there is
one definition of each shared field and no copy per tenant. The catalog includes the system fields
and blocks for assets, technical and embedded facets, segment lanes, the entity and relationship
types of the ontology, and the profiles that the media-type axis selects.

## Rules and behaviour

### Reading and shadowing

A list or a lookup returns the tenant's record first and then the system records that the tenant
has not shadowed. A tenant record with the identifier of a system record replaces it in that
tenant's reads. A tenant cannot claim the namespace of a system block, and cannot change a system
record. A platform caller who edits a system record writes to the `SYSTEM` partition, so every
tenant sees the edit.

### The seeder

The seeder is the only writer of the catalog. It runs as a custom resource of the pipeline
hydration stack, created after the services that consume its events exist. The custom resource
carries a `CatalogFingerprint` property, a hash of `catalog.py`, the three manifests and the seeder code, so a
deployment re-runs the seeder when either changes. The seeder is idempotent and additive.

| Record | Rule |
|---|---|
| Field | Written when absent, never rewritten. An array field that lacks the item type that the catalog declares gets it, and a closed `enum` field whose stored values are a strict subset of the catalog's gets the added values. |
| Block | Written when absent. A block whose stored `latest_major` is lower than the catalog's moves up. |
| Namespace claim | Reserved for each catalog block. |
| Block major | Written when absent. A published major is never rewritten. |
| Mount | Added with an identifier derived from the profile, block and path, so a re-run adds no duplicate. When the catalog declares a higher major, the system profiles' mounts of the block move to it. A tenant's mount keeps its pin. |
| Axis | The media-type axis has a fixed identifier. Its values equal the catalog profile values. |
| Profile | Retired only when listed in `RETIRED_PROFILES`. The seeder deletes the profile row and its mounts and reserves the identifier for good. |

The seeder never removes a field or a block, because published majors pin them and stored metadata
is keyed by the namespace. A `Delete` request of the custom resource does nothing.

The seeder announces each new major with `BlockVersionPublished` and the system tenant, through
the outbox, and records the event of an earlier run whose announcement was lost. A major that the
generator cannot map is not announced. The summary counts announcements that the bus refused as
`announce_pending`, which the sweep publishes.

The IAM policy of the seeder allows table actions only when the leading key is `TENANT#SYSTEM`. A
fault in the seeder cannot write a tenant's rows.

### What a catalog change can do

Adding a field, a block, a profile or a mount is safe. Changing what a published major means is
not possible, because a field and a major are immutable once written. A change that would need a
reindex has no seeder path. The procedure and its limits are in
`openwiki/runbooks/runbook-schema-catalog-changes.md`.

At import, the catalog checks that each profile's mounts respect the scope compatibility table,
and that a representation-scope block is asset-plane. The four embedded facets (`embedded.exif`,
`embedded.iptc`, `embedded.xmp` and `embedded.id3`) have scope `representation`.

### Fields added to an existing block

A published major keeps the snapshot it was written with, so a field added to a block needs a new
major. The seeder writes the new major as `active`, advances `latest_major`, and moves the system
profiles' mounts of that block to it. A writer validates against the highest resolvable major, so new
rows use the new major and older majors keep their own snapshot. The seeder widens a stored closed
`enum` in place only when every stored value stays valid.

Live speakers and faces use this path:

| Block | Major | Fields added |
|---|---|---|
| `audio.speaker-turns` | 3 | `speakerName` (a name heard or read for a speaker not yet bound to a person, searchable), `globalSpeakerId` (filterable), `speakerAssignmentId` (filterable) |
| `appearances.people` | 2 | `globalFaceId`, `hourFaceId` and `faceAssignmentId`, each filterable |

The shared `nameSource` enum gains `name_card`, `voice_match`, `face_match` and `voice_face_match`.
`appearances.people` major 1 does not accept the new values.

### Reframe crop lanes

A crop lane is a segment-plane block that holds the crop plan for one aspect ratio. The catalog
seeds the preset ratios. `POST /schemas/reframe-crop-lanes` returns the lane for a ratio and
an optional plan name, and creates a tenant lane for a custom ratio or a named plan. It needs
`assets:update`, not a schema permission, because saving a crop plan is an asset edit.

- The ratio takes any spelling, such as `5:7`, `5x7` or `5/7`. The route reduces it to lowest terms
  and returns the preset when the ratio equals one. A custom ratio uses whole numbers from 1 to 100
  and lies between 1:3 and 3:1.
- The lane namespace is `reframe.crop.{ratio}`, or `reframe.crop.{ratio}.{slug}` for a plan name.
  The slug is lowercase letters, digits and hyphens, from a name of at most 80 characters.
- An existing lane answers `200` with `created: false`. A new lane answers `201` with
  `created: true`. A race on the namespace answers with the winning lane.
- A new lane is active with one published major, the seeded crop fields, and a disabled
  granularity policy. The route checks that the fields are seeded and generates the mapping before
  it claims the namespace. A deployment without the seeded crop fields is `422`.
- The route writes `BlockVersionPublished` through the outbox and increments the metric
  `ReframeCropLaneCreated`.

## Interfaces

| Interface | Reference |
|---|---|
| `POST /schemas/reframe-crop-lanes` | `assets:update` |
| Custom resource `CatalogSeederCR` | Pipeline hydration stack |
| Function `schema-catalog-seeder` | Invoked only by the custom resource |

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA_VALIDATION_ERROR` | 422 | A ratio or plan name is invalid, or the crop fields are not seeded. |
| `SCHEMA-007` | 403 | A tenant changes a system record. |
| `SCHEMA-043` | 409 | A tenant claims a namespace that the platform owns. |

## Limits

| Limit | Value |
|---|---|
| Records of one type in the system partition read by a list | 500, except the majors of a block, which use 2000 |
| Custom ratio terms | 1 to 100, within 1:3 and 3:1 |
| Plan name | 80 characters; slug at most 48 |

## Related

- [Overview](overview.md)
- [Blocks](blocks.md)
- [Lifecycle](lifecycle.md)
- [Profiles and composition](profiles.md)
- `openwiki/runbooks/runbook-schema-catalog-changes.md`

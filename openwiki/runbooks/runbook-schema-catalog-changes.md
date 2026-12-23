---
type: Runbook
title: Changing the schema catalog
description: How to add and change schema catalog fields and blocks, and what a deploy does to an
  existing environment.
status: stable
generated:
  by: agent/kiro
  at: '2026-10-06T20:30:00+00:00'
verified:
- by: process:code-review
  at: '2026-10-06T20:30:00+00:00'
sources:
- id: schema-catalog
  title: catalog.py
  resource: ../../backend/src/schema/domain/catalog.py
- id: schema-catalog-manifests
  title: catalog manifests
  resource: ../../backend/src/schema/domain/catalog
- id: asset-models
  title: assets/domain/models.py
  resource: ../../backend/src/assets/domain/models.py
- id: seed-catalog
  title: seed_catalog/handler.py
  resource: ../../backend/src/schema/workers/seed_catalog/handler.py
- id: pipeline-hydration-stack
  title: pipeline_hydration_stack.py
  resource: ../../infra/stacks/pipeline_hydration_stack.py
- id: schema-service-construct
  title: schema_service.py
  resource: ../../infra/constructs/domain/schema_service.py
- id: test-catalog
  title: test_catalog.py
  resource: ../../backend/tests/schema/domain/test_catalog.py
provenance:
  extracted:
  - The seeder custom resource carries CatalogFingerprint (pipeline_hydration_stack.py) so CloudFormation
    re-runs it when a catalog manifest, catalog.py or the seeder changes.
  - catalog.py loads fields.json and blocks.json into CANONICAL_FIELDS and SYSTEM_BLOCKS; each block entry
    carries open, applies_to and field_refs (a field id and an optional source_tag), and assets/domain/models.py
    MediaType is the value set applies_to is checked against.
  - The seeder logs "Advanced system block to the catalog's major" and reports majors_advanced and
    settings_written.
  - The seeder role is limited by a dynamodb:LeadingKeys TENANT#SYSTEM condition and holds no delete action.
---
# Changing the schema catalog

The platform's fields and blocks are declared as data, in two manifests under
[`backend/src/schema/domain/catalog/`](../../backend/src/schema/domain/catalog)
(`fields.json`, `blocks.json`). [`catalog.py`](../../backend/src/schema/domain/catalog.py)
loads them and refuses one that breaks an invariant, and the catalog seeder writes them to the
schema table
([`backend/src/schema/workers/seed_catalog/handler.py`](../../backend/src/schema/workers/seed_catalog/handler.py)).
The seeder runs from a custom resource in `PipelineHydrationStack`, and CloudFormation re-runs it
whenever either manifest, `catalog.py` or the seeder changes (the resource's `CatalogFingerprint`
property hashes them). You never write catalog records by hand.

Each block entry carries three things beyond its fields:

- `open`: whether the block accepts keys it does not name. It is part of the block's version.
  The `embedded.*` and `technical.*` blocks are open, and so is `appearances.people`, whose face
  nodes write detail no field type can name; every other catalog block is closed.
- `applies_to`: the media types an asset, representation or segment block shows for. Empty means
  every media type. It is a block setting, written once with the block.
- `presentation.field_display`: every field of the block in reading order, each with a state
  (`card`, `more` or `hidden`). Machine ids ship `hidden`, plumbing ships `more`. Every name must be
  a field the block references and appear once, and the catalog refuses the load otherwise. A
  segment block also sets `presentation.title_field` and `presentation.confidence_field`. They are
  written once, with the block record.
- `field_refs`: each field by id, with an optional `source_tag`, the raw tag path that fills the
  field on a per-file block.

## What a deploy does to an existing environment

A fresh deployment gets exactly what the manifests declare. An **upgraded** environment is only
changed where the seeder knows how to change it:

| Change in the manifests | Upgraded environment | How |
|---|---|---|
| Add a field or a block | ✅ applied | additive seeding |
| Change a block's `applies_to` | ❌ ignored | settings are written only when the block has none; change it in place with `PATCH /schemas/blocks/{blockId}/config` |
| Remove or rename a field **in place** | ❌ ignored | fields are written only if absent; bump the block's major instead |
| Change a block's `presentation` (`field_display`, including each entry's `job`) | ❌ ignored | the block record is written only when absent; change it in place with `PATCH /schemas/blocks/{blockId}` |
| Change a field's `unit` or `display_names` | ❌ ignored | fields are written only if absent; `unit` is a frozen attribute (mint a new field), and `display_names` is edited in place with `PATCH /schemas/fields/{fieldId}` (`displayNames`) |
| Change a field's type or options | ❌ ignored | a published major snapshots its fields; mint a new field and bump the block's major |
| Remove a block | ❌ ignored | stored metadata is keyed by block namespace |
| **Bump a system block's major** | ✅ applied | new major published beside the old; `latest_major` moves up (never down) |
| A fix to a pipeline node's code (a node that fills or writes schema values) | ❌ not reached | an installed pipeline holds the node code bundled when it was deployed; redeploy it with `POST /pipelines/{id}/deploy` |

"Ignored" means the old record stays and nothing breaks. The environment just won't pick up the
change. While the platform is greenfield (no environment has to keep its data), you can make
those changes by editing the manifests and redeploying into a **fresh** environment. Once an
environment's data has to survive, each ❌ row needs its own migration. That is deliberate: the
seeder never infers a removal.

## Adding a media type

1. Add the media type to the asset `MediaType` enum
   ([`backend/src/assets/domain/models.py`](../../backend/src/assets/domain/models.py)) and to
   `shared_utilities.media_types`. A parity test keeps the two equal.
2. Name it in the `applies_to` of the blocks that should show for it, in `blocks.json`.
3. Run the schema and assets domain tests and deploy.

## Changing a block's fields

A published major is immutable, so a field change is a **new major**:

1. In `blocks.json`, edit the block's `field_refs` and raise its `major` by one. To change a
   field's type or options, mint a new field (new `fld-` id) rather than editing the old one.
2. Deploy. The seeder publishes the new major beside the old one and moves the block's
   `latest_major`. It logs `Advanced system block to the catalog's major` and reports
   `majors_advanced`.
3. Update every producer that writes the namespace (usually a new node version).

Values already stored under the namespace are not rewritten.

**Why there is no way to retire a block or a field.** Stored asset metadata is keyed by block
namespace and published majors pin their fields. Deleting a block or field would silently orphan
values that are still stored. If you ever need to retire one on an environment that must keep its
data, that is a migration with its own design, not a seeder feature.

## Current majors

- `subtitle.summary` is at major 2 (`format` → `sourceFormat`); the seeder follows a block major
  bump.
- `audio.speaker-turns` is at major 5. Major 4 gained `sourceSentenceCount` and
  `sourceSentenceIds`, the transcript sentences a turn was merged from, which the diarization
  output node writes. Major 5 gained `language` and `translated`, which the voice identity
  pipeline carries from the transcript rows.
- `appearances.people` is at major 3, which opens the block.

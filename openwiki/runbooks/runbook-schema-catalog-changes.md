---
type: Runbook
title: Changing the schema catalog
description: How to add, change and retire schema catalog fields, blocks and media profiles, and what
  a deploy does to an existing environment.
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
  - catalog/profiles.json holds profiles (with frozen mount ids), segment_lanes and retired;
    catalog.py loads them into PROFILES, SEGMENT_LANE_MOUNTS and RETIRED_PROFILES; the seeder derives the mediaType axis values from PROFILES, and assets/domain/models.py MediaType is the value set.
  - The seeder logs "Advanced system block to the catalog's major" and "Retired catalog profile" and reports
    majors_advanced, mounts_advanced and retired.
  - TestProfilesAreMediaTypes and TestRetiredProfiles guard the catalog; the seeder role is limited by
    a dynamodb:LeadingKeys TENANT#SYSTEM condition.
---
# Changing the schema catalog

The platform's fields, blocks and `mediaType` profiles are declared as data, in three
manifests under [`backend/src/schema/domain/catalog/`](../../backend/src/schema/domain/catalog)
(`fields.json`, `blocks.json`, `profiles.json`). [`catalog.py`](../../backend/src/schema/domain/catalog.py)
loads them and refuses one that breaks an invariant, and the catalog seeder writes them to the
schema table
([`backend/src/schema/workers/seed_catalog/handler.py`](../../backend/src/schema/workers/seed_catalog/handler.py)).
The seeder runs from a custom resource in `PipelineHydrationStack`, and CloudFormation re-runs it
whenever any of those files changes (the resource's `CatalogFingerprint` property hashes the three
manifests, `catalog.py` and the seeder). You never write catalog records by hand.

## What a deploy does to an existing environment

A fresh deployment gets exactly what the manifests declare. An **upgraded** environment is only
changed where the seeder knows how to change it:

| Change in the manifests | Upgraded environment | How |
|---|---|---|
| Add a field, block, profile, or mount on a profile | ✅ applied | additive seeding |
| Add a profile's value to the `mediaType` axis | ✅ applied | axis value set is reconciled to the profiles every run |
| **Retire a profile** | ✅ applied | `retired` in `profiles.json` (below) |
| Remove or rename a field **in place** | ❌ ignored | fields are written only if absent — bump the block's major instead |
| Change a field's type or options | ❌ ignored | a published major snapshots its fields — mint a new field and bump the block's major |
| Remove a block, or remove a mount | ❌ ignored | stored metadata is keyed by block namespace |
| **Bump a system block's major** | ✅ applied | new major published beside the old; `latest_major` and the SYSTEM profiles' mounts move up (never down; tenant mounts untouched) |

"Ignored" means the old record stays and nothing breaks. The environment just won't pick up the
change. While the platform is greenfield (no environment has to keep its data), you can make
those changes by editing the manifests and redeploying into a **fresh** environment. Once an
environment's data has to survive, each ❌ row needs its own migration. That is deliberate: the
seeder never infers a removal.

## Adding a media profile

1. Add the media type to the asset `MediaType` enum
   ([`backend/src/assets/domain/models.py`](../../backend/src/assets/domain/models.py)) if it is new.
   The seeder derives the `mediaType` axis values from `PROFILES`, so a profile whose axis value is
   not a media type can never match an asset, and `TestProfilesAreMediaTypes` refuses it.
2. Add an entry to `profiles` in `profiles.json` with a new id (`prf-` + a fresh UUID), `axis`
   `mediaType` and `axis_value` the type. Never reuse a retired id; `TestRetiredProfiles`
   refuses that.
3. List its mounts: the three core blocks, its media-specific blocks and the embedded facets
   it carries, each with a new `mnt-` + UUID id. Add the profile's name to each segment lane it
   carries in `segment_lanes`, again with a new mount id. Ids are literals so a re-run finds
   the mount it wrote.
4. Run the schema domain tests (`bash scripts/ci/backend-domain-tests.sh schema`) and deploy.

## Changing a block's fields

A published major is immutable, so a field change is a **new major**:

1. In `blocks.json`, edit the block's `field_ids` and raise its `major` by one. To change a field's type or
   options, mint a new field (new `fld-` id) rather than editing the old one.
2. Deploy. The seeder publishes the new major beside the old one, moves the block's
   `latest_major`, and moves every SYSTEM profile's mount of that block to it. It logs
   `Advanced system block to the catalog's major` and reports `majors_advanced` /
   `mounts_advanced`.
3. Update every producer that writes the namespace (usually a new node version).

Values already stored under the namespace are not rewritten.

## Retiring a profile

1. Delete its entry from `profiles` in `profiles.json`.
2. Add an entry to `retired` with the **old id**, the name, today's date and the reason:

   ```json
   {
     "profile_id": "prf-…",
     "name": "design",
     "retired_on": "2026-09-25",
     "reason": "Why it went, for the next person who wonders whether to bring it back."
   }
   ```

3. Remove the profile's name from anything else that lists it, such as `segment_lanes`
   and the tests. Running the schema tests shows you where.
4. Deploy. On every environment that still has it, the seeder deletes the profile row and every
   mount under it, and drops its value from the axis. It logs `Retired catalog profile` and
   reports the counts under `retired` in its result. On an environment that never had the
   profile, the step does nothing.

Entries are never removed from `retired`. The list is what reserves the ids.

**Why this is safe for profiles.** A system profile and its mounts are platform wiring:
- tenants cannot mutate a system profile (the origin fence);
- no stored record outside the schema table names a profile id, because an asset resolves its
  profile from its `mediaType` at read time;
- the seeder's IAM role can only touch the `TENANT#SYSTEM` partition.

Deleting a profile loses no data.

**Why there is no `RETIRED_BLOCKS` or `RETIRED_FIELDS`.** Stored asset metadata is keyed by block
namespace, published majors pin their fields, and tenant profiles can mount system blocks.
Deleting a block or field would silently orphan values that are still stored. If you ever need
to retire one on an environment that must keep its data, that is a migration with its own
design, not a seeder feature.

## Current retirements and majors

- `subtitle.summary` is at major 2 (`format` → `sourceFormat`); the seeder follows a block major
  bump.
- The `design` and `code` profiles are retired (`retired` in
  `backend/src/schema/domain/catalog/profiles.json`): both are pre-media-type-migration names that no asset
  resolves to. The seeder removes them and reconciles the axes.

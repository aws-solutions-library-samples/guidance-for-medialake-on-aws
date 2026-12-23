---
type: Domain Topic
title: Schema seeded narrative types and field summaries
description: The system entity types and relationship contracts the Schema service seeds for story places, characters and production locations, the endpoint pair and geo role model, the field summary on publish events and the OMC catalog fields.
status: draft
owners:
- media-platform
sources:
- id: catalog-blocks
  title: backend/src/schema/domain/catalog/blocks.json
  resource: ../../../backend/src/schema/domain/catalog/blocks.json
- id: catalog-fields
  title: backend/src/schema/domain/catalog/fields.json
  resource: ../../../backend/src/schema/domain/catalog/fields.json
- id: field-summary
  title: backend/src/schema/domain/field_summary.py
  resource: ../../../backend/src/schema/domain/field_summary.py
- id: schema-records
  title: backend/src/schema/domain/records.py
  resource: ../../../backend/src/schema/domain/records.py
- id: schema-relationship
  title: backend/src/schema/domain/relationship.py
  resource: ../../../backend/src/schema/domain/relationship.py
- id: schema-catalog
  title: backend/src/schema/domain/catalog.py
  resource: ../../../backend/src/schema/domain/catalog.py
- id: schema-presentation
  title: backend/src/schema/domain/presentation.py
  resource: ../../../backend/src/schema/domain/presentation.py
- id: block-versions-route
  title: backend/src/schema/api/routes/block_versions.py
  resource: ../../../backend/src/schema/api/routes/block_versions.py
---

# Schema seeded narrative types and field summaries

## Overview

The system catalog manifests (`domain/catalog/blocks.json` and `domain/catalog/fields.json`) declare the
system entity types and relationship contracts that every tenant reads. Five entity types and four relationship contracts
describe the real and the story side of a production: `person`, `location`, `narrative-location`,
`character` and `production-location`, and the contracts `based-in`, `same-as`, `part-of` and `depicts`.
[Entities narrative](../entities/narrative.md) describes how the Entities service enforces them.

## Rules and behaviour

### Seeded entity types

| Type | What it is | Notable fields |
|---|---|---|
| `narrative-location` | A place in a story. | Core fields, `scriptName`, `keyArt`. It has no geo, address or place-lookup field. |
| `character` | A role in a story. | Core fields, `scriptName`, `species`, `keyArt`. It declares no identity field, because a role is not an identity. |
| `production-location` | A real place a production uses, the OMC Production Location. | Every field `location` declares, including the `coordinates` `geoPoint`, plus `contact`, `permits`, `availability` and `accessNotes`. |

`production-location` is a system type rather than a template type because `depicts` names it as its core
depicter. It declares every `location` field, so `PUT` `/entities/{id}/location`, which finds the geo
field by declared type, works on it unchanged. Its presentation is `map-pinned`, amber, with
`geo_field` set to `coordinates` and the ontology reference `omc:ProductionLocation`.
`person.identityKind` accepts `unknown_recurring_identity` and `human_person`. The seeded `character`
uses the icon `drama`, the colour `rose` and `omc:Character`.

### Seeded contracts

| Contract | Sources | Targets | Pairs |
|---|---|---|---|
| `depicts` | `production-location`, `person`, `asset`, `production-object`, `costume`, `production-set` | `narrative-location`, `character`, `narrative-object`, `narrative-wardrobe` | See below. |
| `based-in` | `person`, `character` | `location`, `narrative-location` | `person` to `location`, `character` to `location`, `character` to `narrative-location`. |
| `part-of` | `location`, `production-location` | `location` | `location` to `location`, `production-location` to `location`. |
| `same-as` | `person` | `person` | `person` to `person`. |

`depicts` is the OMC Depiction, many-to-many, with the reverse label `depictedBy`. Its pairs are:

| Source | Target | Stamped `depictionType` |
|---|---|---|
| `production-location` | `narrative-location` | `depiction` |
| `person` | `character` | `portrayal` |
| `asset` | `character` | `portrayal` |
| `production-object` | `narrative-object` | `depiction` |
| `asset` | `narrative-object` | `depiction` |
| `costume` | `narrative-wardrobe` | `depiction` |
| `production-set` | `narrative-location` | `depiction` |

The types `production-object`, `costume`, `production-set`, `narrative-object` and `narrative-wardrobe`
come from the OMC Narrative Package. They are inert where the package is absent, and `depicts` stays one
contract.

Its edge fields are `depictionType` (closed: `depiction` or `portrayal`, system-defined),
`depictionScope` (closed: `exterior`, `interior`, `establishing`, `aerial` or `full`), `startDate`,
`endDate`, `description`, `creditedAs` and `note`. The closed fields compile to hard enums.

### Endpoint pairs and ontology references

`RelationshipSpec.endpoint_pairs` (`EndpointPair` in `domain/records.py`) narrows a contract to listed
pairings, each with `source`, `target` and `edge_values`. `validate_endpoint_pairs` in
`domain/relationship.py` requires each pair to sit inside the endpoint lists and refuses duplicates on
every call. At publish it also refuses a listed type that appears in no pair. The wire key is
`endpointPairs`, and the spec rides on both publish events.

`Presentation.ontology_refs` holds interop annotations such as `omc:NarrativeLocation`, at most 8 per
presentation, validated by `BlockPresentationRequest`. It applies to any scope.

### Geo display role

The `geo` job on a `fieldDisplay` entry names a type's point as its geo display role. It applies to
entity and collection types only. Publish checks that the named field is a `geoPoint`
(`assert_field_jobs_resolve`, `SCHEMA-083` otherwise). The events and the entity type catalog still
carry it as the derived `geo_field` key. The seeded `location` and `production-location` hold the
job on `coordinates`.

### Contract validation in the Blocks API

The Blocks API runs the relationship contract rules (`validate_relationship_spec`). Shape is checked on
`POST` `/schemas/blocks/{id}/versions`: cardinality, the constraint block, each pair inside the endpoint
lists and no duplicate pair. Completeness is checked on publish: endpoints on both sides, a reverse label
and every listed type in some pair. Template and tenant contracts get the same checks as the system contracts.

### Field summary on publish events

`BlockVersionPublished` (`_field_summaries_for_publish` in `api/routes/block_versions.py`) carries
`fields` for entity and relationship scopes. Each field has `name`, `display_name`, `type` (the declared token),
`allowed_values` in declared order, `required`, `editable` and `system_defined`. The summary is derived in
`domain/field_summary.py`, taken from the snapshot the content hash covers. A summary larger
than `MAX_SUMMARY_BYTES` (64 KB) is dropped to `null`, which consumers read as unknown. The contract is
`$defs/fieldSummary` in `contracts/events/common.defs.schema.json`.

### OMC catalog fields

`domain/catalog/fields.json` declares the fields the OMC production model uses:

- Scene: `sceneNumber`, `slugline`, `intExt` (closed: `INT`, `EXT`, `INT-EXT`, `EST`), `timeOfDay`
  (closed: `DAY`, `NIGHT`, `DAWN`, `DUSK`, `MORNING`, `EVENING`, `CONTINUOUS`, `LATER`), `sceneName`,
  `pageRef`, `sceneHeader`, `sceneDescriptor`, `isPickup`.
- Shoot day: `shootDate`, `productionUnit`, `callTime`, `wrapTime`.
- Slate: `setup`, `take`, `cameraUnit`, `circled`, `cameraRoll`, `soundRoll`.
- Feature: `releaseYear`, `productionCompany`, `keyArt`.
- Objects: `objectType` (closed: `object`, `prop`, `set-dressing`, `vehicle`, `greenery`), `quantity`
  (integer), `size`.
- Scene lane: `narrativeSceneRef`, `productionSceneRef`, and `placementMethod` (closed: `dialogue`,
  `vision`, `manual`).

Template resources and the system types reference these fields.

## Limits

| Limit | Value |
|---|---|
| Ontology references per presentation | 8 |
| Field summary size | 64 KB |

## Related

- [Overview](overview.md)
- [Catalog](catalog.md)
- [Fields](fields.md)
- [Events](events.md)
- [Entities narrative](../entities/narrative.md)
- [Templates: OMC Narrative Package](../templates/omc-narrative-package.md)

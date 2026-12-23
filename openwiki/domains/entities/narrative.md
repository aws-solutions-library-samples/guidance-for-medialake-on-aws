---
type: Domain Topic
title: Entities story places, characters and depictions
description: How the Entities service models story places and characters apart from the real places and people that stand in for them, links them with the depicts relationship, derives depictions from production scenes, and imports OMC-JSON.
status: draft
owners:
- media-platform
sources:
- id: depiction-derivation
  title: backend/src/entities/domain/depiction_derivation.py
  resource: ../../../backend/src/entities/domain/depiction_derivation.py
- id: derive-depictions-logic
  title: backend/src/entities/workers/derive_depictions/logic.py
  resource: ../../../backend/src/entities/workers/derive_depictions/logic.py
- id: edge-metadata
  title: backend/src/entities/domain/edge_metadata.py
  resource: ../../../backend/src/entities/domain/edge_metadata.py
- id: relationships
  title: backend/src/entities/domain/relationships.py
  resource: ../../../backend/src/entities/domain/relationships.py
- id: hierarchy
  title: backend/src/entities/domain/hierarchy.py
  resource: ../../../backend/src/entities/domain/hierarchy.py
- id: identity-domain
  title: backend/src/entities/domain/identity.py
  resource: ../../../backend/src/entities/domain/identity.py
- id: omc-import-domain
  title: backend/src/entities/domain/omc_import.py
  resource: ../../../backend/src/entities/domain/omc_import.py
- id: omc-import-route
  title: backend/src/entities/api/routes/omc_import.py
  resource: ../../../backend/src/entities/api/routes/omc_import.py
- id: relationship-linker
  title: backend/src/entities/api/routes/relationship_linker.py
  resource: ../../../backend/src/entities/api/routes/relationship_linker.py
- id: create-entity
  title: backend/src/entities/api/routes/create_entity.py
  resource: ../../../backend/src/entities/api/routes/create_entity.py
- id: context-summary
  title: backend/src/entities/api/routes/context_summary.py
  resource: ../../../backend/src/entities/api/routes/context_summary.py
- id: search-gateway
  title: backend/src/entities/infra/search_gateway.py
  resource: ../../../backend/src/entities/infra/search_gateway.py
- id: semantic-resolution
  title: backend/src/entities/infra/semantic_resolution.py
  resource: ../../../backend/src/entities/infra/semantic_resolution.py
- id: repositories
  title: backend/src/entities/infra/repositories.py
  resource: ../../../backend/src/entities/infra/repositories.py
- id: view-semantics
  title: backend/src/entities/domain/view_semantics.py
  resource: ../../../backend/src/entities/domain/view_semantics.py
- id: entity-card-model
  title: frontend/src/features/entities/model/entityCard.ts
  resource: ../../../frontend/src/features/entities/model/entityCard.ts
- id: stacked-header
  title: frontend/src/features/entities/view-renderer/StackedHeader.tsx
  resource: ../../../frontend/src/features/entities/view-renderer/StackedHeader.tsx
---

# Entities story places, characters and depictions

## Overview

A story place is often shot at several real places, and a story character is played by one or more
people. The service keeps the story side and the real side as separate entity types and joins them
with one relationship type, `depicts`. The story types are `narrative-location` and `character`. The
real types are `production-location` (a place a production uses), `person` and, for a character, an
asset such as a puppet or a rig. [Schema](../schema/narrative-types.md) describes how these types
and contracts are seeded. This page describes how the Entities service enforces and uses them.

## Rules and behaviour

```mermaid
flowchart LR
    Scene[production scene] -- uses-location --> PL[production-location]
    Scene -- represents --> NS[narrative scene]
    NS -- set-in --> NL[narrative-location]
    PL -. "depicts (derived)" .-> NL
    Person[person] -- depicts --> Char[character]
    Asset[asset] -- depicts --> Char
    Worker[derive_depictions] --> PL
```

The diagram shows the links a person writes and the depiction edge that the `derive_depictions` worker
derives from a production scene's links.

### Endpoint pairs

A relationship contract can declare endpoint pairs, each `{source, target, edge_values}`.
`validate_endpoints` in `domain/relationships.py` refuses a link whose source and target types are not
a listed pair, with `SCHEMA-023`, on every link path: the link route, the inline link on create, the
asset relationship route and the OMC import. `apply_pair_edge_values` stamps the pair's values onto the
edge metadata and refuses a writer that sends a different value. Stamped values are not identity
material, so a link's derived id does not change.

For `depicts` the pairs are:

| Source | Target | Stamped `depictionType` |
|---|---|---|
| `production-location` | `narrative-location` | `depiction` |
| `person` | `character` | `portrayal` |
| `asset` | `character` | `portrayal` |

A general `location` depicts nothing. The seeded `based-in` pairs `person`, `character` and
`character` with `location`, `location` and `narrative-location`, so a real person cannot be based in a
story place. The seeded `part-of` hierarchy pairs `location` with `location` and `production-location`
with `location`.

### Edge values

`validate_edge_metadata` in `domain/edge_metadata.py` checks an edge's keys and values after the pair
stamp, on every path that writes an edge. A key the relationship type does not declare, and that is not
one of the platform keys (`PLATFORM_EDGE_KEYS`: the calendar and position anchors `startDate`, `endDate`,
`startTime`, `endTime`, `parts`, `guestStartTime`, the open-identity keys `positionIdentity`,
`sourceAssetId` and `hourAssetId`, `live`, `confidence` and `evidenceModality`), is refused with
`ENT_EDGE_METADATA_INVALID` (422); the message names each unknown key and lists what the type accepts.
A declared enum value outside its vocabulary, a date that is not ISO-8601 (`2009`, `2009-04` or
`2009-04-17`, with an optional time after a full date), a number that is not a number and a boolean that
is not a boolean are refused with the same code. Required fields are not enforced. A contract whose type
row carries no field summary is not checked at all, keys included.

`GET /entities/relationship-types` serves each pair as `source`, `target` and `edgeValues`, the
contract's `edgeFields` (`null` when unknown), its `endpointPairs` and its `ontologyRefs`. The link
dialog offers an input for each editable, unstamped edge field once a target is chosen, and sends only
the values that were set.

### Characters are not identities

A `character` is a role. The identity routes refuse the narrative types. `require_identity_bearing` in
`domain/identity.py` raises `NotAnIdentityError` (`ENT_NOT_AN_IDENTITY`, 422) for `character` and
`narrative-location` on promote, verify, merge (both ends), evidence, faces, negative constraints and
create with an `identityKind`. Face-index routing refuses them with `FACE_INDEX_TYPE_NOT_ROUTABLE`.
`person.identityKind` accepts `unknown_recurring_identity` and `human_person` only.

### Derived depictions

The `derive_depictions` worker consumes `RelationshipCreated` and `RelationshipDeleted` for
`uses-location`, `uses-object`, `represents`, `set-in` and `scheduled-on`, and `EntityUpdated`,
`EntityMetadataUpdated` and `EntityDeleted`. Two EventBridge rules feed one queue. For each affected
pair of a depicting place and a `narrative-location`, `reconcile_pair` derives the edge that a
production scene implies:

- the depicting place is the `production-location` a production scene reaches with `uses-location`, or
  the `production-set` it reaches with `uses-object` (`SCENE_LINK_BY_PLACE_TYPE`). A `uses-object`
  event to a prop or costume is dropped;
- the scope comes from the narrative scenes' `intExt`, the period from the shoot days' ISO dates and
  the description from the scene headers;
- the stamped `depictionType` comes from the endpoint pair of the depicting end's type. Any other type
  derives nothing, and a derived edge it still holds is retired.

A derived edge has `created_by` set to `system:derive-depictions`. Only such edges are retired. When a
hand-made edge already holds the derived identity, the pair's `DEPICTPAIR#` row records `shadowed_by`
and nothing is written. A link write that only lost contention is sent again up to five times
(`_LINK_CONFLICT_ATTEMPTS`), because a link raises `relationship_count` on both entities and
concurrent links into one entity contend on that row.

### Hierarchy

`build_ancestry` in `domain/hierarchy.py` follows hierarchy edges whatever the entity type. The
context summary runs it for every entity, so a production location linked to a `location` with `part-of`
shows that place in its breadcrumb.

### Type rows carry field summaries

`workers/project_schema_types` stores the publish event's `fields` on the `ENTITYTYPE#` and `RELTYPE#`
rows. A row without a summary reads back as unknown and never as "no fields". A presentation edit
carries no summary, so the projector reads the stored one back before it replaces the row.
`infra/semantic_resolution.py` answers a type's field set and a contract's edge fields from the rows in
every partition, including `SYSTEM`. It resolves the compiled artifact only for a tenant row that has
no summary, and never on behalf of `SYSTEM`, which the authorizer refuses.

### Geo display role

An entity type's presentation can name a `geo_field`. `project_schema_types` stores it on the type row,
`GET /entities/types` serves it as `presentation.geoField`, and `build_entity_display` in
`domain/read_plane.py` copies that field's WGS-84 point into every relationship document's counterpart
block as `geo` with `lat` and `lon`. The value is omitted when the type has no role or the point is
invalid. A presentation edit that moves the role triggers the same display sweep as a title or
thumbnail move. The relationship section route returns the point as `counterpart.geo`.

### Relationship-sourced widgets

The `map` and `timeline` sections can read a `relationshipProfile` as their data source. A `map` also
reads `style.size` (`compact`, `standard` or `hero`), and any section can set `linking` to `false`.
Rule `ENTITYVIEW-046` refuses a relationship-sourced map whose far side has no geo-capable type. It is
skipped when the catalog is not authoritative.

`GET /entities/{id}/sections/relationships` takes `viaRelationshipType` and `viaDirection` and returns
the far hop's rows (`section_via_rows` in `infra/search_gateway.py`). The first hop is bounded at
`VIA_FIRST_HOP_LIMIT` (100) counterparts, and the response reports `first_hop_truncated`. The page
entity is excluded from the second hop, and each row carries `via`, the intermediate it was reached
through. `domain/view_semantics.py` validates `relationshipProfile.via` like a first hop.

The reader leaves out a section whose only source is a relationship type the tenant's catalog does not
publish, so a platform page can carry sections for contracts that a template package installs. The
builder preview shows a `RelationshipUnpublished` gap instead.

In the frontend, the `cards` and `map-linked-cards` renderers fill a card's summary rows from the
section's `edgeFields` (at most three, in authored order). A production location's card defaults to its
map over a linked asset, like a location's (`MAP_DEFAULT_TYPE_SLUGS`). A numbered pin on the map and
the same number on its card let a reader match them. An empty relationship section names only the
types that could appear, narrowed by the endpoint pairs for the page's own type and the section's
`counterpartTypes`.

### OMC-JSON import

`POST` `/entities/import/omc` takes an OMC-JSON v2.8 payload, an array of objects or one object with
`entityType`, and writes the entities and links it describes. `plan_import` in `domain/omc_import.py`
is the pure mapping.

| OMC class | Entity type |
|---|---|
| `CreativeWork` | `feature` |
| `NarrativeScene` | `narrative-scene` |
| `ProductionScene` | `production-scene` |
| `NarrativeLocation` | `narrative-location` |
| `ProductionLocation` | `production-location` |
| `Character` | `character` |
| `Participant` | `person`, when `ParticipantSC.entityType` is a person |
| `NarrativeObject` | `narrative-object` |
| `NarrativeWardrobe` | `narrative-wardrobe` |

The class types `feature`, `narrative-scene`, `production-scene`, `narrative-object` and
`narrative-wardrobe` come from the OMC Narrative Package. A type or contract that the tenant does not
publish is reported as skipped. OMC-JSON 2.8 has no ProductionObject, Costume or ProductionSet class,
so those are not imported.

Context relationships land on contracts through `CONTEXT_RULES`: `features` and `featuresIn`, `has`,
`for` and `represents`, `uses` and `usedIn`, `features` to `features-object` or `features-wardrobe`, and
`needs` and `neededBy` to `wardrobe-for` or `needed-by`. A `Depiction` becomes `depicts` from the depicter
to the depicted. Its `depictionType` is compared with the pair's stamped value and reported when they
disagree. A `NarrativeObject` maps `narrativeType` to `objectType` (default `narrativeObject`) and reads
`quantity` as a whole count (text such as `"12"` is read, anything else is a warning).

Identity rules:

- Occurrences are unioned by identifier. An entity's id is `entity_id_for` of the tenant and the group's
  first identifier, so a repeated request converges.
- Every identifier a group carries is checked in one batched read (`EntityRepository.get_many`). The read
  raises `RateLimitedError` rather than answer short when `UnprocessedKeys` persists.
- The reserved `medialake` scope names an existing entity by its id. It is resolved and never minted.
- An identifier whose entity was soft-deleted is skipped. An identifier that already names a live entity
  links as the type that entity has, with a warning, so a place imported earlier as a general `location`
  stays one, and a link that needs a `production-location` is refused for it.

Writes use `mint_entity` with origin `import` and `link_entity`, so they apply the same validation,
conditional writes and events as the single routes. With `dryRun=true`, the only query parameter, the
route reports the plan and writes nothing. Any other query parameter is a 400.

## Interfaces

| Interface | Reference |
|---|---|
| `POST` `/entities/import/omc` | [API](api.md) |
| `GET` `/entities/{id}/sections/relationships` | [API](api.md) |
| `GET` `/entities/relationship-types` | [API](api.md) |
| `RelationshipCreated`, `RelationshipDeleted`, `EntityUpdated`, `EntityMetadataUpdated`, `EntityDeleted` | [Events](events.md) |

The route `POST` `/entities/import/omc` maps to `entities:create`. A request that links also needs
`entities:link`, which the handler checks.

## Errors

| Code | Status | Condition |
|---|---|---|
| `SCHEMA-023` | 422 | The source and target types are not a pair the contract lists. |
| `ENT_EDGE_METADATA_INVALID` | 422 | An edge key is neither declared by the type nor a platform key, or an edge value is outside its declared enum, date, number or boolean form. |
| `ENT_NOT_AN_IDENTITY` | 422 | An identity route names a `character` or `narrative-location`. |
| `FACE_INDEX_TYPE_NOT_ROUTABLE` | 422 | A face index is routed to a narrative type. |

## Limits

| Limit | Value |
|---|---|
| Objects per import request | 250 |
| Entities per import request | 250 |
| Links per import request | 500 |
| Import time budget | 18 s, then the rest is `notAttempted` and `complete` is `false`. A repeated request finishes it. |
| First hop of a second-hop section | 100 counterparts |
| Link write attempts on contention | 5 |

## Related

- [Overview](overview.md)
- [Writes](writes.md)
- [Views](views.md)
- [Graph](graph.md)
- [Schema: narrative types](../schema/narrative-types.md)
- [Templates: OMC Narrative Package](../templates/omc-narrative-package.md)
- [Assets: identifiers and relationship sets](../assets/identifiers.md)
- [Entity graph concept](../../concepts/entity-graph.md)

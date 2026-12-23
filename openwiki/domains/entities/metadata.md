---
type: Domain Topic
title: Entities metadata, location and key art
description: How entity metadata is validated and versioned, how the location edit, place lookup and map proxy work, and how curated key art is stored and resolved.
status: draft
owners:
- media-platform
sources:
- id: versioned-metadata-route
  title: backend/src/entities/api/routes/versioned_metadata.py
  resource: ../../../backend/src/entities/api/routes/versioned_metadata.py
- id: metadata-service
  title: backend/src/entities/domain/metadata_service.py
  resource: ../../../backend/src/entities/domain/metadata_service.py
- id: metadata-enforcement
  title: backend/src/entities/domain/metadata_enforcement.py
  resource: ../../../backend/src/entities/domain/metadata_enforcement.py
- id: schema-validator-adapter
  title: backend/src/entities/infra/schema_validator_adapter.py
  resource: ../../../backend/src/entities/infra/schema_validator_adapter.py
- id: namespace-config-resolver
  title: backend/src/entities/infra/namespace_config_resolver.py
  resource: ../../../backend/src/entities/infra/namespace_config_resolver.py
- id: execution-verifier
  title: backend/src/entities/infra/execution_verifier.py
  resource: ../../../backend/src/entities/infra/execution_verifier.py
- id: location-route
  title: backend/src/entities/api/routes/location.py
  resource: ../../../backend/src/entities/api/routes/location.py
- id: geo-domain
  title: backend/src/entities/domain/geo.py
  resource: ../../../backend/src/entities/domain/geo.py
- id: geo-places-route
  title: backend/src/entities/api/routes/geo_places.py
  resource: ../../../backend/src/entities/api/routes/geo_places.py
- id: places-gateway
  title: backend/src/entities/infra/places_gateway.py
  resource: ../../../backend/src/entities/infra/places_gateway.py
- id: maps-proxy
  title: backend/src/entities/api/routes/maps_proxy.py
  resource: ../../../backend/src/entities/api/routes/maps_proxy.py
- id: key-art-route
  title: backend/src/entities/api/routes/key_art.py
  resource: ../../../backend/src/entities/api/routes/key_art.py
- id: key-art-domain
  title: backend/src/entities/domain/key_art.py
  resource: ../../../backend/src/entities/domain/key_art.py
- id: art-merge
  title: backend/src/entities/infra/art_merge.py
  resource: ../../../backend/src/entities/infra/art_merge.py
- id: display-art
  title: layers/shared-utilities/python/shared_utilities/display_art.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/display_art.py
- id: thumbnail-resolution
  title: backend/src/entities/api/routes/thumbnail_resolution.py
  resource: ../../../backend/src/entities/api/routes/thumbnail_resolution.py
---

# Entities metadata, location and key art

## Overview

An entity's own fields live on `CORE`. Everything else a schema describes, such as a person's
biography or a location's address, is metadata, stored per namespace as an immutable version chain.
The location edit is one governed metadata write with extra rules. Key art is a curated image
stored in a managed display bucket, and it is not a catalog asset.

## Rules and behaviour

### Versioned metadata

Metadata is stored in the entity partition. Each write adds an immutable `META#V#{namespace}#{n}`
row and moves the alias row `META#A#{namespace}`, which holds the `production`, `candidate` and
`latest` version numbers and a copy of the production value. A namespace that does not keep
versions stores only the value. The write and its Activity row commit in one transaction, and a
concurrent writer that moved the namespace cancels it and the plan is redone. See
[metadata versioning](../../concepts/metadata-versioning.md).

`PATCH /entities/{id}/metadata` is the one write route. The namespace is always in the body. It has
two forms.

| Form | Body | Behaviour |
|---|---|---|
| User patch | Top-level keys are applied namespace ids, each mapped to an object. | Checks the `write` grant per namespace, resolves each namespace's block, validates the patch merged over the stored value, checks editability, then applies the write-mode gate. A validation or editability failure is 422 `ENTITY_VALIDATION_FAILED`. A missing grant is 403. |
| System envelope | `{namespace, value, createdByRunId?, confidence?, writeModeOverride?}` | The sanctioned path for pipeline nodes. The value is checked against the block inside the write, then replaces the namespace value. Run provenance is stamped on the version and the gate applies. |

- The order is grants, namespace rule, validate, editability, gate. A field the compiled artifact
  marks `editable: false` can never be written.
- The value is checked against the block's **newest live major** (the highest `active`, else the
  highest `deprecated`, from the namespace configuration). Nothing pins a major to an entity. A
  user patch is checked as merged over the stored value with cleared fields removed, so a
  required field the patch does not name does not fail it, and an error on a key the patch did
  not send is not reported. A closed block refuses each unknown key by name; an open block stores
  it as a loose field.
- Each version row stores `block_version`, the full `MAJOR.MINOR.PATCH` of the artifact it was
  checked against, beside the value. The versions read returns it. A namespace with versioning
  off keeps only the value and has no version row, so it records no stamp (a known limit).
- A namespace whose block is not of scope `entity` is refused `422
  METADATA_NAMESPACE_WRONG_SCOPE`. Nothing is stored.
- The producing run's real mode is verified from the run record, not from the request. An
  unverified, test or draft run is forced to `candidate`, and `writeModeOverride` in the body is
  ignored. Verification failures fail closed to unverified.
- The gate resolves a namespace's write mode from the Schema service (a short-lived cache of at most
  60 seconds; a 404 and a failure are not cached). A metadata write needs a block that can
  validate it, and every namespace of the write is resolved before the first is written:
  an authoritative 404 is refused `422 METADATA_NAMESPACE_NOT_GOVERNED`; a block with no usable
  major (only drafts, or archived) is refused `422 METADATA_NAMESPACE_NO_USABLE_MAJOR`; any other
  failure (timeout, 5xx, authorization failure, an unreadable body) is refused
  `503 SCHEMA_UNAVAILABLE`. Nothing is stored on any of the three. The location and key art
  routes follow the same rule (key art also drops the stored image). The write functions take
  the resolver as a required argument: no code path answers `direct` for a namespace it could
  not read.
- A create governs the entity's TYPE, not the keys of its `metadata`, which is a flat map of
  entity fields. `POST /entities`, the batch `create` operation, `face-resolve` and
  `resolve people` accept a type with a live `ENTITYTYPE#` projection row; on a projection miss
  they ask the Schema service for the config of the block `entity.<type>` and answer the same
  422 or 503 as above, with the type's namespace in `field`. Nothing is written on a refusal. The
  import (published catalog) and the person split (their source's type) do not repeat the check.
- Promote and rollback read the namespace's `requireDistinctPromoter` first. When the config
  cannot be read the route answers `503 SCHEMA_UNAVAILABLE` and the alias does not move; a
  namespace with no block or no usable major answers the two 422 errors.
- Metadata keys are stored and returned exactly as the writer sent them. A block field name has
  to equal the key the writer sends.
- Only a write that reaches `production` emits `EntityMetadataUpdated`. A move of an alias emits
  `MetadataAliasUpdated`.
- Promote and rollback (`POST /entities/{id}/metadata/{namespace}/versions/{n}/promote` and `POST /entities/{id}/metadata/{namespace}/versions/{n}/rollback`) repoint the production
  alias atomically. They need `entities.metadata:promote` or `entities.metadata:rollback` at the edge,
  the matching namespace grant in the handler, and honour the namespace's `requireDistinctPromoter`.
- `GET /entities/{id}/metadata/{namespace}/versions` lists the version chain and the alias pointers.
  `GET /entities/{id}/metadata/{namespace}/diff` with `from` and `to` returns a diff document and needs a `write`, `promote` or
  `rollback` grant on the namespace, because the diff carries values.

**Bound namespaces fail closed.** The validator resolves each artifact through the shared Schema
client: SigV4-signed with `X-Source-Service: entity-service`, 8 seconds with one retry, with the status
held 60 seconds and the body cached by content hash. For every written namespace whose
configuration names a block major, an artifact that cannot be read refuses the write with 503
`SCHEMA_UNAVAILABLE`. That covers a 404, an unreachable or refusing Schema service, and a response
without a `data` object.

Metadata keys that no schema
declares, such as those web-verified pipeline entities carry (`webSources`, `webSearchedAt`,
`webClassification`, `webConfidence`), are returned by `GET /entities/{id}` but are not indexed, so
they cannot be searched, filtered or faceted.

### Location edit

`PUT /entities/{id}/location` (`entities:update`) writes a location as one governed namespace patch
so the address, the point and the place provenance land in one version.

- The namespace is the entity type's, resolved on the server from the entity's type and the type
  catalog. The client never names it.
- The point is written to the field the type declares with `fieldType: geoPoint`, never to a field
  found by name. The body's canonical name is `coordinates`.
- A hand-edited address or a moved pin clears `placeId` and `placeProvider`, unless the patch
  asserts a place of its own (`domain/geo.py`).
- The block is read at the type's `resolvable_major` (projected onto the type row), the major the
  namespace configuration resolves for the write. Nothing is pinned on the entity row.
- The governed write validates the namespace value that results, `required` included. A new
  namespace value has nothing stored to satisfy a required field, so the route adds each required
  field the type declares and the patch lacks (the seeded location block requires `name`):
  unchanged from the namespace's current value, else from the entity's own attribute of that name.
  Fields the type locks (`editable: false`) are not added.
- Pipeline authority, which skips the caller's write grant, needs a verified run and a `service`
  principal.
- A refusal leaves the row unchanged.

| Code | HTTP | Meaning |
|---|---|---|
| `ENTITY_LOCATION_UNSUPPORTED` | 422 | The entity type declares no geoPoint field. |
| `ENTITY_VALIDATION_FAILED` | 422 | Schema, editability or an undeclared field. |
| `ENTITY_SCHEMA_UNAVAILABLE` | 503 | The type's field map could not be read. |
| `GEO-003` | 400 | A malformed or out-of-bounds coordinate. |

### Place lookup

The geo routes proxy Amazon Location Service Places with the Lambda's role, so the browser holds no
Location key. All need `entities:read`.

| Route | Use | Intended use |
|---|---|---|
| `GET /entities/geo/suggest?q=&lang=&bias=lon,lat&limit=` | Typeahead | `SingleUse` |
| `GET /entities/geo/places/{placeId}?lang=` | Resolve one suggestion to the value the editor prefills | `Storage` |
| `GET /entities/geo/geocode?q=&lang=&bias=&limit=` | Address to candidates | `Storage` |
| `GET /entities/geo/reverse?lon=&lat=&lang=` | Pin to nearest address; the pin's own coordinates are kept | `Storage` |
| `POST /entities/geo/parse` with `{text?, exif?}` | Reduce pasted text (coordinates, a map URL, a `geo:` URI) or an EXIF GPS block to a point | None |

The gateway decides the intended use. A result the UI may store is requested as `Storage` even if
the user does not save it. The gateway clamps `MaxResults` to the range 1 to the suggestion maximum,
while the route accepts any integer. `parse` answers `{coordinates: null}` when the text is not a
coordinate.

Errors: `GEO-001` (404) when the runtime SDK lacks `geo-places`, and `GEO-002` (503) when Amazon
Location denies the call.

### Map proxy

`GET /entities/maps/style-descriptor`, `GET /entities/maps/tiles/{z}/{x}/{y}`, `GET /entities/maps/sprites/{file}` and
`GET /entities/maps/glyphs/{fontstack}/{range}` proxy the basemap named by `LOCATION_MAP_NAME`, and rewrite the
style's source URLs to the proxy paths. `GET /entities/maps/static?lon&lat&zoom&w&h&scheme` renders
one PNG through the standalone Maps API and needs no provisioned map resource. Its `zoom` is clamped
to 1 to 20 and its size to at most 1024 pixels. Tiles, sprites and glyphs are cached with `public,
max-age=86400`. The style descriptor is `private, max-age=300`. An unconfigured deployment answers
with a structured not-configured response.

### Key art

Key art is the curated poster, banner or square image of an entity. It is stored in the managed
display bucket and served through the media plane. It is never registered as an asset, so it cannot
appear in asset search, a collection or an asset count.

| Route | Permission |
|---|---|
| `GET /entities/{id}/key-art` | `entities:read` |
| `PUT /entities/{id}/key-art/{slot}` | `entities:update` |
| `DELETE /entities/{id}/key-art/{slot}` | `entities:update` |
| `GET /entities/art-credits` | `entities:read` |

- The slots are `poster` (2:3), `banner` (16:9) and `square` (1:1). The route takes the image as
  base64 in a JSON body, at most 2 MiB, between 200 and 4096 pixels on each edge. The service
  sniffs the content type, reads the dimensions, refuses embedded metadata, crops to the slot's
  ratio and stores the result.
- A caller that declares `attributionRequired` without the required credit fields is refused.
- A row `ART#{slot}` records which object is current, who chose it (`human` or `pipeline`) and the
  licence and credit. A pipeline fills an empty slot and never overwrites a human choice.
- The key-art rows and the metadata version and alias that name the object commit in one
  transaction, so a failed commit leaves no row that names the object.
- Clearing or replacing art deletes no object. `mark_superseded` tags it, and a tag-filtered lifecycle rule
  of the display bucket expires it after 30 days. Erasure deletes by prefix instead.
- On a merge, the survivor adopts the loser's art when it is newer. Trashing an entity releases its
  art as described in [lifecycle](lifecycle.md).
- A key-art field can hold the sentinel `MAP_KEY_ART`, which asks clients to draw the entity's own
  place as a map. The read-time resolver treats it as a key-art hit that resolves to no thumbnail.
- The display image of an entity is resolved at read time in this order: the type's thumbnail field
  (key art), then the primary asset, then, in clients, a map, then a monogram.

### Provenance and lineage reads

`GET /entities/representations/{representationId}/provenance` returns a representation's producer
(a node run with its pipeline run, or a model invocation, or `unknown`) and its direct consumed
inputs, with no recursion. `GET /entities/lineage/traverse` walks the run graph from a seed
representation in either direction. Both need `assets:read` at the edge. The route then checks asset
read on every representation and pipeline view on every run it returns, and an unreadable vertex is
an opaque `{redacted: true}` stub with its edges intact. Runs executed as tests are excluded unless
`includeTest=true`.

| Parameter | Default | Bound |
|---|---|---|
| `representationId` | Required | |
| `direction` | `upstream` | `upstream`, `downstream` or `both` |
| `depth` | 3 | At most 5, otherwise 400 |
| `pageSize` | 100 | At most 200, otherwise 400 |

A traversal that reaches the vertex budget answers `truncated: true`.

### How the cards draw a value

An entity card formats a column from the catalog type and unit of its field. The entity type read
carries `presentation.fieldFormats`, a map from field name to `{type, unit}`, and a column path is
looked up by its last segment. A `bytes` field reads as a size on the card whatever it is called; a
field the read does not type is shown as written. An enum value is drawn by the catalog's name for
it (`valueNames` in the same map) in the reader's language, then in English, then as stored, for any
enum field, so identity values such as `human_person` read as words without a rule keyed by the
field name. A relationship attribute with no typed field is
drawn as stored, by its runtime type only: a string of two years such as `1999-2003` is a short
string, and only an ISO date, an array pair of ISO dates or two ISO dates in one string read as
dates. See [schema blocks](../schema/blocks.md).

## Interfaces

| Route | Permission |
|---|---|
| `PATCH /entities/{id}/metadata` | `entities:update` |
| `GET /entities/{id}/metadata/{namespace}/versions` | `entities:read` |
| `GET /entities/{id}/metadata/{namespace}/diff` | `entities:read`, plus a namespace grant |
| `POST /entities/{id}/metadata/{namespace}/versions/{n}/promote` | `entities.metadata:promote` |
| `POST /entities/{id}/metadata/{namespace}/versions/{n}/rollback` | `entities.metadata:rollback` |
| `PUT /entities/{id}/location` | `entities:update` |
| The place lookup, `POST /entities/geo/parse` and map proxy routes | `entities:read` |
| Key art routes | See above |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| `ENTITY_VALIDATION_FAILED` | 422 | A metadata patch fails the schema or editability. |
| `METADATA_NAMESPACE_NOT_GOVERNED` | 422 | No schema block claims the namespace of a metadata write. |
| `METADATA_NAMESPACE_NO_USABLE_MAJOR` | 422 | The namespace's block has no active or deprecated major. |
| `METADATA_NAMESPACE_WRONG_SCOPE` | 422 | The namespace's block is not of scope `entity`. |
| `SCHEMA_UNAVAILABLE` | 503 | A namespace's configuration or a bound namespace's contract cannot be read. |
| `ENTITY_TOO_LARGE` | 413 | A metadata version exceeds 256 KB, or the entity exceeds 32 namespaces. |

## Limits

| Limit | Value |
|---|---|
| Metadata version size | 256 KB |
| Metadata namespaces per entity | 32 |
| Key-art image | 2 MiB; 200 to 4096 pixels on each edge |
| Superseded art retention | 30 days |
| Schema client timeout | 8 seconds with one retry |
| Lineage depth and page | 5 hops, 200 vertices per request |
| Static map size | 1024 pixels |

## Related

- [Overview](overview.md)
- [Writes](writes.md)
- [Activity](activity.md)
- [Metadata versioning](../../concepts/metadata-versioning.md)
- [Geo point field type](../../concepts/geo-point-field-type.md)
- [Provenance](../../concepts/provenance.md)
- [Schema](../schema/overview.md)

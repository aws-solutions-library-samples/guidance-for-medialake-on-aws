---
type: Domain Topic
title: Schema fields
description: "The field registry: the value types, how a field is created and edited, its capability floor, and how a field becomes a search mapping."
status: draft
owners:
- media-platform
sources:
- id: fields-routes
  title: backend/src/schema/api/routes/fields.py
  resource: ../../../backend/src/schema/api/routes/fields.py
- id: field-types
  title: backend/src/schema/domain/field_types.py
  resource: ../../../backend/src/schema/domain/field_types.py
- id: records
  title: backend/src/schema/domain/records.py
  resource: ../../../backend/src/schema/domain/records.py
- id: identifiers
  title: backend/src/schema/domain/identifiers.py
  resource: ../../../backend/src/schema/domain/identifiers.py
- id: mapping-generator
  title: backend/src/schema/domain/mapping_generator.py
  resource: ../../../backend/src/schema/domain/mapping_generator.py
- id: origin-fence
  title: backend/src/schema/domain/origin_fence.py
  resource: ../../../backend/src/schema/domain/origin_fence.py
---

# Schema fields

## Overview

A field is one metadata value definition. It has an identifier, a type, constraints, an optional
unit and a capability floor. A field has no name and no version. A block names the field when it
references it, because the name is the JSON property, the mapping path and the query key, and one
field can carry a different name in each block.

## Rules and behaviour

### Types

A field has one of these types. The physical type is the type the generated mapping uses.

| Type | Physical mapping |
|---|---|
| `string`, `enum` | `keyword` |
| `text` | `text` |
| `number` | `double` |
| `integer` | `long` |
| `boolean` | `boolean` |
| `date`, `datetime` | `date` |
| `array` | The type of the item type in `constraints.items`. An array without it cannot be mapped. |
| `object`, `reference`, `timecode`, `timerange`, `boundingBox` | `object` |
| `geoPoint` | `geo_point` |
| `openMap` | `flat_object` |

A `timecode` is a rational time with a value and a rate. A `timerange` has a start and a duration,
each a rational time, and is half-open. A `boundingBox` is normalised to the range 0 to 1.

### Creating a field

`POST /schemas/fields` creates a field with `schemas:create`.

- The type must be in the table above, or the request is `422` `SCHEMA_VALIDATION_ERROR`.
- The identifier is minted unless the request supplies `fieldId`. A supplied identifier must be
  `fld-` followed by a UUID, or the request is `SCHEMA-040`.
- A caller with platform authority who supplies an identifier creates a system field with no owner.
  Any other caller creates a tenant field owned by the caller's tenant.
- The write is a conditional put, so a duplicate identifier is `SCHEMA-042`.
- `capabilityFloor` takes `editable`, `searchable`, `filterable`, `sortable` and `matchStrategies`.
  Each flag defaults to false. A block's field reference cannot tighten a capability flag.
- The route stores `constraints` as given. It does not validate them against the type.
- `unit` is one of `bytes`, `bps`, `kbps`, `Hz`, `fps`, `seconds`, `ms`, `px`, `LUFS` or `plain`, and
  only a `number` or `integer` field holds one. Any other value, or a unit on another type, is
  `422` `SCHEMA-084`. A screen formats a value by the field's type and unit, never by its name: a
  `bytes` field reads `583.65 MB` whatever it is called, a `plain` field is digits with no grouping,
  and a field with no unit is a grouped number. The catalog applies the same check when it loads.
- `displayNames` maps a locale (`fr`, `pt-BR`) to the field's display name in that language, at most
  8 locales and 200 characters a text. `displayName` stays the default and the English text. The
  version snapshot copies it, so a screen reads its own language from the one record.
- `valueNames` is for an `enum` field: it maps each value to its display name per locale
  (`{"human_confirmed": {"en": "Confirmed", "fr": "Confirmé"}}`), so a screen shows a translated
  value from the catalog and not from a code table. On a closed enum a key must be a value of the
  enum. On an open enum a key is a value the field is known to hold (letters, digits, `_ - . + /`
  and space, up to 128 characters), and a stored value with no name is shown as stored. Names on a
  field that is not an enum are `422`. Each
  `{locale: text}` follows the `displayNames` rule. `PATCH` edits it against the frozen enum. The
  keys are stored values and are never case-converted. The field read, the version snapshot and
  `GET /entities/types` (`presentation.fieldFormats[name].valueNames`) return it.
  Every closed enum the catalog ships names every value in English and French, the languages
  the screens ship; a test fails when a shipped value or a new screen language has no name.

### Editing a field

`PATCH /schemas/fields/{fieldId}` changes `displayName`, `displayNames`, `valueNames` and `description` only, with
`schemas:update`. A body that names `type`, `constraints`, `unit`, `capabilityFloor`, `origin`,
`ownerTenantId` or `fieldId` is `SCHEMA-041`, whether or not a published major references the
field. A semantic change is a new field with a new identifier. A tenant that edits a system field
receives `403` `SCHEMA-007`. The request needs `If-Match`: a missing value is
`428` `SCHEMA-061`, a stale value is `412` `SCHEMA-060`, and the write conditions on the stored
revision.

`GET /schemas/fields/{fieldId}` returns the field and an `ETag`.

### Deleting a field

`DELETE /schemas/fields/{fieldId}` needs `schemas:delete`, which only admins hold. It deletes a
field that no published version uses. A field a published version references is `409`
`SCHEMA-075`, because the version snapshots it; leave the field out of the next version instead. A
tenant cannot delete a system field (`403` `SCHEMA-007`). The platform cannot either (`409`
`SCHEMA-075`): any tenant's block may use a system field, and the service checks one tenant at a
time, so a system field is removed by a catalog change.

### Listing fields

`GET /schemas/fields` returns the tenant's fields and the unshadowed system fields.

| Parameter | Meaning |
|---|---|
| `search` | Case-insensitive substring of the display name or identifier. |
| `origin` | `system` or `tenant`, comma-separated. |
| `type` | One or more field types, comma-separated. |
| `sort` | `displayName`, `fieldId` or `type`, with an optional `-` prefix. |
| `pageSize`, `cursor` | Offset paging. |

An unknown filter value or sort key is `422`, and the message names the allowed values.

### Capabilities to mapping

The generator reads the field's capability floor when a major is published.

| Capability | Mapping effect |
|---|---|
| `searchable`, with no `matchStrategies` or with one other than `term` | Free text. |
| `filterable` | An exact keyword and a facet. |
| `sortable` | A sort value, which also needs the exact keyword. |

A `keyword` has `ignore_above` 256. A field of a flat rung, such as `openMap`, is stored and never
filterable or sortable, whatever its floor declares.

### Origin

A system field is shared by every tenant. A system block may reference only system fields, and
publishing a system block that references a tenant field is `SCHEMA-062`.

## Interfaces

| Route | Permission |
|---|---|
| `GET /schemas/fields` | `schemas:read` |
| `POST /schemas/fields` | `schemas:create` |
| `GET /schemas/fields/{fieldId}` | `schemas:read` |
| `PATCH /schemas/fields/{fieldId}` | `schemas:update` |
| `DELETE /schemas/fields/{fieldId}` | `schemas:delete` |

A field has no rename route.

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA-001` | 404 | The field does not exist. |
| `SCHEMA-007` | 403 | A caller without platform authority edits a system field. |
| `SCHEMA-040` | 400 | A supplied identifier is malformed, has the wrong prefix or has a body that is not a UUID. |
| `SCHEMA-041` | 422 | A semantic attribute was submitted on `PATCH`. |
| `SCHEMA-042` | 409 | The supplied identifier exists. |
| `SCHEMA-060` | 412 | `If-Match` does not match. |
| `SCHEMA-061` | 428 | `If-Match` is missing on a field `PATCH`. |
| `SCHEMA-066` | 422 | The partition holds more fields than a list can read. |
| `SCHEMA-075` | 409 | A delete names a field that a published version uses, or a system field. |
| `SCHEMA_VALIDATION_ERROR` | 422 | The generic validation code. Unknown type, filter value, sort key or `pageSize`. |

## Limits

| Limit | Value |
|---|---|
| Fields read for one list | 2000 for a tenant, 500 for the system catalog |
| `pageSize` | Default 50, at most 200 |
| Fields mapped per content-index family | See [lifecycle](lifecycle.md#field-budget) |

The module `backend/src/schema/domain/field_types.py` defines validators for field names,
type constraints, a limit of 200 fields and an object depth of 5. No route calls them, so none of
those checks runs on a create or publish.

The catalog seeder writes seeded fields and blocks with `immutable: true`. The `immutable` flag and `referencedByPublishedMajors` list of a tenant field stay `false` and
empty after a publish, because the publish route does not write them. The edit rule above does not
depend on them.

## Related

- [Overview](overview.md)
- [Blocks](blocks.md)
- [Lifecycle](lifecycle.md)
- [Compilation](compilation.md)

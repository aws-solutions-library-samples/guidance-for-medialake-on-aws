---
type: Platform Concept
title: geoPoint Field Type (Observed Contract)
description: The geoPoint schema field type, its latitude/longitude contract, and its frontend rendering
  support.
status: stable
generated: { by: "kiro", at: "2026-10-09T00:44:48.883Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: backend-src-schema-domain-field-types-py
  title: backend/src/schema/domain/field_types.py
  resource: ../../backend/src/schema/domain/field_types.py
- id: backend-src-schema-domain-block-compiler-py
  title: backend/src/schema/domain/block_compiler.py
  resource: ../../backend/src/schema/domain/block_compiler.py
- id: backend-src-schema-domain-mapping-generator-py
  title: backend/src/schema/domain/mapping_generator.py
  resource: ../../backend/src/schema/domain/mapping_generator.py
- id: backend-tests-schema-domain-test-field-types-py
  title: backend/tests/schema/domain/test_field_types.py
  resource: ../../backend/tests/schema/domain/test_field_types.py
- id: backend-tests-schema-domain-test-mapping-generator-py
  title: backend/tests/schema/domain/test_mapping_generator.py
  resource: ../../backend/tests/schema/domain/test_mapping_generator.py
- id: frontend-src-features-entities-view-renderer-support-support
  title: frontend/src/features/entities/view-renderer/support/supportSectionModel.ts
  resource: ../../frontend/src/features/entities/view-renderer/support/supportSectionModel.ts
- id: frontend-src-shared-api-capabilities-ts
  title: frontend/src/shared/api/capabilities.ts
  resource: ../../frontend/src/shared/api/capabilities.ts
id: concept-geo-point-field-type
owners:
- media-platform
relationships:
- type: relates_to
  target: domain-schema
  evidence: extracted
- type: relates_to
  target: domain-entities
  evidence: extracted
provenance:
  extracted:
  - ALLOWED_FIELD_TYPES contains geoPoint; GEO_FIELD_TYPES is exactly frozenset({'geoPoint'}).
  - validate_geo_point_constraints accepts optional lat/lon constraints, rejects booleans/non-finite/out-of-range
    values, and uses InvalidTemporalSpatialConfigError.
  - field_to_json_schema compiles geoPoint to an object with required numeric lat/lon and WGS-84 bounds;
    additionalProperties is not closed.
  - mapping_generator maps geoPoint to OpenSearch geo_point.
  - Frontend geoPointOf consumes capabilities-classified object values with lat/lon and retains a legacy
    latitude/longitude fallback.
  inferred: []
---

# `geoPoint` Field Type (Observed Contract)

## Observed decision

`geoPoint` is a member of `ALLOWED_FIELD_TYPES` and the sole member of
`GEO_FIELD_TYPES`. Exact casing is load-bearing. Schema-domain classification uses
`is_geo_field_type()`; external consumers receive the field type through capabilities data.

## Declaration constraints

A `geoPoint` declaration may omit constraints. If `lat` and/or `lon` constraints are supplied:

- `lat`: finite number from -90 through 90;
- `lon`: finite number from -180 through 180;
- booleans, non-numbers, NaN and infinities are rejected.

Invalid values raise `InvalidTemporalSpatialConfigError` (the SCHEMA-027 path verified by tests).

## Compiled value contract

Top-level `geoPoint` compiles to:

```json
{
  "type": "object",
  "properties": {
    "lat": {"type": "number", "minimum": -90, "maximum": 90},
    "lon": {"type": "number", "minimum": -180, "maximum": 180}
  },
  "required": ["lat", "lon"]
}
```

The compiler does not set `additionalProperties: false`. OpenSearch mapping generation uses native
`geo_point`.

## Frontend consumption

The entity view renderer's `geoPointOf()` checks capability classification, resolves an object
value and accepts only `lat`/`lon`. A `map` section has two point sources: the page entity's own
geo-typed bound fields, which give the anchor pin, and, when the section carries a
`relationshipProfile`, each related row's projected `counterpart.geo`, which gives the numbered pins.

## Verified limitations

- `_nested_field_to_schema()` does not handle `geoPoint`; an unrecognized nested type falls back to
  string.
- `_subtype_to_schema()` does not handle `geoPoint`; `array` with subtype `geoPoint` falls back to
  string items.
- Declaration constraints validate an optional anchor, but the compiled runtime object always
  requires both `lat` and `lon`.

These limitations are current code behavior, not roadmap commitments.

An entity cannot carry a list of points. Several places are modelled as several entities joined by
relationships.

## Plotting related entities: the `geo_field` display role

An entity type's presentation can name its `geoPoint` field as the `geo_field` display role. The seeded
`location` and `production-location` name `coordinates`, and publish checks that the named field is a
`geoPoint`. The entities read-plane projector copies that point into every relationship document's
counterpart display block as `geo` with `lat` and `lon` (`build_entity_display` in
`entities/domain/read_plane.py`). Only `lat` and `lon` are read, within WGS-84 bounds, and the value is
omitted when invalid. The section route returns it as `counterpart.geo`.

A `map` section bound to a relationship plots one pin per counterpart that has a point. This is how a
`narrative-location` page maps its shooting locations without a coordinate of its own. Rule
`ENTITYVIEW-046` refuses a relationship-sourced map whose far side has no type that declares the role.

## Related

* relates to [Schema Domain](../domains/schema/overview.md)
* relates to [Entities Domain](../domains/entities/overview.md)

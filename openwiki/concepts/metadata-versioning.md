---
type: Platform Concept
title: Metadata Versioning and Projection (Observed)
description: Verified routes include metadata read/write, namespace versions, diff, promote and rollback.
status: stable
generated: { by: "kiro", at: "2026-12-02T00:17:17.887Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: backend-src-assets-domain-metadata-service-py
  title: backend/src/assets/domain/metadata_service.py
  resource: ../../backend/src/assets/domain/metadata_service.py
- id: backend-src-assets-domain-version-service-py
  title: backend/src/assets/domain/versions.py
  resource: ../../backend/src/assets/domain/versions.py
- id: backend-src-assets-api-routes-manage-metadata-py
  title: backend/src/assets/api/routes/manage_metadata.py
  resource: ../../backend/src/assets/api/routes/manage_metadata.py
- id: backend-src-assets-api-routes-manage-segments-py
  title: backend/src/assets/api/routes/manage_segments.py
  resource: ../../backend/src/assets/api/routes/manage_segments.py
- id: backend-src-entities-domain-metadata-service-py
  title: backend/src/entities/domain/metadata_service.py
  resource: ../../backend/src/entities/domain/metadata_service.py
- id: backend-src-entities-api-routes-versioned-metadata-py
  title: backend/src/entities/api/routes/versioned_metadata.py
  resource: ../../backend/src/entities/api/routes/versioned_metadata.py
- id: contracts-events-asset-metadata-updated-schema-json
  title: contracts/events/asset-metadata-updated.schema.json
  resource: ../../contracts/events/asset-metadata-updated.schema.json
- id: contracts-events-entity-metadata-updated-schema-json
  title: contracts/events/entity-metadata-updated.schema.json
  resource: ../../contracts/events/entity-metadata-updated.schema.json
- id: contracts-events-metadata-alias-updated-schema-json
  title: contracts/events/metadata-alias-updated.schema.json
  resource: ../../contracts/events/metadata-alias-updated.schema.json
- id: backend-src-entities-workers-lineage-projector
  title: backend/src/entities/workers/lineage_projector
  resource: ../../backend/src/entities/workers/lineage_projector
id: concept-metadata-versioning
owners:
- media-platform
relationships:
- type: relates_to
  target: domain-assets
  evidence: extracted
- type: relates_to
  target: domain-entities
  evidence: extracted
- type: relates_to
  target: integration-lineage-events
  evidence: extracted
provenance:
  extracted:
  - Assets exposes metadata read/write, versions, diff, promote and rollback routes plus segment commit/version/promote/rollback/redact
    routes.
  - Entities exposes versioned metadata routes and domain metadata services.
  - Contract schemas exist for AssetMetadataUpdated, EntityMetadataUpdated and MetadataAliasUpdated.
  - lineage_projector dispatches metadata-updated and alias-updated events to projector functions.
  inferred: []
---

# Metadata Versioning and Projection (Observed)

## Asset metadata

Verified routes include metadata read/write, namespace versions, diff, promote and rollback.
Segment metadata has separate commit/list/version/diff/promote/rollback/redact routes. The source of
truth is the Assets domain repository/service code, not projection documents.

## Entity metadata

Entities exposes versioned metadata APIs and metadata domain services with separate storage and
projection paths.

## Events and projections

The checked schemas define `AssetMetadataUpdated`, `EntityMetadataUpdated` and
`MetadataAliasUpdated`. The Entities lineage projector dispatches all three. Producer/consumer
behavior should be validated against actual publish calls and CDK rules; the schema alone is only
the wire contract.

## Scope limit

This concept documents implemented code paths. It does not preserve legacy roadmap claims about
future namespace grains, migration sequencing or UI behavior unless corresponding code/tests exist.

## Related

* relates to [Assets metadata](../domains/assets/metadata.md)
* relates to [Entities Domain](../domains/entities/overview.md)
<!-- openwiki: broken internal link [../integrations/integration-lineage-events.md] file "../integrations/integration-lineage-events.md" does not exist. Fix the href or restore the target, then delete this comment. -->
* relates to [Integration: Lineage and metadata projection](../integrations/integration-lineage-events.md)

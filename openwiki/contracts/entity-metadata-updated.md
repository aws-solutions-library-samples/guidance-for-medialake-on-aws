---
type: Event Contract
title: 'Event contract: EntityMetadataUpdated'
description: Emitted by the Entity Service (the scope owner — never the pipeline) when a new MetaVersion
  is written to an entity-scoped namespace.
status: stable
generated:
  by: agent/kiro
  at: '2026-09-07T20:01:32+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: contracts-events-entity-metadata-updated-schema-json
  title: contracts/events/entity-metadata-updated.schema.json
  resource: ../../contracts/events/entity-metadata-updated.schema.json
id: entity-metadata-updated
owners:
- media-platform
relationships:
- type: relates_to
  target: contracts/consumers.json
  evidence: extracted
  note: 'Registry entries: node-middleware-python, node-middleware-js, entities-projector'
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/entity-metadata-updated.schema.json.'
  - 'Enforced constants: detail-type=EntityMetadataUpdated, source=media-lake.entities.'
  - 'Required detail fields (9): tenant_id, scope, grain, resource_id, namespace, meta_version, alias,
    compliance_status, at.'
  - 'Registry entries in contracts/consumers.json: node-middleware-python, node-middleware-js, entities-projector.'
  inferred: []
---

# Event contract: `entity-metadata-updated`

- **Schema:** `contracts/events/entity-metadata-updated.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/entity-metadata-updated.schema.json`
- **detail-type const:** `EntityMetadataUpdated`
- **source const:** `media-lake.entities`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (9):** `tenant_id`, `scope`, `grain`, `resource_id`, `namespace`, `meta_version`, `alias`, `compliance_status`, `at`
- **Optional declared detail fields (7):** `entity_type`, `confidence`, `created_by_run_id`, `created_by`, `execution_id`, `provenance`, `correlation_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

`node-middleware-python`, `node-middleware-js`, `entities-projector`

These are declarations in `contracts/consumers.json`; this document does not infer runtime deployment from the registry alone.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* consumed by [Node Middleware](../concepts/node-middleware.md) (registered in contracts/consumers.json)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/entity-metadata-updated.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "EntityMetadataUpdated",
  "source": "media-lake.entities",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "scope": "entity",
    "grain": "whole",
    "resource_id": "resource-123",
    "namespace": "<namespace>",
    "meta_version": 1,
    "alias": "production",
    "compliance_status": "compliant",
    "at": "2026-09-06T12:00:00Z",
    "created_by_run_id": "created_by_run-123"
  }
}
```
<!-- generated:examples:end -->

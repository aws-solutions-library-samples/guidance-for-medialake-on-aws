---
type: Event Contract
title: 'Event contract: EntityViewArchived'
description: 'Emitted by the entity-views API when a published view''s ACTIVE pointer is atomically removed — the type re-resolves down the tenant -> platform -> fallback view-resolution ladder afterwards.'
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
- id: contracts-events-entity-view-archived-schema-json
  title: contracts/events/entity-view-archived.schema.json
  resource: ../../contracts/events/entity-view-archived.schema.json
id: entity-view-archived
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/entity-view-archived.schema.json.'
  - 'Enforced constants: detail-type=EntityViewArchived, source=media-lake.entities.'
  - 'Required detail fields (4): tenant_id, entity_type_id, scope, version.'
  inferred: []
---

# Event contract: `entity-view-archived`

- **Schema:** `contracts/events/entity-view-archived.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/entity-view-archived.schema.json`
- **detail-type const:** `EntityViewArchived`
- **source const:** `media-lake.entities`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (4):** `tenant_id`, `entity_type_id`, `scope`, `version`
- **Optional declared detail fields (4):** `performed_by`, `event_id`, `correlation_id`, `timestamp`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/entity-view-archived.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "EntityViewArchived",
  "source": "media-lake.entities",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "entity_type_id": "entity_type-123",
    "scope": "platform",
    "version": 1
  }
}
```
<!-- generated:examples:end -->

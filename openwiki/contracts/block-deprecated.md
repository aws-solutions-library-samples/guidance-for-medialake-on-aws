---
type: Event Contract
title: 'Event contract: BlockDeprecated'
description: A block lineage moved `active -> deprecated`; no new majors may be drafted on it (SCHEMA-064), existing majors keep resolving.
status: stable
generated:
  by: agent/kiro
  at: '2026-10-14T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-10-14T00:00:00+00:00'
sources:
- id: contracts-events-block-deprecated-schema-json
  title: contracts/events/block-deprecated.schema.json
  resource: ../../contracts/events/block-deprecated.schema.json
id: block-deprecated
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/block-deprecated.schema.json.'
  - 'Enforced constants: detail-type=BlockDeprecated, source=media-lake.schema.'
  - 'Required detail fields (3): tenant_id, block_id, namespace.'
  inferred: []
---

# Event contract: `block-deprecated`

- **Schema:** `contracts/events/block-deprecated.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/block-deprecated.schema.json`
- **detail-type const:** `BlockDeprecated`
- **source const:** `media-lake.schema`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (3):** `tenant_id`, `block_id`, `namespace`
- **Optional declared detail fields (4):** `at`, `performed_by`, `correlation_id`, `event_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/block-deprecated.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "BlockDeprecated",
  "source": "media-lake.schema",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "block_id": "block-123",
    "namespace": "<namespace>"
  }
}
```
<!-- generated:examples:end -->

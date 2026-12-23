---
type: Event Contract
title: 'Event contract: BlockVersionDeprecated'
description: A major moved `active -> deprecated`.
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
- id: contracts-events-block-version-deprecated-schema-json
  title: contracts/events/block-version-deprecated.schema.json
  resource: ../../contracts/events/block-version-deprecated.schema.json
id: block-version-deprecated
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/block-version-deprecated.schema.json.'
  - 'Enforced constants: detail-type=BlockVersionDeprecated, source=media-lake.schema.'
  - 'Required detail fields (4): tenant_id, block_id, namespace, major.'
  inferred: []
---

# Event contract: `block-version-deprecated`

- **Schema:** `contracts/events/block-version-deprecated.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/block-version-deprecated.schema.json`
- **detail-type const:** `BlockVersionDeprecated`
- **source const:** `media-lake.schema`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (5):** `tenant_id`, `block_id`, `namespace`, `version`, `major`
- **Optional declared detail fields (4):** `at`, `performed_by`, `correlation_id`, `event_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/block-version-deprecated.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "BlockVersionDeprecated",
  "source": "media-lake.schema",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "block_id": "block-123",
    "namespace": "<namespace>",
    "version": "1.2.0",
    "major": 1
  }
}
```
<!-- generated:examples:end -->

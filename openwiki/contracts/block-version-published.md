---
type: Event Contract
title: 'Event contract: BlockVersionPublished'
description: Emitted when a block major moves `draft -> active`.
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
- id: contracts-events-block-version-published-schema-json
  title: contracts/events/block-version-published.schema.json
  resource: ../../contracts/events/block-version-published.schema.json
id: block-version-published
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/block-version-published.schema.json.'
  - 'Enforced constants: detail-type=BlockVersionPublished, source=media-lake.schema.'
  - 'Required detail fields (6): tenant_id, block_id, namespace, major, content_hash, plane.'
  inferred: []
---

# Event contract: `block-version-published`

- **Schema:** `contracts/events/block-version-published.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/block-version-published.schema.json`
- **detail-type const:** `BlockVersionPublished`
- **source const:** `media-lake.schema`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (10):** `tenant_id`, `block_id`, `namespace`, `version`, `major`, `minor`, `patch`, `publish_seq`, `plane`, `scope`
- **Optional declared detail fields (17):** `at`, `timestamp`, `activity`, `performed_by`, `correlation_id`, `event_id`, `field_types`, `open`, `loose_blob_index`, `display_name`, `presentation`, `relationship`, `fields`, `mapping`, `queryable_fields`, `applies_to`, `updated_at`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/block-version-published.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "BlockVersionPublished",
  "source": "media-lake.schema",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "block_id": "block-123",
    "namespace": "<namespace>",
    "version": "1.2.0",
    "major": 1,
    "minor": 1,
    "patch": 1,
    "publish_seq": 1,
    "plane": "asset",
    "scope": "asset"
  }
}
```
<!-- generated:examples:end -->

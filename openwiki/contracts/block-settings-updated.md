---
type: Event Contract
title: 'Event contract: BlockSettingsUpdated'
description: Emitted when a block's index flags, loose-blob switch or applies-to change in place, with the block's new `publish_seq`.
status: stable
generated:
  by: agent/kiro
  at: '2026-12-17T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '2026-12-17T00:00:00+00:00'
sources:
- id: contracts-events-block-settings-updated-schema-json
  title: contracts/events/block-settings-updated.schema.json
  resource: ../../contracts/events/block-settings-updated.schema.json
id: block-settings-updated
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/block-settings-updated.schema.json.'
  - 'Enforced constants: detail-type=BlockSettingsUpdated, source=media-lake.schema.'
  - 'Required detail fields (6): tenant_id, block_id, namespace, scope, publish_seq, changed.'
  inferred: []
---

# Event contract: `block-settings-updated`

- **Schema:** `contracts/events/block-settings-updated.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/block-settings-updated.schema.json`
- **detail-type const:** `BlockSettingsUpdated`
- **source const:** `media-lake.schema`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (6):** `tenant_id`, `block_id`, `namespace`, `scope`, `publish_seq`, `changed`
- **Optional declared detail fields (6):** `event_id`, `timestamp`, `correlation_id`, `performed_by`, `loose_blob_index`, `activity`

The event is sent by the block config `PATCH` when `indexing`, `loose_blob_index` or `applies_to`
changes, in the same transaction that raises the block's `publish_seq`. A change with no index
effect sends nothing. Consumers: the content-index reconciler, the entities read plane and type
catalog, and the assets namespace rows.

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* emitted by the [Schema events](../domains/schema/events.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/block-settings-updated.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "BlockSettingsUpdated",
  "source": "media-lake.schema",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "block_id": "block-123",
    "namespace": "<namespace>",
    "scope": "asset",
    "publish_seq": 1,
    "changed": [
      "indexing"
    ]
  }
}
```
<!-- generated:examples:end -->

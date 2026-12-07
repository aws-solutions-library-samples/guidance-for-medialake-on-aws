---
type: Event Contract
title: 'Event contract: AssetReclassified'
description: An asset's exclusive-axis value changed after ingest.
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
- id: contracts-events-asset-reclassified-schema-json
  title: contracts/events/asset-reclassified.schema.json
  resource: ../../contracts/events/asset-reclassified.schema.json
id: asset-reclassified
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/asset-reclassified.schema.json.'
  - 'Enforced constants: detail-type=AssetReclassified, source=media-lake.assets.'
  - 'Required detail fields (5): tenant_id, asset_id, before, after, classification_revision.'
  inferred: []
---

# Event contract: `asset-reclassified`

- **Schema:** `contracts/events/asset-reclassified.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/asset-reclassified.schema.json`
- **detail-type const:** `AssetReclassified`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (5):** `tenant_id`, `asset_id`, `before`, `after`, `classification_revision`
- **Optional declared detail fields (9):** `at`, `performed_by`, `correlation_id`, `event_id`, `axis_id`, `reason`, `confidence`, `source_representation_generation`, `reclassified_by`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/asset-reclassified.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "AssetReclassified",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "asset_id": "asset-01HZX4Y2K3",
    "before": "<before>",
    "after": "<after>",
    "classification_revision": 1
  }
}
```
<!-- generated:examples:end -->
